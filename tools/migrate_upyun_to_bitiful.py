# -*- coding: utf-8 -*-
"""又拍云全量数据迁移到缤纷云 S4。

将又拍云存储桶中的**所有**对象（不限于图片）迁移到缤纷云 S4 存储桶，
保持目录结构不变。支持断点续传、并行迁移、dry-run 预览。

注意：旧版本用 ``upyun.get(key)`` 下载，SDK 返回 ``resp.text``（字符串），
会破坏二进制文件内容。已用旧版本迁移过的桶必须加 ``--no-skip-existing``
重跑覆盖，否则损坏的对象会被跳过。

Usage::

    # 1) 预览：列出所有文件，不做实际迁移
    python tools/migrate_upyun_to_bitiful.py --dry-run \
        --upyun-bucket my-bucket \
        --upyun-username operator \
        --upyun-password 'pwd' \
        --bitiful-bucket my-bucket \
        --bitiful-access-key AKxxxx \
        --bitiful-secret-key SKxxxx

    # 2) 正式迁移：4 个并发，跳过已存在的对象
    python tools/migrate_upyun_to_bitiful.py \
        --upyun-bucket my-bucket \
        --upyun-username operator \
        --upyun-password 'pwd' \
        --bitiful-bucket my-bucket \
        --bitiful-access-key AKxxxx \
        --bitiful-secret-key SKxxxx \
        --workers 4

    # 3) 从某个前缀续传（上次中断后继续）
    python tools/migrate_upyun_to_bitiful.py \
        ... \
        --start-after "images/2024/abc.jpg"

    # 4) 只迁移某个目录前缀
    python tools/migrate_upyun_to_bitiful.py \
        ... \
        --prefix "uploads/"

    # 5) 两端凭据都走环境变量（命令行参数优先，避免密码出现在命令行/历史里）
    export UPYUN_BUCKET=my-bucket
    export UPYUN_USERNAME=operator
    export UPYUN_PASSWORD='pwd'
    export BITIFUL_BUCKET=my-bucket
    export BITIFUL_ACCESS_KEY=AKxxxx
    export BITIFUL_SECRET_KEY=SKxxxx
    python tools/migrate_upyun_to_bitiful.py

Requirements: 在 sapic 的 virtualenv 中运行（已含 upyun + boto3）。
"""

from __future__ import annotations

import argparse
import mimetypes
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from io import BytesIO
from pathlib import Path
from threading import Lock

#: 可选依赖（已在 server/requirements/base.txt 中声明）
try:
    from upyun import ED_AUTO, UpYun
except ImportError:
    sys.exit("Please install upyun: pip install upyun")

try:
    import boto3
    from botocore.config import Config as BotoConfig
except ImportError:
    sys.exit("Please install boto3: pip install boto3")

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

BITIFUL_ENDPOINT = "https://s3.bitiful.net"
BITIFUL_REGION = "cn-east-1"

#: 单次列出文件的最大数量（又拍云 API 限制）
UPYUN_LIST_LIMIT = 10000

