# API 参考

```{note}
**接口详情以在线文档为准**：`GET /api/v2/docs` 是 Swagger UI（可交互、可试请求），
文档源是 `GET /api/v2/openapi.json`（OpenAPI 3.0，可直接导入 Apifox / Postman /
Insomnia）。两者都支持 `?lang=zh|en`（页面右上角可切换）；不带该参数时跟随浏览器
`Accept-Language`，认不出用中文。本文只保留跨接口的约定、鉴权流程与业务规则——**路径、参数、
请求体、响应字段一律以在线文档为准**，不要在这里重复维护。
```

## 约定

- 业务接口前缀 `/api/v2`，请求与响应都是 JSON（上传除外，走 `multipart/form-data`）。
- 根路径上还有一个不属于 `/api/v2` 的端点：`GET /raw/<sha>`（图片输出，默认就是所有图片的
  统一对外地址；`/i/<sha>` 历史别名已移除）。油猴脚本在
  `/api/v2/userscript.user.js`。
- **成功**：

```json
{ "code": "OK", "message": "", "data": { } }
```

- **失败**：

```json
{ "code": "NOT_FOUND", "message": "image not found", "request_id": "9f2c..." }
```

`code` 取自 `sapic/basis/errors.py` 的 `ErrorCode`：
`BAD_REQUEST` / `PARAM_ERROR` / `UNAUTHORIZED` / `FORBIDDEN` / `NOT_FOUND` /
`METHOD_NOT_ALLOWED` / `CONFLICT` / `PAYLOAD_TOO_LARGE` / `RATE_LIMITED` /
`INTERNAL_ERROR` / `SERVICE_UNAVAILABLE`。

`message` 固定英文，由前端 `web/src/api/messages.js` 映射成中文展示；
排查问题时可把响应头 / 响应体里的 `request_id` 与服务端日志对上。

```{note}
这是**传输层**信封。钩子动作、数据集等内部返回值会原样放进 `data`，里面可能再有
`code` / `message` 字段——那是业务层结果，与这里的 `code` 不是一回事，
详见[钩子基础契约](extend/contract.md)。
```

## 限速

所有 `/api/` 请求按客户端计数：已登录用户按账号、匿名请求按 IP。默认每分钟 120 次，
可在后台「站点设置 → 系统」的「API 限速」调整，`0` 表示关闭。超限返回 `429`、
`code` 为 `RATE_LIMITED`，并带 `Retry-After`（秒）响应头；`GET /api/v2/health` 不计数。

`/raw/<sha>` 是另一档独立的预算（`raw_rate_limit`，默认 100 次 / 分钟，`0` 关闭），
同样按客户端计数、同样返回 `429` + `Retry-After`：图片量级远大于接口调用，混在一起
会让一次翻相册把 API 额度用光。计数器保存在进程内，多 worker 部署时每个 worker 各自计数。

## 鉴权

常规接口两种方式，任选其一；图片出口 `/raw/<sha>` 另支持 URL 令牌。全局 CSRF 中间件
没有任何端点例外。

1. **会话 Cookie**（浏览器）：先 `GET /api/v2/auth/csrf` 拿 CSRF 令牌，
   写操作（POST/PUT/PATCH/DELETE）带 `X-CSRF-Token` 请求头。登录成功后
   `POST /auth/login` 的响应里也会返回最新令牌；改密码会吊销其它会话并换发新令牌。
2. **个人访问令牌（PAT）**：`Authorization: Bearer sp_xxxxxxxx`。令牌有四档 scope：
   `read`（安全方法）、`upload`（上传）、`write`（其它改动）、`admin`（管理接口），
   缺省 `read` / `upload` / `write`；`admin` 只有管理员能申请。

客户端（PicGo / uPic / Typora 等）带不了 CSRF 头，一律用 PAT，配置方式见[快捷上传](usage.md)。

**图片出口的 URL 令牌**：`<img>`、Markdown 引用与下载器无法设置请求头，此时可在
`/raw/<sha>` 后附 `?token=sp_xxxxxxxx`（可与 `?thumb=1` 叠加）。它只接受 `read` scope，
`upload` / `write` / `admin` 一律不认；Bearer 访问 `/raw` 同样需要 `read`。
令牌解析出的用户与会话用户走同一套可见性判断，撤销或过期后立即失效。带 URL 令牌的响应
强制 `Cache-Control: no-store` 与 `Referrer-Policy: no-referrer`，避免令牌撤销后浏览器
仍从缓存取到图片。注意 URL 会进访问日志和浏览器历史，能用 `Authorization` 头就别用它。

**权限边界**：

- `status=1`（正常）与 `status=-1`（待审核）的账号能登录、持有会话或使用 PAT；待审核账号
  只是不能上传图片，已拒绝、禁用一律无效。
- PAT 创建时可选 `album_id`（上传默认相册）：上传不带 `album_id` 时落到它，相册被删或
  失去写权限后回落到用户默认相册；请求里显式传的 `album_id` 永远优先。
