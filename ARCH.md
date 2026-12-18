# sapic v2 架构文档

本文描述 sapic v2 的运行时组成、代码分层、数据模型与扩展点。部署步骤见 [docs/deploy.md](./docs/deploy.md)，
编码约定见 [AGENTS.md](./AGENTS.md)；v1 代码已从仓库移除。

## 1. 定位

- **API-only 后端 + 独立前端**：`server/` 只提供 `/api/v2/*` 与 `/raw/<sha>`，`web/` 是独立的
  Vue 3 SPA，两者通过 HTTP 同源交互，生产环境由同一个 nginx 站点提供服务。
- **Peewee ORM + 真实数据库**（PostgreSQL / MySQL / SQLite 三选一），不再像 v1 那样以 Redis 为主存储。
  Redis 只在显式配置 `sapic_redis_url` 时用作 `/raw` 的可选解析缓存，不配也能运行（多 worker 各缓存各的）。
- **存储后端插件化**：图片落到哪个后端由「用户标签分流 + 管理员指定的兜底后端 + 驱动钩子」决定，
  每张图片只写一个后端，新增驱动不需要改核心代码。
- 当前版本：`server/sapic/version.py` 的 `__version__`。

## 2. 运行时组件

```
                    ┌──────────────────────────────────────────┐
  浏览器 ──HTTPS──▶ │ nginx                                    │
                    │  /        → web/dist（SPA，try_files）    │
                    │  /api/v2  → 127.0.0.1:9514（gunicorn）    │
                    │  /raw/    → 127.0.0.1:9514               │
                    └───────────────┬──────────────────────────┘
                                    │ WSGI
                    ┌───────────────▼──────────────────────────┐
                    │ gunicorn（gevent workers，可多实例）       │
                    │  Flask app（create_app 工厂）             │
                    │   ├─ Peewee → PostgreSQL/MySQL/SQLite    │
                    │   └─ 存储驱动钩子 → 本地目录 / 对象存储     │
                    └──────────────────────────────────────────┘
```

要点：

- **无状态**：登录态放在签名 Cookie 里（`sapic_sid`），服务端不存会话，所以可以随意加 worker / 加实例。
- **启动即迁移**：`create_app()` 内部调用 `migrations.auto_upgrade()`，多 worker 同时启动时会串行化并在
  锁冲突时重试，因此发布新版本不需要单独执行迁移（`flask sa upgrade` 只是运维兜底）。
- **静态资源**：后端不托管前端构建产物，`web/dist` 交给 nginx / CDN。

## 3. 代码分层

```
server/sapic/
├── __init__.py        create_app()：配置 → DB → 迁移 → 认证 → 钩子 → 蓝图 → 错误处理
├── version.py         __version__
├── cli.py             flask sa upgrade / create-admin
├── basis/             基础设施（不依赖业务）
│   ├── common.py      as_bool / as_int / is_dev
│   ├── conf.py        配置类 + load_config()（默认值 ← .cfg ← 环境变量 → 校验）
│   ├── db.py          Peewee DatabaseProxy / 请求级连接生命周期
│   ├── errors.py      ApiError / ErrorCode / errorhandler
│   └── vars.py        BASE_DIR / ENV_PREFIX / Cookie 名 / 常量
├── libs/              与 Web 无关的业务封装
│   ├── auth.py        Cookie 会话、PAT（scopes）、CSRF、login_required / admin_required
│   ├── users.py       注册、认证、OIDC 建号、资料、purge_user
│   ├── albums.py      相册、默认/系统相册、共享授权
│   ├── images.py      图片生命周期：创建、查询、可见性、删除、远程抓取
│   ├── storage.py     backend 解析、驱动调用（upimg_save / upimg_delete）、直链
│   ├── rawcache.py    私有/私有桶 relay 图片的本机磁盘字节缓存（data/cache/raw/sha/<sha>/）
│   ├── hook.py        HookManager：清单聚合、插槽渲染、动作、数据集、热加载
│   ├── hook_pkg.py    第三方钩子包（pip install --target / 市场列表 / 卸载）
│   ├── release.py     后台版本更新检测（GitHub release + 进程内缓存）
│   ├── ui.py          声明式 UI 词表与清洗（唯一可信来源）
│   ├── settings.py    站点设置读写（settings 表 + DEFAULTS）
│   └── mail.py        邮件投递
├── models/            Peewee 模型（BaseModel + 各表）
├── migrations/        版本化迁移（MIGRATIONS 列表，必须幂等）
├── utils/
│   ├── common.py      纯工具（游标编解码等，无 Flask 上下文）
│   └── web.py         响应信封 ok()、游标分页 paginate()、签名 Cookie 读写
├── views/             蓝图与路由（薄封装）
└── hooks/             内置钩子，一个 .py 一个插件
```