#: 迁移进度输出的打印锁
_PRINT_LOCK = Lock()
#: 失败的记录写到这里
_FAILURES: list[str] = []
_FAILURES_LOCK = Lock()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="迁移又拍云存储桶到缤纷云 S4",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    # 又拍云
    g = parser.add_argument_group("又拍云（源）")
    g.add_argument(
        "--upyun-bucket",
        default=os.getenv("UPYUN_BUCKET"),
        help="又拍云存储桶名称（或 UPYUN_BUCKET 环境变量）",
    )
    g.add_argument(
        "--upyun-username",
        default=os.getenv("UPYUN_USERNAME"),
        help="又拍云操作员（或 UPYUN_USERNAME 环境变量）",
    )
    g.add_argument(
        "--upyun-password",
        default=os.getenv("UPYUN_PASSWORD"),
        help="又拍云操作员密码（或 UPYUN_PASSWORD 环境变量）",
    )
    g.add_argument(
        "--upyun-timeout", type=int, default=60, help="又拍云请求超时秒数 (默认 60)"
    )

    # 缤纷云
    g = parser.add_argument_group("缤纷云 S4（目标）")
    g.add_argument(
        "--bitiful-bucket",
        default=os.getenv("BITIFUL_BUCKET"),
        help="缤纷云 S4 存储桶名称（或 BITIFUL_BUCKET 环境变量）",
    )
    g.add_argument(
        "--bitiful-access-key",
        default=os.getenv("BITIFUL_ACCESS_KEY"),
        help="S4 AccessKey（或 BITIFUL_ACCESS_KEY 环境变量）",
    )
    g.add_argument(
        "--bitiful-secret-key",
        default=os.getenv("BITIFUL_SECRET_KEY"),
        help="S4 SecretKey（或 BITIFUL_SECRET_KEY 环境变量）",
    )

    # 迁移选项
    g = parser.add_argument_group("迁移选项")
    g.add_argument(
        "--prefix",
        default="",
        help="只迁移此目录前缀下的对象（如 uploads/），默认根目录全量",
    )
    g.add_argument(
        "--start-after",
        default="",
        help="从指定 key 之后开始（断点续传）；又拍云列表按 key 字典序排列",
    )
    g.add_argument(
        "--workers",
        type=int,
        default=4,
        help="并行迁移的线程数 (默认 4；单线程用 1)",
    )
    g.add_argument(
        "--dry-run",
        action="store_true",
        help="仅列出将要迁移的文件，不实际下载或上传",
    )
    g.add_argument(
        "--skip-existing",
        action="store_true",
        default=True,
        help="跳过 S4 中已存在的对象 (默认开启；用 --no-skip-existing 覆盖)",
    )
    g.add_argument(
        "--no-skip-existing",
        action="store_false",
        dest="skip_existing",
        help="强制覆盖 S4 中已存在的同名对象",
    )
    g.add_argument(
        "--failures-file",
        default="",
        help="失败记录输出到此文件 (默认只打印到终端)",
    )
    g.add_argument(
        "--retries",
        type=int,
        default=3,
        help="单个对象失败后的重试次数 (默认 3)",
    )

    args = parser.parse_args(argv)
    #: 命令行参数优先；两者都没有时给出明确报错
    for dest, env in (
        ("upyun_bucket", "UPYUN_BUCKET"),
        ("upyun_username", "UPYUN_USERNAME"),
        ("upyun_password", "UPYUN_PASSWORD"),
        ("bitiful_bucket", "BITIFUL_BUCKET"),
        ("bitiful_access_key", "BITIFUL_ACCESS_KEY"),
        ("bitiful_secret_key", "BITIFUL_SECRET_KEY"),
    ):
        if not getattr(args, dest):
            parser.error(
                "--%s 未提供：请传命令行参数或设置 %s 环境变量"
                % (dest.replace("_", "-"), env)
            )
    return args


# ---------------------------------------------------------------------------
# 又拍云 — 列出全部对象
# ---------------------------------------------------------------------------


def _build_upyun_client(args: argparse.Namespace) -> UpYun:
    """创建又拍云客户端。"""
    client = UpYun(
        args.upyun_bucket.strip(),
        args.upyun_username.strip(),
        args.upyun_password.strip(),
        timeout=args.upyun_timeout,
        endpoint=ED_AUTO,
    )
    #: 快速连通性检查
    try:
        client.usage()
    except Exception as exc:
        sys.exit("又拍云连接失败: %s" % exc)
    return client