- 上传接口允许匿名（站点 `allow_anonymous_upload` 打开时），所以它不用登录装饰器，
  而是在视图内单独校验 `upload` scope。
- 站点在后台关闭 `upload_enabled` 后，`POST /upload` 对所有凭据返回 403——只冻结新增，
  已有图片的访问、编辑与删除不受影响。

在 Swagger UI 里点 **Authorize** 填 PAT 即可试请求；用浏览器会话试写接口时页面会自动补
`X-CSRF-Token`。

## 分页

列表接口默认为游标分页：

```text
GET /api/v2/images?limit=20&cursor=<next_cursor from the previous page>
```

```json
{ "items": [], "next_cursor": "…", "has_more": true, "limit": 20 }
```

`limit` 上限 100；翻页只用 `next_cursor`，不要自己算 offset。

图片列表（`GET /api/v2/images`）额外支持页码模式，给带页码器的界面用：传 `page` 即切换
（`page_size` 默认 15、上限 100），响应多一个 `total`：

```text
GET /api/v2/images?page=2&page_size=15
```

```json
{ "items": [], "total": 57, "page": 2, "page_size": 15, "has_more": true }
```

两种模式排序一致（`created_at` 倒序、`id` 兜底），不带 `page` 时行为保持不变。
后台接口（如 `GET /users`）只提供页码模式，默认每页 15，前端用页码器直接跳页。

## 上传

`POST /api/v2/upload`，请求体是 `multipart/form-data`，成功返回 **201**：

| 字段 | 说明 |
| --- | --- |
| `file` | 文件域，与 `url` 二选一 |
| `url` | 图片地址，由服务端抓取后入库：**必须是域名**（不接受 `http://1.2.3.4/…` 这类 IP 字面量），**不跟随重定向**（源站返回 3xx 即报错）。站点若配了 `upload_fetch_proxy`，管理员与 `upload_fetch_proxy_labels` 授权的标签用户才会在直连失败后走代理；匿名上传始终直连 |
| `album_id` | 可选，相册 ID（需登录且对该相册有写权限）；不带时用 PAT 的默认相册，再兜底到用户默认相册 |
| `title` | 可选，标题 |
| `expire` | 可选，有效期（秒）；留空用站点默认值，`0` 表示永久 |

```bash
curl -X POST "https://your.site/api/v2/upload" \
  -H "Authorization: Bearer sp_xxxxxxxx" \
  -F "file=@/path/to/image.png" \
  -F "title=Seaside"
```

图片对象在 `data.image` 里，地址取 `data.image.src`：

```json
{
  "code": "OK",
  "message": "",
  "data": {
    "image": {
      "sha": "....",
      "filename": "image.png",
      "src": "https://your.site/raw/...."
    }
  }
}
```

上传的常见失败（判定逻辑在 `libs/images.py` 的 `check_upload_limits`）：

| 状态码 | `code` | 原因 |
| --- | --- | --- |
| 400 | `PARAM_ERROR` | 既没有 `file` 也没有 `url`、`album_id` 不是数字、后缀不在白名单、URL 抓取被拒 |
| 401 | `UNAUTHORIZED` | 令牌无效、被撤销或已过期 |
| 403 | `FORBIDDEN` | 令牌缺 `upload` 权限、站点关闭匿名上传、站点冻结上传、账号未通过审核 |
| 404 | `NOT_FOUND` | `album_id` 不存在或不属于你 |
| 413 | `PARAM_ERROR` | 超过单文件上限。注意这里用的是 `PARAM_ERROR`，头像等其它接口才用 `PAYLOAD_TOO_LARGE` |

各客户端的逐项配置见[快捷上传](usage.md)。

## 资源概览

只说明「有哪些资源、归谁所有」，字段与参数看在线文档。下表的 API 端点省略了 `/api/v2`
前缀（例如 `/site` 即 `GET /api/v2/site`），只有「直链」一行是根路径：

| 资源 | 端点 | 语义 |
| --- | --- | --- |
| 站点 | `/site`、`/health` | 匿名：前台展示配置、存活探针 |
| 认证 | `/auth/*` | 会话、注册登录、邮箱验证、OIDC 绑定、个人偏好、PAT |
| 上传 | `/upload` | `file` 或 `url` 二选一，成功 201 返回 `{image}` |
| 图片 | `/images*`、`/plaza` | 个人图库的查询与维护；广场是匿名曝光渠道 |
| 相册 | `/albums*` | 相册与共享授权（成员、权限、有效期） |
| 存储 | `/backends`（admin） | 系统存储后端；上传目标由 `upload_backend_id` 单选。`visibility` 省略时按驱动支持的方式取默认值，驱动不支持的那种直接 400 |
| 运维 | `/settings*`、`/users`、`/review*`、`/scheduler*`（后三个 admin） | 站点设置、版本检测、用户与注册审核、内容审核队列、定时任务状态与手动执行 |
| 图片 | `/raw/<sha>` | 唯一图片输出端点（根路径，不在 `/api/v2` 下） |
| 文档 | `/docs`（Swagger 页面）、`/openapi.json`（OpenAPI 源） | 即 `GET /api/v2/docs` 与 `GET /api/v2/openapi.json`，见文首「在线文档」 |