**依赖方向单向**：`views → libs/utils → models/basis`。

- `utils/web.py` 依赖 Flask 上下文，禁止被非 Web 模块导入；
- `libs/hook` 依赖 `libs/ui` 做节点清洗；
- `hooks/*` 只被 `libs/hook` 按需导入，禁止反向依赖业务层；
- 通用函数放 `libs/`，纯工具放 `utils/common.py`，依赖 `request`/`g` 的放 `utils/web.py`；
- v1 的产物只剩 `tools/migrate_v1_to_v2.py`（Redis → 关系库 + 存储驱动重传）。
  v1 的 `/api/upload` 兼容端点已移除，客户端统一走 `/api/v2/upload`（配置见 `docs/usage.md`）。

## 4. 请求生命周期

1. `before_request`：生成/透传 `X-Request-Id`（`g.request_id`），按需打开数据库连接。
2. 认证装饰器（`login_required` / `admin_required`）解析凭据：
   - `Authorization: Bearer sp_...`（PAT）→ `ApiToken.token_hash` 查表 → 校验过期/吊销/账号状态 → 得到 `scopes`；
     只有 `/api/v2/userscript.user.js` 另接受 `?token=`（油猴管理器取脚本时无法带请求头），令牌须含 `upload` scope；
   - 否则读签名 Cookie `sapic_sid`（`{uid, sv, csrf}`）→ `User.session_version == sv` 才算有效会话。
3. 视图只做参数解析与鉴权，业务下沉到 `libs/`。
4. 响应统一由 `utils/web.ok()` 包成 `{"code": "OK", "message": "", "data": ...}`；异常走
   `ApiError`（`code` 为 `ErrorCode` 名、`message` 为英文）或 `HTTPException` 的 `errorhandler`。
5. `after_request`：回写 `X-Request-Id`，必要时下发/清除 Cookie。

### API 约定

| 项 | 约定 |
| --- | --- |
| 前缀 | `/api/v2`（`views/__init__.API_PREFIX`），油猴脚本 `userscript`（`/api/v2/userscript.user.js`）也在其中，反代只需 `/api/` 一条规则；只有 `public`（`/raw/<sha>`）例外，挂根路径 |
| 成功信封 | `{"code": "OK", "message": "", "data": {...}}` |
| 失败信封 | `{"code": <ErrorCode>, "message": "<英文>", "data": null}` |
| 列表分页 | 游标分页，`?limit=&cursor=`，返回 `items / next_cursor / has_more / limit`，按 `(created_at, id)` 倒序 |
| 写操作鉴权 | Cookie 会话需 `X-CSRF-Token`；PAT 按 scope（`read`/`upload`/`write`/`admin`）限制 |

主要端点：`auth/*`（登录、注册、OIDC、PAT、邮箱）、`uploads`、`images`、`albums`（含 shares）、
`plaza`、`settings`（管理员）、`users`（管理员）、`review`（管理员，审核队列）、
`scheduler`（管理员，定时任务状态）、`hooks`（管理员的动作与数据集）、
`site`（公开站点信息）、`health`。完整清单见 `server/README.md`。

`message` 固定英文原文，界面文案由前端 `web/src/i18n`（`zh.js` / `en.js`）提供；后端消息还要经
`web/src/api/messages.js` 映射（英文界面直接用原文）。该词典以「后端消息原文」为键，另有若干 ``%``
拼接的模板规则与 `ErrorCode` 级兜底，所以**新增或修改后端 `ApiError` 文案时要同步这个文件**，
否则界面只能显示按 `code` 兜底的中文（丢失细节，但不会漏英文）。

### 上传接口流程

`POST /api/v2/upload` 是图片新增的唯一入口（浏览器、PicGo / uPic / Typora / ShareX 等客户端都走它），
头像接口走同一套 `create_image`：