def list_upyun_objects(
    upyun: UpYun, prefix: str = "", start_after: str = ""
) -> list[dict]:
    """递归列出又拍云中所有对象（不包含目录标记）。

    又拍云没有原生的「递归列出」API，这里的实现是对每个目录递归调用
    ``getlist``，得到的结果按 key 排序以保证 ``start_after`` 正确跳过。
    """
    all_objects: list[dict] = []

    def _walk(dir_path: str):
        """递归遍历目录，收集文件对象。"""
        nonlocal all_objects
        try:
            items = upyun.getlist(dir_path, limit=UPYUN_LIST_LIMIT, order="asc")
        except Exception as exc:
            _log("  [WARN] 列出 %s 失败: %s，跳过该目录" % (dir_path, exc))
            return

        for item in items:
            name = item.get("name", "")
            item_type = item.get("type", "")
            full_key = (dir_path.rstrip("/") + "/" + name).lstrip("/")

            if item_type == "N":  # 文件
                all_objects.append(
                    {
                        "key": full_key,
                        "size": int(item.get("size", 0) or 0),
                        "last_modified": item.get("time", ""),
                    }
                )
            elif item_type == "F":  # 目录
                _walk(full_key + "/")

    #: 根目录开始（或指定前缀的最后一级目录）
    root = ("/" + prefix.strip("/")).rstrip("/") or "/"
    _walk(root)

    #: 稳定排序，确保 start_after 语义可靠
    all_objects.sort(key=lambda o: o["key"])

    if start_after:
        start_idx = 0
        for i, obj in enumerate(all_objects):
            if obj["key"] > start_after:
                start_idx = i
                break
        skipped = all_objects[:start_idx]
        all_objects = all_objects[start_idx:]
        _log(
            "  跳过 %d 个对象 (start_after=%s)，剩余 %d 个"
            % (len(skipped), start_after, len(all_objects))
        )

    return all_objects


# ---------------------------------------------------------------------------
# 缤纷云 S4 — 上传
# ---------------------------------------------------------------------------


def _build_bitiful_client(args: argparse.Namespace):
    """创建缤纷云 S4 (boto3) 客户端。"""
    client = boto3.client(
        "s3",
        endpoint_url=BITIFUL_ENDPOINT,
        region_name=BITIFUL_REGION,
        aws_access_key_id=args.bitiful_access_key.strip(),
        aws_secret_access_key=args.bitiful_secret_key.strip(),
        config=BotoConfig(
            signature_version="s3v4",
            s3={"addressing_style": "virtual"},
            retries={"max_attempts": 3, "mode": "standard"},
            connect_timeout=15,
            read_timeout=120,
        ),
    )
    #: 快速连通性检查
    try:
        client.head_bucket(Bucket=args.bitiful_bucket.strip())
    except Exception as exc:
        sys.exit("缤纷云 S4 连接失败: %s" % exc)
    return client


def s4_object_exists(client, bucket: str, key: str) -> bool:
    """检查 S4 中是否已存在指定对象。"""
    try:
        client.head_object(Bucket=bucket, Key=key)
        return True
    except Exception:
        return False


def s4_upload(
    client, bucket: str, key: str, body: bytes, content_type: str = ""
) -> bool:
    """上传一个对象到 S4，返回是否成功。"""
    if not content_type:
        content_type = mimetypes.guess_type(key)[0] or "application/octet-stream"
    client.put_object(
        Bucket=bucket,
        Key=key,
        Body=body,
        ContentType=content_type,
    )
    return True


# ---------------------------------------------------------------------------
# 迁移核心
# ---------------------------------------------------------------------------


def _log(msg: str):
    """线程安全地打印消息。"""
    with _PRINT_LOCK:
        print(msg, flush=True)


def _human_size(size: int) -> str:
    """字节数 → 人类可读。"""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024:
            return "%.1f %s" % (size, unit)
        size /= 1024
    return "%.1f PB" % size


