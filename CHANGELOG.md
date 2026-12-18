# 变更记录

## 2.0.0 — 2026-12-18

v2 首个正式版本，相对 v1 是一次重写：后端改为 API-only 的 Flask 应用（`server/`，Peewee + 关系库），
前端独立为 Vue 3 SPA（`web/`），存储后端与登录方式全部插件化。

- 安装与部署：`docs/install.md`、`docs/deploy.md`
- 从 v1 升级：`docs/migrate-v1.md`（要点见文末「升级注意」）
- 在线接口文档：`GET /api/v2/docs` 是 Swagger UI（可填 PAT 直接试请求），文档源
  `GET /api/v2/openapi.json`（可导入 Apifox / Postman / Insomnia）；跨接口约定与鉴权流程见 `docs/api.md`

### 新增

**图片**

- 图片有效期：上传传 `expire`，之后可用 `expire_at` 调整；到期后立即按不存在处理，并在后台
  硬删除文件与记录（请求期节流兜底 + `flask sa purge-expired`）。
- 批量操作：批量删除、移动相册、改可见性、发布到广场（单次 ≤100 张）。
- 关键词与标签筛选；图片导入外链默认只登记 `source_url`，`store=true` 时把字节下载到本站存盘
  （占用配额并受站点上传限制）。
- 视频上传与播放：列表/广场按首帧做封面，详情页原生播放器；存储后端可配置视频封面参数
  `video_thumb_suffix`（未配置时列表回退原视频首帧）。
- 支持 HEIC / HEIF / AVIF 上传：默认上传白名单新增 `heic,heif,avif`（已保存旧默认值的站点自动迁移），
  文件头解析可读出尺寸。
- 详情页新增「下载原图」：`/raw/<sha>?download=1` 强制由 sapic 转发并返回带原始文件名的
  `Content-Disposition: attachment`。
- 上传时剥离 EXIF/XMP（拍摄时间、相机、GPS 不落存储），只从文件头读宽高。
- 外链模式三态（`link_mode`）：`direct`（默认，公开图直接给存储直链，私有图仍走 `/raw/<sha>`）、
  `raw-jump`（对外保持 `/raw/<sha>`，公开图 302 到直链）、`raw-proxy`（所有图片由 sapic 转发字节）。
  `raw-jump` / `raw-proxy` 下列表缩略图走 `/raw/<sha>?thumb=1`，由 `/raw` 追加存储后端的处理后缀。
- 图片列表支持「网格 / 瀑布流」两种视图切换，偏好记在本地：网格五列分页，瀑布流按原始比例铺开、
  触底自动加载。

**相册与可见性**

- 相册成为实体：公开 / 私有 / 共享三档，单图可覆盖相册可见性。
- 共享成员按用户名授权 `read` / `write`，可设有效期；过期即失效。
- 默认相册（新用户注册时创建）与系统相册（匿名上传归入，仅管理员可见于全站视图）。

**账号**

- 访问令牌（PAT）分 `read` / `upload` / `write` / `admin` 四档 scope，逐请求生效。
- 邮箱验证、注册审核（通过 / 拒绝 + 拒绝理由 + 通知邮件）、自助注销（需密码 + 名下无图）。
- 头像上传与服务端裁剪；OIDC 统一登录（`oidc` 钩子），支持绑定 / 解绑，
  已绑定账号每次登录同步上游资料，解绑要求名下没有未删除的图片。
- Cookie 会话的写操作强制 `X-CSRF-Token`。
- 个人设置新增会话管理（列出登录设备、退出其他设备或指定设备，原始 User-Agent 解析为可读的
  设备类型、系统与浏览器版本，`GET /api/v2/auth/sessions` 每项新增 `device` 字段）、
  账号默认上传相册与默认界面语言。

**内容审核**

- `moderator` 钩子对已入库的图片给出「通过 / 拦截」结论（先发后审，上传接口不受影响）；
  命中只**隐藏**（`review_state=block`），记录与文件都保留，管理员在
  `GET /api/v2/review?state=block` 复核，用 `approve` 恢复或 `purge` 物理删除。
- 审核扫描由后台任务驱动（默认每 300s 一轮），无需自建 cron；没有启用审核钩子时这趟直接跳过。
- 审核队列优先扫描从未判定过的图片，按旧到新覆盖全部图片后才回头重试失败项；失败行按
  1 小时退避，不会反复占用批次名额。
- 审核入参在旧 `url` 之外新增 `direct_url`、`raw_url`、`thumb_url`：`url` 保持旧钩子语义，
  新钩子可优先用公开对象直链；超过 4999px 的图片可改用 `thumb_url` 送审。
- 官方 `imgscan` 钩子 0.1.2 起发送明确的 `sapic-imgscan/0.1.2` User-Agent；0.1.3 起对七牛
  尺寸超限图片自动改用缩略图。