```
客户端 ──POST /api/v2/upload──▶ views/uploads.py
                                   │  multipart: file 或 url（二选一）
             ┌─────────────────────┼─────────────────────┐
             ▼                     ▼                     ▼
        upload_enabled        scope=upload / 会话      账号状态
        冻结检查              匿名开关                 上传权限
             └─────────────────────┼─────────────────────┘
                                   ▼
                       file 直读 或 url 服务端抓取
                    download_image（直连优先，失败才用代理）
                                   ▼
                   后缀白名单 → 大小上限 → 标签配额
                                   ▼
                 album_id → can_write；否则令牌相册 / 默认相册
                                   ▼
                             create_image
                 清洗文件名 → 剥 EXIF/XMP → imgproc 处理
                 → 探测宽高 → sha / object_key
                                   ▼
                       resolve_upload_backend
                    （标签分流 → upload_backend_id）
                                   ▼
                    save_object → HookManager.upimg_save
                                   ▼
                       存储驱动钩子 → 本地目录 / 对象存储
                                   ▼
                     db.atomic(): Image.create(...)
                 （对象先落盘；DB 失败时补偿 upimg_delete）
                                   ▼
                    201 OK { image: serialize_image(...) }
                    src 按 link_mode 给直链或 /raw/<sha>
```

要点：

- **两条输入路径**：`file` 直接读 multipart 字节；`url` 由服务端用 `download_image` 抓取，
  先直连、抓不到才用 `upload_fetch_proxy`（默认仅管理员，可按用户标签开放；匿名恒直连），
  这条路径保留公网地址校验（`allow_private=False`），与 `/raw` 的读取校验不同。
- **校验顺序**：站点冻结 → 鉴权/匿名 → 取字节 → 后缀与大小 → 标签配额 → 相册归属 → 有效期。
  单文件大小按图片/视频分别取上限，进程级 `MAX_CONTENT_LENGTH` 是整请求硬门槛。
- **单后端写入**：`resolve_upload_backend` 先看 `label_backend_map` 标签分流，再回落管理员指定的
  `upload_backend_id`；命中多个不同后端或目标不可用直接拒绝（403 / 503），不做优先级回退，
  也不再异步补副本（见第 6 节）。
- **一致性**：对象写入成功才写 `images` 行；DB 写入失败时尽力调用 `upimg_delete` 补偿，
  避免留下孤儿对象。写入后再由 `serialize_image` 按 `link_mode` 生成对外 `src`。

## 5. 数据模型

| 表 | 作用 | 关键点 |
| --- | --- | --- |
| `users` | 账号 | `username` 唯一且不可改（参与上传路径）；`session_version` 自增即吊销全部会话；`oidc_issuer`+`oidc_subject` 联合唯一 |
| `user_settings` | 个人设置 | `(user, key)` 唯一 |
| `albums` | 相册 | `owner_id` 可空（系统相册）；`is_default` 标记兜底相册；`visibility` / `plaza` |
| `album_shares` | 相册共享 | `(album, grantee)` 唯一，`permission` = `read`/`write`，`expires_at` 过期即失效 |
| `images` | 图片元数据 | `sha` 是公开标识；`width`/`height` 为上传时从文件头解析的像素尺寸；`backend_id` / `object_key` / `object_url` / `etag` / `store_state` 记录唯一对象的位置与写入状态；`visibility` 为空表示跟随相册；`plaza` 三态；`source_url` 非空表示外链登记（不下载、无对象）；`expire_at` 为空表示永久，到期即视为不存在并被硬删除；软删除用 `status`/`deleted_at` |
| `storage_backends` | 存储后端实例 | `hook_name` 指向驱动钩子；`scope` = `system`（管理员维护默认存储，兼容旧值 `global`）；`priority` 只在自动挑选兜底后端时使用；`visibility` = `public`（直链）/`private`（私有桶，经 `/raw` 签名转发） |
| `api_tokens` | PAT | 只存 `token_hash`，`scopes` 为 JSON 数组 |
| `upload_tickets` | 上传票据 | 结构已就绪，接口尚未开放 |
| `settings` | 站点设置 | `key` 唯一，值为 JSON |
| `schema_version` | 迁移记录 | 版本号 + 名称 |

迁移位于 `server/sapic/migrations/__init__.py` 的 `MIGRATIONS`：`v001 initial`、`v002 album_ownership`、
`v003 image_tags`、`v004 image_visibility_without_shared`、`v005 plaza`、`v006 image_source_url`、
`v007 storage_scope_system`、`v008 image_expire_at`、`v009 image_dimensions`、
`v010 user_status_reason`、`v011 storage_visibility`。
新增结构变更必须追加幂等迁移，不要直接改线上表。