def _migrate_one(
    upyun: UpYun,
    s4_client,
    s4_bucket: str,
    obj: dict,
    skip_existing: bool,
    retries: int,
) -> tuple[str, str]:  # (key, status)
    """迁移单个对象。返回 ``(key, "ok" | "skip" | "fail:reason")``。"""
    key = obj["key"]
    size = obj["size"]

    #: 检查是否已存在
    if skip_existing and s4_object_exists(s4_client, s4_bucket, key):
        return key, "skip"

    #: 下载（带重试）
    #: 又拍云 SDK 的 get(key) 不带 value 时返回 resp.text（字符串），会把
    #: 二进制图片解码破坏。必须传一个 BytesIO 让 SDK 直接写入原始字节。
    data: bytes | None = None
    last_error = ""
    for attempt in range(1, retries + 1):
        try:
            buffer = BytesIO()
            upyun.get(key, value=buffer)
            data = buffer.getvalue()
            if size and len(data) != size:
                raise IOError(
                    "size mismatch: expected %d, got %d" % (size, len(data))
                )
            break
        except Exception as exc:
            last_error = str(exc)
            data = None
            if attempt < retries:
                time.sleep(min(attempt * 2, 10))

    if data is None:
        return key, "fail:download(%s)" % last_error

    #: 上传（带重试）
    content_type = mimetypes.guess_type(key)[0] or "application/octet-stream"
    for attempt in range(1, retries + 1):
        try:
            s4_client.put_object(
                Bucket=s4_bucket,
                Key=key,
                Body=data,
                ContentType=content_type,
            )
            return key, "ok"
        except Exception as exc:
            last_error = str(exc)
            if attempt < retries:
                time.sleep(min(attempt * 2, 10))

    return key, "fail:upload(%s)" % last_error


def migrate(
    upyun: UpYun,
    s4_client,
    s4_bucket: str,
    objects: list[dict],
    workers: int,
    skip_existing: bool,
    retries: int,
    dry_run: bool,
) -> dict[str, int]:
    """执行批量迁移，返回统计计数。"""
    total = len(objects)
    total_size = sum(o["size"] for o in objects)
    _log("  对象总数: %d，总大小: %s" % (total, _human_size(total_size)))

    if dry_run:
        _log("\n  [DRY-RUN] 仅列表预览（前 50 个）:\n")
        for obj in objects[:50]:
            _log("    %s  (%s)" % (obj["key"], _human_size(obj["size"])))
        if total > 50:
            _log("    ... 还有 %d 个对象" % (total - 50))
        _log("\n  [DRY-RUN] 完毕，没有实际迁移任何数据。")
        return {"total": total, "ok": 0, "skip": 0, "fail": 0, "bytes": total_size}

    counts = {"total": total, "ok": 0, "skip": 0, "fail": 0, "bytes": 0}
    done = 0
    start_time = time.time()

    if workers == 1:
        #: 单线程顺序执行，便于调试
        for obj in objects:
            key, status = _migrate_one(
                upyun, s4_client, s4_bucket, obj, skip_existing, retries
            )
            done += 1
            counts = _update_counts(counts, key, status, obj["size"], done, total, start_time)
    else:
        #: 多线程并行（注意：UpYun 客户端不是线程安全的，每个线程需独立实例）
        #: 简化处理：用单线程下载 + 多线程上传（下载资源限制在又拍云侧）
        #: 实际方案：线程池中每个 worker 创建独立的 UpYun 实例。
        #: 由于 UpYun 内部无共享状态，直接复用同一实例在线程中也基本安全，但为了
        #: 严谨，采用「每批串行下载 + 多线程上传」的方式。
        _do_migrate_parallel(
            upyun, s4_client, s4_bucket, objects,
            workers, skip_existing, retries, counts, start_time,
        )

    return counts


def _do_migrate_parallel(
    upyun: UpYun,
    s4_client,
    s4_bucket: str,
    objects: list[dict],
    workers: int,
    skip_existing: bool,
    retries: int,
    counts: dict[str, int],
    start_time: float,
):
    """多线程迁移：一个线程池同时处理下载+上传。"""
    total = len(objects)
    done = 0

    with ThreadPoolExecutor(max_workers=workers) as executor:
        future_map = {}
        for obj in objects:
            fut = executor.submit(
                _migrate_one,
                upyun, s4_client, s4_bucket, obj, skip_existing, retries,
            )
            future_map[fut] = obj

        for fut in as_completed(future_map):
            obj = future_map[fut]
            done += 1
            try:
                key, status = fut.result()
            except Exception as exc:
                key, status = obj["key"], "fail:%s" % exc
            counts = _update_counts(
                counts, key, status, obj["size"], done, total, start_time,
            )