**安全与访问控制**

- 全站 IP 访问控制（`ip_access_mode` / `ip_access_list`）覆盖所有页面、API 与 `/raw`，
  支持 IPv4、IPv6 与 CIDR；环回地址 `127.0.0.0/8` 与 `::1` 始终放行，避免误配把自己锁在外面。
- User-Agent 过滤默认开启，拦截常见爬虫、蜘蛛与扫描器；`ua_allow_empty` 默认放行空 UA，
  `ua_block_keywords` 默认包含 `bot`、`spider`、`crawler`、`scanner`、`semrush`、`ahrefs`、
  `bytespider`、`petalbot`、`dotbot`、`blexbot`、`mj12bot`。
- `/raw` 增加独立的每分钟限速（默认 100，`0` 关闭），与 API 限速分开计数、互不占用额度。
- `/raw` 的解析结果支持 Redis 共享缓存（`sapic_redis_url`；未配置或连不上时自动使用进程内缓存）。
- `/raw` 对私有图 / 私有桶图片的转发字节增加本机磁盘缓存（`libs/rawcache.py`，默认
  `data/cache/raw/sha/<sha>/`，总容量 1 GiB、单对象 30 MiB、TTL 7 天，`RAW_CACHE_*` 可调）；
  视频、Range 未命中与外链不写入，删图与存储迁移同步失效，缓存失败只降级为转发。

**界面与文档**

- 界面中英双语切换（顶栏常驻，选择记在本地；账号设置留空时跟随浏览器语言），第三方钩子声明的
  字段文案随界面语言切换；后端 `message` 固定英文原文，由前端词典映射。
- 在线文档支持 `?lang=zh|en`，Swagger 页面右上角可切换，两种语言各自缓存。
- 后台站点设置标签页支持 URL 锚点（`#site`、`#upload`、`#security`、`#system`、`#mail`），
  刷新或直接分享链接都会停在对应标签。
- `make web-dev` 支持 `WEB_HOST=0.0.0.0` 对外监听，并用 `WEB_ALLOWED_HOSTS` 放行外部域名，默认仍为 127.0.0.1。
- 后台系统概览的请求来源 IP 放在「系统信息」区域，排在调度器之后。

**扩展与运维**

- 钩子用声明式 JSON 描述后台界面（manifest / 插槽 / action / dataset），前端按词表渲染；
  插槽新增 `file` 节点（动作走 multipart）、`dock` 贴边区块与 `link` 的 `preview_src`。
- `imgproc` 钩子支持文字 / 图片水印（位置、透明度、字号、字体与 logo）。
- 后台可安装、启停、重载第三方钩子包，并提供官方市场（列表显示模块版本）；
  存储后端支持多实例与优先级，每张图片只写单个后端。
- 存储驱动可声明 `__visibility__` 限制后端可选的「访问方式」：取 `"private"`、`"public,private"`
  或序列；不声明等于两种都允许。声明里没有 `public` 时，后台「访问方式」的公开项置灰，
  `POST/PATCH /api/v2/backends` 传 `public` 直接 400；省略 `visibility` 建行时按声明的第一种起步。
  只有协议端点、拿不到直链的存储（如 WebDAV）应声明 `"private"`，声明了却没实现 `upimg_url`
  时按不可用处理，写错的值会进钩子清单的 `warnings`。见 `docs/extend/storage.md`。
- `flask sa migrate-storage --from <后端> --to <后端>`：把已有图片整批搬到另一个存储后端，
  支持 `--dry-run`、`--copy-only`、`--keep-source`、`--switch-upload`、`-n/--limit`、`-b/--batch`；
  图片 `sha` 不变，`/raw/<sha>` 与已发布直链全程有效，中断后重跑会接着处理剩余的图。
- 邮件通道可由 `mail` 类钩子（如 `sendcloud`）接管，内置 SMTP 只作兜底。
- 内置缤纷云 S4 存储驱动（S3 协议 / boto3），支持私有桶预签名读取。
- 站点级 API 限速：后台「站点设置 → 系统」可调每分钟请求数（默认 120，`0` 关闭），
  超限返回 `429` 与 `Retry-After`。
- 后台任务（到期清理 / 审核扫描 / 演示账号改密）由 APScheduler 驱动：默认随服务启动并用文件锁选主，
  也可用 `flask sa scheduler` 独立进程运行；「后台管理 → 定时任务」可看状态与手动执行。
  演示账号改密的开关、账号、密码与间隔都在站点设置里。
- 容器：多阶段 Dockerfile 内置前端与 nginx，另有 `docker-compose.yml`（单容器 + SQLite）与
  `kube-sapic.yaml`（单副本 Deployment + Service）；镜像内由 supervisor 统管 gunicorn、
  独立调度进程与 nginx，worker 重启不影响定时任务，`supervisorctl status` 可查三个进程。