## 6. 存储与单后端对象

- 驱动 = `hooks/` 下的模块（`up2local` / `up2github` / `up2gitee` / `up2qiniu` / `up2upyun`），
  必须实现 `upimg_save(filename, stream, upload_path, backend)` 与 `upimg_delete(...)`；
  私有桶再加可选读契约 `upimg_url(save_result, backend, expires)`（返回临时读地址，或地址 + 追加请求头）。
- backend = 驱动的一份配置（bucket、目录、加速域名等），`config` 与钩子级默认配置在
  `libs/storage.driver_backend()` 合并，backend 行优先；`up2local` 未配置 `root` 时用 `STORAGE_DIR`。
- 每张图片只归属一个后端：`images.backend_id` 指向写入时的 `StorageBackend` 行，
  `object_key` / `object_url` / `etag` / `store_state` 记录该对象的位置与状态。写入目标由
  `libs/storage.resolve_upload_backend(owner)` 决定：先查 `label_backend_map` 标签分流，
  再回落站点设置 `upload_backend_id`；命中多个不同后端或目标不可用直接拒绝（403 / 503），
  不按 `priority` 回退，也不再异步补副本。
- 读取（`/raw`，以及 `link_mode=direct` 时的公开图直链）只认这一个后端：本地对象
  `send_file`，公开桶按 `link_mode` 决定 302 或代理，私有桶由 `object_url` 签发临时地址后
  sapic 流式转发（不暴露源站）。`link_mode` 三态：`direct`（默认，`src` 直接给存储直链，
  私有图仍走 `/raw`）、`raw-proxy`（完全代理，公开图也由 sapic 转发，且**不缓存**跳转决策）、
  `raw-jump`（公开图 302 到存储直链、私有图代理）。302 一律 `no-store`；
  `raw-jump` / `direct` 下公开图的解析结果缓存 30 秒（`libs/cache.py`），命中缓存仍重跑
  鉴权与防盗链。`/raw` 每次读取都先过 `can_view`：私有图只认所有者/管理员（或被共享者），
  其他人 403；无会话的客户端可附 `?token=<PAT>`（需 `read` scope），带 URL 令牌的响应
  一律 `no-store` + `no-referrer`。
- **本机字节缓存**（`libs/rawcache.py`）只服务 relay 路径上的私有图/私有桶图片（视频、
  Range 未命中请求与外部 `source_url` 不写入）：默认目录 `data/cache/raw/sha/<sha>/`，
  总容量 1 GiB、单对象 30 MiB、TTL 7 天（`RAW_CACHE_*` 进程配置）。命中时 `send_file`
  直接返回（带 `ETag`/`Last-Modified`，支持 Range/304），未命中边转发边写临时文件再原子
  改名；删图、过期清理与存储迁移同步失效，缓存失败只降级转发。`/raw/<sha>?download=1`
  强制 relay 并带原始文件名的 `Content-Disposition`；`?thumb=1` 对图片用 `thumb_suffix`、
  对视频用 `video_thumb_suffix`（未配置则列表 `thumb` 为空）。
- 存储 key 固定为 `{用户}/{年}/{月}/{日}/{ASCII 文件名}-{sha 片段}.{ext}`。
- **外链登记**（`images.source_url`）：只登记地址、不下载、不产生对象。`raw-proxy` /
  `raw-jump` 下 `src` 都是 `/raw/<sha>`；`raw-jump` / `direct` 下 `/raw` 把公开图 302
  到源站，`raw-proxy` 下由 `_proxy` 转发。私有图一律由 `/raw/<sha>` 转发；删除记录只删
  元数据，不触碰源站。
- **后端归属（scope）**：`StorageBackend` 只有系统级行（`system` / `global`），由管理员在
  后台维护、启停和单选为默认上传存储；用户自定义后端已移除。
- **对外链接（`link_mode`）**：默认 `direct`，公开图对外直接给存储直链，私有图仍走
  `/raw/<sha>`；`raw-jump` 让所有图片保持 `/raw` 出口但把公开图 302 到存储直链，`raw-proxy`
  则把公开图也收进来、字节全部由 sapic 转发。只有 `raw-proxy` 能让防盗链、IP 访问控制与
  限速覆盖每一次读取；默认直链与 `raw-jump` 的 302 之后 sapic 不在链路上，规则只能在
  CDN/nginx 上配。