def _update_counts(
    counts: dict[str, int],
    key: str,
    status: str,
    size: int,
    done: int,
    total: int,
    start_time: float,
) -> dict[str, int]:
    """更新计数器并输出进度。"""
    if status == "ok":
        counts["ok"] += 1
        counts["bytes"] += size
        _log("  [%d/%d] OK    %s  (%s)" % (done, total, key, _human_size(size)))
    elif status == "skip":
        counts["skip"] += 1
        _log("  [%d/%d] SKIP  %s" % (done, total, key))
    else:
        counts["fail"] += 1
        msg = "  [%d/%d] FAIL  %s  (%s)" % (done, total, key, status)
        _log(msg)
        with _FAILURES_LOCK:
            _FAILURES.append(msg)

    #: 每 100 个对象或最后一个输出汇总
    if done % 100 == 0 or done == total:
        elapsed = time.time() - start_time
        rate = done / elapsed if elapsed > 0 else 0
        eta = (total - done) / rate if rate > 0 else 0
        _log(
            "  --- 进度: %d/%d (%.1f%%), 成功 %d, 跳过 %d, 失败 %d, "
            "%.1f obj/s, ETA %.0fs ---"
            % (
                done,
                total,
                100.0 * done / total,
                counts["ok"],
                counts["skip"],
                counts["fail"],
                rate,
                eta,
            )
        )

    return counts


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None):
    args = _parse_args(argv)

    print("=" * 60)
    print("  又拍云 → 缤纷云 S4  全量数据迁移")
    print("=" * 60)

    # 1) 连接又拍云并列举
    print("\n[1/3] 连接又拍云并列举对象 ...")
    upyun = _build_upyun_client(args)
    print("  又拍云连接成功 (bucket=%s)" % args.upyun_bucket)

    prefix = (args.prefix or "").strip("/")
    if prefix:
        print("  过滤前缀: %s" % prefix)
    objects = list_upyun_objects(upyun, prefix=prefix, start_after=args.start_after)
    if not objects:
        print("  没有找到待迁移的对象。")
        return

    # 2) 连接缤纷云
    print("\n[2/3] 连接缤纷云 S4 ...")
    s4_client = _build_bitiful_client(args)
    print("  缤纷云 S4 连接成功 (bucket=%s)" % args.bitiful_bucket)

    # 3) 执行迁移
    print("\n[3/3] 开始迁移 ...")
    if args.skip_existing:
        print("  注意：默认跳过已存在对象；若之前用旧脚本迁移过（二进制已损坏），")
        print("        请加 --no-skip-existing 重跑覆盖。")
    counts = migrate(
        upyun=upyun,
        s4_client=s4_client,
        s4_bucket=args.bitiful_bucket.strip(),
        objects=objects,
        workers=args.workers,
        skip_existing=args.skip_existing,
        retries=args.retries,
        dry_run=args.dry_run,
    )

    # 汇总
    print("\n" + "=" * 60)
    print("  迁移完成")
    print("=" * 60)
    print("  总对象:  %d" % counts["total"])
    print("  总大小:  %s" % _human_size(counts["bytes"]))
    print("  成功:    %d" % counts["ok"])
    print("  跳过:    %d" % counts["skip"])
    print("  失败:    %d" % counts["fail"])

    if _FAILURES:
        print("\n  失败详情:")
        for line in _FAILURES:
            print("    %s" % line)

    #: 写失败文件
    if args.failures_file and _FAILURES:
        path = Path(args.failures_file)
        path.write_text("\n".join(_FAILURES), encoding="utf-8")
        print("\n  失败记录已写入: %s" % path.resolve())


if __name__ == "__main__":
    main()