钩子相关接口见[钩子基础契约](extend/contract.md)的「相关接口」一节。

## 可见性与地址

可见性的维度是**相册**，单张图片可以覆盖：

- 每张图片都必须属于一个相册；`images.visibility` 为 `null` 表示跟随相册，为
  `public` / `private` 时覆盖相册。图片不能被摘出相册（`PATCH` 传空 `album_id` 直接 400），
  否则「无相册 + 无覆盖」会被当成公开而泄漏。
- 登录用户上传落到**默认相册**（可见性取站点设置 `default_album_visibility`），匿名上传落到
  **系统相册**（管理员能在相册列表里看到 `role=system` 那条，用于筛选匿名图片）。
- 图库列表只含自己的图片 + 共享给自己的相册。**管理员也是个人图库**，要看全站必须显式传
  `scope=all`；该视图只放大到公开图片，别人的私有相册不会出现。非管理员传该参数 403。
- `src` 由站点设置 `link_mode` 决定，共三态（后台标签：直链 / RAW跳转 / RAW代理）：
  - `direct`（默认，直链）：公开图直接给存储直链（后端没配 `domain` 或只有本地对象时仍回落
    `/raw/<sha>`），私有图仍走 `/raw`。地址脱离本站后，防盗链 / IP 访问控制 / 限速要在
    CDN/nginx 上另配。
  - `raw-jump`：对外仍是 `/raw/<sha>`，但公开图 302 到存储直链（`Cache-Control: no-store`），
    私有图由 `/raw` 鉴权后转发。
  - `raw-proxy`（完全代理）：**所有**图片（含公开图）都是 `/raw/<sha>`，字节全部由 sapic
    转发，不向浏览器下发存储地址。只有这个形态能让防盗链、IP 访问控制与限速覆盖每次读取。
  存储后端 `visibility=private`（私有读桶）时直链永不对外，所有访问都经 `/raw/<sha>` 由驱动
  签发临时读地址后转发。驱动声明了 `__visibility__ = "private"`（如 WebDAV，只有协议端点、
  没有直链）时后端只能是 `private`，`direct` 模式下也一律回落 `/raw/<sha>`。
- 列表页的 `thumb` 在 `raw-proxy` / `raw-jump` 模式下是 `/raw/<sha>?thumb=1`，由 `/raw` 在源地址上
  追加后端的图片处理后缀再代理或 302；`direct` 模式则直接是「直链 + 后缀」。
- `thumb` 同时支持视频：视频使用后端配置的 `video_thumb_suffix`（首帧截帧参数），未配置、
  私有后端或非公开直链时为 `null`，前端回退原视频并用首帧展示。上传响应、详情页与分享
  模板始终给原始地址。
- `/raw/<sha>` 支持 `?download=1`：强制由 sapic 转发并返回 `Content-Disposition: attachment;
  filename*=UTF-8''<原始文件名>`，用于详情页的「下载原图」按钮；下载始终取原图（忽略
  `?thumb=1`），鉴权/防盗链与普通 `/raw` 一致。
- `/raw` 响应缓存：本地对象公开图 `public, max-age=604800, immutable`、私有图 `private`
  同值；远端 relay（含私有桶）`private, max-age=3600`，防盗链放行时加 `Vary: Referer`；
  带 `?token=` 或 403 一律 `no-store`。私有/私有桶图片的转发字节会落到本机磁盘缓存
  （`libs/rawcache.py`，默认 `data/cache/raw/sha/<sha>/`，总容量 1 GiB、单对象 30 MiB、
  TTL 7 天；视频、Range 未命中与外链不写入；删图/存储迁移同步清理；配置见 `RAW_CACHE_*`）。
- 三种模式都先做用户鉴权：`/raw` 用 `can_view` 判定，私有图只认所有者/管理员（或被共享者），
  其他人一律 403；`raw-jump` 的 302 与 `direct` 的直链**只对公开图**生效，私有图始终由
  `/raw` 代理。私有图如需在无会话环境引用，用上面的 `?token=` 附加 PAT。
- 被内容审核拦截的图（`review_state=block`）收口的是**本站入口**：`/raw/<sha>` 对匿名与其他
  用户返回 403，公开列表与广场也不再列出；本人与管理员仍可访问。如果 `src` 是公有桶直链，
  那条 URL 已经脱离本站控制，彻底撤回需要管理员删除图片（`purge`）或调整桶权限。
- 广场（`/plaza`）默认关闭，`plaza_enabled` 关掉时直接 404。只有可见性为 `public` 且经
  相册开关 + 单图三态显式发布的图片才进列表。
- 图片有效期用 `expire`（秒）在**上传时**确定，省略取站点默认、0 表示永久，上限由站点设置
  控制；之后通过 `PATCH` 的 `expire_at`（绝对时间戳）调整。