- **后端 visibility**：`public`（默认）= 桶公有读，公开图在 `raw-jump` / `direct` 下可 302
  到直链；
  `private` = 桶私有读，`/raw` 向驱动要 `upimg_url` 签发的临时读地址后由 sapic 转发（URL 或
  URL + headers，如又拍的 `Authorization`/`Date`），桶始终不对外。`private` 只能给实现了
  `upimg_url` 的驱动（`up2local` 例外，直接读盘），否则建/改后端时 400。
- **私有图**（图片可见性）固定走 `/raw/<sha>`，远程对象流式转发不暴露源站；后端是 `private` 时同样如此。
- `direct` 模式下的直链只取该图片自己的 `object_url`；私有桶或本地后端没有可用直链时
  回落到 `/raw`，不会借用其它后端的地址。
- 后端地址由服务端产生，`/raw` 转发时 `open_remote(allow_private=True)` 跳过公网校验（自建 MinIO 在
  `10.x` 也能读）；URL 上传那条路仍保留 SSRF 白名单，二者不能混用。
- **防盗链**（`libs/hotlink.py`）只作用于 `/raw/<sha>` 上的公开图：图片所有者决定是否开启
  （`hotlink_enabled`）与放行域名（`hotlink_allow_hosts`，本站域名永远放行，`*.example.com` 只匹配
  子域）；没有 `Referer` 的请求是否放行是**站点级**开关 `hotlink_allow_empty`。命中拦截返回 403 且
  `no-store`（`/raw` 平时是 7 天 `immutable`），放行时降级为 `private` 并 `Vary: Referer`，避免共享
  缓存把校验绕过去。私有图不受影响（已有 `can_view`，且会话 Cookie 是 `SameSite=Lax`）。
  `link_mode=raw-jump` 的 302 目标与 `direct` 的公开直链不经过 sapic，这些规则需要在
  CDN/nginx 侧另配。
- 站点级门槛有 `raw_rate_limit`（独立于 API 的每分钟配额，默认 100）与
  `ip_access_mode` + `ip_access_list`（`libs/access.py`，覆盖所有页面、API 与 `/raw`；
  IPv4/IPv6/CIDR，列表为空时规则不生效，环回地址始终放行）。另有默认开启的 User-Agent
  过滤（`ua_control_enabled` / `ua_allow_empty` / `ua_block_keywords`）。
  只有 `link_mode=raw-proxy` 能让限速覆盖每一次字节读取；`raw-jump` 下限速只覆盖
  `/raw` 入口那次请求。
- 后端行（`storage_backends`）由「启用的存储钩子」自动派生：启动时与每次 `list_backends()` 都会
  `sync_backends()`，为每个启用的 `catalog=upload` 钩子补一行。**存储驱动的凭据只配在后端行**
  （`config`，新增/修改时按 `config_schema.required` 校验，缺项报 400 且列表标「待配置」）；
  早期版本存在 `hooks_config` 里的值会在同步时搬进后端行，`driver_backend()` 仍保留「后端覆盖钩子默认值」
  的合并逻辑以兼容旧配置。管理接口 `GET/POST/PATCH/DELETE /api/v2/backends`（`views/backends.py`，
  仅管理员）负责改优先级、启停、单独配置与删除。
- 写入目标由 `resolve_upload_backend` 决定（标签分流优先，否则 `upload_backend_id`）；`priority`
  只在全新安装或兜底后端被删时自动挑选一个后端。读图只认图片自己的 `images.backend_id`，
  不跨后端回退。因此被设为兜底或仍有图片在用的后端不许禁用/删除（409），也不许把最后一个
  启用后端关掉；删掉某驱动的最后一行等价于停用该钩子，否则下次同步会把它建回来。

## 7. 权限模型（相册为维度）

- 每张图片必须属于一个相册：登录用户 → 自己的默认相册，匿名上传 → 系统相册（`owner_id` 为空）。
- 有效可见性 = 单图 `images.visibility` 优先，为空则跟随相册 `albums.visibility`。
- 共享用 `album_shares`：`read` 只能浏览，`write` 允许把图片上传进该相册（仍不能动别人的图片）；
  过期授权等同不存在，鉴权统一走 `libs/albums.share_for()`。