- 日志：应用日志写 `sys.log`（按天轮转、保留 10 天）并同时输出 stdout；nginx 的访问与错误日志均关闭。
- `GET /api/v2/health` 健康检查（数据库不通返回 503）；后台可检测新版本。
- 个人设置（油猴开关、背景图与透明度）、按用户配置的防盗链。
- 后台可设置上传文件名模式：原始文件名、内容 hash、时间戳随机串，只对之后的上传生效。
- 后台可按用户标签为新上传指定存储后端；命中多个后端或目标不可用时拒绝上传，已有图片不受影响。
- 支持按用户与按用户标签设置上传封顶：字节与张数两套独立上限，任一达到即拒绝新上传；单用户在
  用户管理页设置，按标签在站点设置配置，均按账号现有图片起算的累计总量统计。
- 后台概览新增「上传趋势」与「转发流量」：上传趋势按当前在库图片的创建日期聚合，转发流量为
  `/raw` 实际转发给客户端的字节（内存缓冲、查看时落库），页面标注口径，不含直连存储/CDN 的流量。

### 优化与修复

- 优化后台用户管理列表的列宽：标签、状态、角色靠得更近，上传封顶列留足宽度；默认 default 或空标签显示为 `-`。
- 后台用户管理支持多标签：可为单个或批量用户添加、移除、覆盖标签，并按标签筛选用户。
- imgproc 钩子的数字输入框收窄到 140px。
- 修复存储对象写入失败后，对应后端无法禁用或删除的问题。
- 修复瀑布流视图图片模糊：瀑布流改用原图，列表网格仍加载缩略图。
- imgproc 钩子不再处理 GIF：转 WebP、压缩、缩放与水印对动图一律跳过，原图直通。
- `imgproc` 支持解码 HEIC/HEIF/AVIF（`pillow-heif` 依赖）：被改名成 `.png`/`.jpg` 上传的手机相册
  图片不再因 Pillow 无法识别而跳过转换，转换失败时也会记录警告日志。
- 后台关闭注册后真正生效：直接访问 `/register` 会退回登录页，OIDC 首次登录也不再自动建号
  （已绑定的账号照常登录）。
- 去掉内置默认背景图，未配置背景时直接露出页面底色；访问拒绝日志改用统一的客户端 IP。
- 若干界面细节修复：后台设置表单占位符与下拉宽度、钩子链接水平间距与文案预览图尺寸、
  移动端详情页标题换行、上传 `accept` 改按 MIME 类型、首页上传钩子无节点时残留的白底空条。

### 升级注意

- v1 → v2 数据迁移：`tools/migrate_v1_to_v2.py`（幂等、支持 `--dry-run`，保留原 `sha`，
  已发布的 `/raw/<sha>` 与直链继续有效），用法见 `docs/migrate-v1.md`。
- 客户端（PicGo / uPic / ShareX / uTools / Typora / 右键菜单 / 油猴）需改一次配置，逐项见
  [`docs/usage.md`](./docs/usage.md)。
- 默认上传白名单新增 `heic,heif,avif`（站点里存的是旧默认值时会自动迁移；自己改过
  `upload_allowed_ext` 的需手动加上）。`pillow` / `pillow-heif` 按 Python 版本自动选择：
  3.11+ 用 13.0.0 / 1.9.0，3.10 用 12.3.0 / 1.8.1。
- `sapic_secretkey` 可选：内置默认值足够长，开箱即用；公网多用户建议换成自己的随机串。
  多进程 / 多实例请用 PostgreSQL 或 MySQL。
- 旧 `hooks_state.passport` / `hooks_config.passport` 由 v019 迁移自动转到 `oidc`，无需手动改库；
  OIDC 服务端登记的外部回调地址需从 `.../auth/oidc/passport/callback` 改为 `.../auth/oidc/callback`。
- 默认外链模式是 `direct`：公开图对外给存储直链，私有图仍走 `/raw/<sha>`，已发布的 `/raw/<sha>`
  地址不变。要让防盗链、IP 访问控制与限速覆盖所有图片，可在后台切到 `raw-proxy`；
  `raw-jump` 则保留 `/raw` 出口并把公开图 302 到直链。
- 之前某个用户把「允许空 Referer」关掉的话，该偏好不再生效：需要时在后台站点设置里调整
  「Referer 允许空来源」。
- 旧 `raw_ip_mode` / `raw_ip_list` 不再生效；请在后台「站点设置 → 安全」重新配置全站
  `ip_access_mode` / `ip_access_list`。环回地址始终放行。
- 新默认值只在数据库中没有对应设置时生效。已有站点如果存过旧值，需在后台确认
  `/raw` 限速为 100（或按需要调整）、User-Agent 过滤已开启且屏蔽词符合预期。