- 个人图库（`GET /api/v2/images`）只含自己的图片 + 共享给自己的相册，**不含他人公开图片**；
  公开曝光走广场（`plaza_enabled` 默认关闭），广场只是曝光渠道，不改变可见性判定。
- 管理员也一样：`scope=all` 才切到「全站」，且**只列公开图片**（`libs/images.public_condition`），
  私有/共享相册里的图只能靠授权或直链；匿名图落在系统相册（`owner_id` 为空、始终 public），
  它以 `role=system` 出现在管理员的相册列表里，可用 `album_id` 筛选。
- 只有 `status=1`（正常）的账号能登录、持有会话或使用 PAT；禁用/拒绝会自增 `session_version`。

## 8. 钩子体系（声明式 UI 插件）

钩子用数据描述自己的界面，核心只做清洗与执行，前端不认识任何插件名：

| 钩子函数 | 作用 |
| --- | --- |
| `hook_manifest()` | `{title, catalog, config_schema, actions, data_sources, slots}` |
| `slot_<name>(context, values)` | 渲染某插槽的节点树 |
| `action_<name>(payload, context, values)` | `{code, message, toast, refresh}` |
| `data_<name>(query, context)` | `{items, total}` |

- 节点词表见 `libs/ui.py`（唯一可信来源），未知类型/键、非法 `href`、未声明的 `action` 一律丢弃。
- `slots` 必须在白名单内；`admin.*` 插槽与 `scope: "admin"` 的动作、数据集接口只允许管理员。
- 内置钩子：`up2local`、`up2github`、`up2gitee`、`up2qiniu`、`up2upyun`、`imgproc`（图片后处理）、
  `oidc`（OIDC 统一登录）、`sendcloud`（SendCloud 邮件通道）。启用状态与配置存在 `settings.hooks_state` / `hooks_config`，
  第三方模块名存 `hooks_imported`，包目录 `HOOK_PKG_STORAGE_DIR`（默认 `data/hooks`）只加入
  `sys.path`、参与扫描的是模块名，所以 `pip install --target` 装进去的包可按模块名 import，
  而其依赖不会被当成钩子执行。
- 第三方包的安装与市场在 `libs/hook_pkg.py`：`POST /hooks/install` 跑 `pip install --target`
  （admin、包名与镜像校验、180s 超时），`GET /hooks/market` 拉官方 `list.json` 并缓存 6 小时、
  按 `page` / `page_size` 服务端分页返回，条目需声明 `appversion` 主版本 ≥ 2 才展示
  （V1 的 `slot_*` 契约与 v2 的 `hook_manifest()` 不兼容，已加载的条目例外），
  `DELETE /hooks/import/<module>?purge=1` 连同包文件一起删除。市场列表只是数据源，
  钩子加载始终以 `hooks_imported` + 目录扫描为准。
- **扩展点契约集中在 `libs/ext.py`**：`__catalog__` 决定 kind（`auth`→provider、
  `upload`→driver、`processor`→processor、`moderator`→moderator、`mail`→mail，其余为纯界面钩子），
  必需函数缺失时清单里的 `warnings` 会点明。认证流程（`views/auth`）、存储解析（`libs/storage`）、
  后台接口都问它，不再各自 `getattr` 判断，第三方 Provider/驱动因此无需改核心代码。
  契约细节见 `docs/extend/`。
- 内容审核（`moderator`）是**先发后审**：`flask sa review-pending` 扫描 `review_state IS NULL`
  的图，每行原子抢占后才调 `review_image`，结论写 `review_state`（`pass` / `block`，失败留空重试）。
  `block` 只让 `can_view` 与 `public_condition` 挡住公开口径，记录与文件都保留；管理员通过
  `views/review.py` 的接口放行，或 `purge_image` 物理删除（与过期清理同一条路径）。
- 内置钩子（`up2qiniu` / `up2upyun` / `up2github` / `up2gitee` / `oidc` / `sendcloud` / `imgproc`）用到的
  SDK 属基本能力，统一放在 `server/requirements/base.txt`；第三方钩子作为独立 pip 包自带依赖，
  代码里仍用 `try/except ImportError` 兜底给出「请安装 X」的提示。

## 9. 配置与站点设置

- **进程配置**（`basis/conf.py`）：类默认值 ← `server/.cfg` ← `sapic_*` 环境变量，启动时校验
  （`SECRET_KEY` 长度与生产非默认值、`MAX_UPLOAD`/`SESSION_TTL` 为正整数、`STORAGE_DIR` 为绝对路径）。
- **站点设置**（`libs/settings.py` 的 `DEFAULTS`，存 `settings` 表）：站点展示、上传白名单/大小/视频开关、
  URL 抓取代理（`upload_fetch_proxy`，直连失败才用）、注册与审核、`password_login`、默认相册可见性、
  `plaza_enabled`、SMTP（465/994 走隐式 SSL、其余端口按 `tls` 走 STARTTLS）、钩子状态等。
  发信通道由 `libs/mail.mail_ready()` 统一判定：启用的 `mail` 类钩子（如 `sendcloud`）配置完整时优先，
  否则用 SMTP；后台测试邮件与 `GET /site` 的 `mail_enabled` 都走这个判定。后台
  `GET/PUT /api/v2/settings` 维护，前台通过 `GET /api/v2/site` 读取展示字段。
- 新增配置项必须同时接入「后台表单 + 实际生效点」，避免只存不用。

## 10. 前端结构（web/）

- Vue 3 + Vite + Element Plus（`unplugin-auto-import` / `unplugin-vue-components` 按需引入）、Pinia、vue-router（history 模式）。
- `api/client.js` 统一封装信封解析、CSRF、401 回调与错误归一；页面不直接 `fetch`。
- `layout/AppLayout.vue` 提供背景/导航/页脚；`layout/AdminLayout.vue` 是后台外壳（侧栏 + `router-view`），
  四个管理页挂在 `/admin` 父路由下切换（`/admin` 与 `/admin/setting` 都直接渲染站点设置）；
  `router/index.js` 的守卫让未登录或非管理员访问后台路由时**原地渲染 404**，不跳登录页；
  `components/hook/*` 按后端节点树递归渲染钩子 UI。
- 开发期通过 Vite 代理把 `/api` 与 `/raw/` 转发到 `127.0.0.1:9514`，保持同源以便 Cookie 会话生效。

## 11. 扩展点速查

| 需求 | 落点 |
| --- | --- |
| 新增 API | `views/xxx.py` 建蓝图 + `views/__init__.register_blueprints` 注册，业务写 `libs/` |
| 新增表/字段 | `models/` 加模型 + `migrations/MIGRATIONS` 追加幂等迁移 |
| 新增配置项 | `basis/conf.py`（进程级）或 `libs/settings.DEFAULTS`（站点级）+ 生效点 |
| 新增存储驱动 | `hooks/up2xxx.py` 声明 `__catalog__="upload"` + 实现 `upimg_save` / `upimg_delete`（私有桶再加 `upimg_url`），启用钩子后自动出现后端行；契约见 `libs/ext.py` 与 `docs/extend/storage.md` |
| 新增登录 Provider | `__catalog__="auth"` + `oidc_authorize_url` / `oidc_exchange`（可选 `identity_issuer`），核心自动暴露 `/auth/oidc/<模块名>`；见 `docs/extend/provider.md` |
| 新增邮件通道 | `__catalog__="mail"` + `send_mail(config, to, subject, body)`（可选 `mail_ready(config)` 报告配置是否完整），启用并配好后优先于 SMTP；见 `libs/mail.py` |
| 新增后台界面块 | 钩子 `slot_admin_*` 返回节点树 |
| 新增后台动作 | 钩子 `action_<name>`，涉及路径/凭据的标 `scope: "admin"` |
| **用户自定义存储** | 已移除：`_v023_single_backend` 迁移删除了 `user_backends` 表与 `allow_user_backends` / `user_backend_limit` 设置，后端只由管理员在后台维护（系统级） |

## 12. 已知限制

- 单后端写入，不做多副本扇出：每张图片只归属一个 `StorageBackend`，标签分流命中多个后端会直接拒绝。
  历史图片不会自动回填到新加的后端，也没有 CRC/存在性对账与自动修复。
- 上传票据（Upload Ticket）接口仍在待实现列表；存储后端已可管理，但还没有「按用户分配后端」的 UI。
- 钩子目前是「声明即信任 + 词表清洗」，没有签名校验。
- 本地账号只保存一组 `(oidc_issuer, oidc_subject)`：同时接入多个登录 Provider 时，
  同一账号只能绑定其中一个，再绑定会覆盖旧的；多身份并存需要单独的身份表。
- 删除账号（`libs/users.purge_user`）是硬删除，不可恢复。
