# 视频帧提取器：用户隔离、批量压缩与阿里云部署设计

- 日期：2026-10-21
- 状态：已确认（用户批准总体设计）
- 范围：现有 `video-frame-extractor` Flask 应用的增量改造

## 1. 背景与目标

当前应用是单用户桌面/内网工具：任务、在线识别、模型库、备份全部共享，
没有用户概念；上传上限固定 500MB；依赖 Windows DirectML 与 torch，
无法直接部署到 2 核 2G 的 Linux 小服务器。

本次目标：

1. 简单用户模块：邀请码注册、登录、改密、管理员管理；每个用户只能看到
   自己的任务、在线识别、压缩记录与文件。
2. 上传体积限制与每用户存储配额；服务器磁盘保护。
3. 新增独立的批量视频压缩页，服务端 ffmpeg 压缩，可下载/打包。
4. 让应用可在阿里云 99 元档（2 核 2G / 40G / 3Mbps，Ubuntu）稳定运行，
   提供一键安装脚本、systemd、Nginx、环境变量说明。
5. 不破坏桌面版与嵌入式用法。

## 2. 非目标

- 不把任务/识别记录迁移到数据库；只新增 SQLite 用户库。
- 不做公开注册、邮箱找回、OAuth、多租户计费。
- 不做浏览器端 WebCodecs 压缩。
- 不做 Docker 部署。
- 不做按用户物理隔离目录（仍共享 `data/` 下的 UUID 子目录，
  通过记录归属与统一校验实现逻辑隔离）。

## 3. 总体架构

```
Flask app (1 gunicorn worker, 4 threads)
├─ frame_extractor_bp
│  ├─ auth routes        /login /register /logout /account /admin/users
│  ├─ existing routes    / /detect /history /models /help /api/*
│  └─ compress routes    /compress /api/compress/*
├─ UserStore             data/app.db (SQLite, stdlib sqlite3)
├─ TaskManager           data/tasks/<task>.json        + user_id
├─ DetectJobStore        data/detect_jobs/<job>/job.json + user_id
├─ VideoCompressor       data/compress/<job>/...       + user_id
├─ BatchPackager         in-memory jobs                + user_id
├─ ModelRegistry         data/models (shared, admin-managed)
└─ StorageService        usage aggregation + quota/disk checks
```

保留现有 JSON 存储与文件布局，避免重写已验证的视频处理链路。

## 4. 配置（Settings 增量）

所有配置可通过环境变量覆盖；`create_app()` 独立运行时默认开启认证，
`init_app()`（嵌入式/测试）默认关闭，保持原行为。

| 字段 | 环境变量 | 默认 | 说明 |
|---|---|---|---|
| auth_enabled | AUTH_ENABLED | False（init_app）/ True（create_app） | 关闭时使用虚拟用户 `local` |
| secret_key | SECRET_KEY | dev 值 | 生产必须随机；安装脚本生成 |
| registration_code | REGISTRATION_CODE | 空 | 空且已有用户时关闭注册 |
| admin_username / admin_password | ADMIN_USERNAME / ADMIN_PASSWORD | 空 | 启动时若无用户则创建管理员 |
| session_days | SESSION_DAYS | 14 | 登录有效期 |
| session_cookie_secure | SESSION_COOKIE_SECURE | False | HTTPS 时设 1 |
| max_content_length | MAX_VIDEO_MB | 500MB | 单文件上限（模型也受此限制） |
| user_quota_mb | USER_QUOTA_MB | 5120 | 每用户默认配额，管理员可单独调整 |
| disk_reserve_mb | DISK_RESERVE_MB | 5120 | 剩余磁盘低于此值拒绝上传 |
| keep_source_video | KEEP_SOURCE_VIDEO | True（桌面）/ 0（服务器示例） | 提取成功后是否保留源视频 |
| compress_retention_days | COMPRESS_RETENTION_DAYS | 7 | 压缩输出保留天数，0=永久 |
| compress_threads | COMPRESS_THREADS | 2 | ffmpeg 线程数 |
| compress_max_items | COMPRESS_MAX_ITEMS | 20 | 单个压缩任务最多视频数 |
| ffmpeg_bin / ffprobe_bin | FFMPEG_BIN / FFPROBE_BIN | ffmpeg / ffprobe | 可执行文件路径 |
| max_concurrent_tasks | MAX_CONCURRENT_TASKS | 3（桌面）/ 1（服务器示例） | 提取并发 |

## 5. 用户与认证

### 5.1 数据表

`data/app.db`，WAL 模式：

```sql
CREATE TABLE IF NOT EXISTS users (
  id            TEXT PRIMARY KEY,          -- uuid4 hex
  username      TEXT NOT NULL UNIQUE COLLATE NOCASE,
  password_hash TEXT NOT NULL,             -- werkzeug scrypt
  is_admin      INTEGER NOT NULL DEFAULT 0,
  is_active     INTEGER NOT NULL DEFAULT 1,
  quota_mb      INTEGER NOT NULL,          -- 实际配额（MB）
  created_at    TEXT NOT NULL,
  last_login_at TEXT
);
```

### 5.2 注册与登录

- `GET/POST /register`：用户名 3-32 位（字母/数字/`_ . -`），密码 ≥8 位；
  首个账号自动成为管理员，不需要邀请码；其余账号必须匹配
  `REGISTRATION_CODE`，未配置邀请码且已有用户时返回“注册已关闭”。
- `GET/POST /login`：成功写 `session['uid']`，`session.permanent=True`；
  `next` 仅允许以单个 `/` 开头的站内相对地址。
- `POST /logout`：清空 session。
- 登录失败限速：内存字典按 `IP|username` 计数，5 次失败锁 10 分钟；
  成功登录清零。单 worker 部署下有效。
- 管理员创建账号时可直接设初始密码，不受邀请码限制。

### 5.3 权限

- `require_login` 作为 Blueprint `before_request`：放行
  `login_page`、`register_page`、`healthz`、`favicon`。
- 页面未登录 → 302 到 `/login?next=...`；API 未登录 → 401 JSON。
- 管理员装饰器 `require_admin` 用于：
  - 模型上传/删除/设默认
  - 备份创建/列表/下载/删除/恢复
  - 用户管理页与接口
- 管理员不能浏览其他用户的媒体与历史；仅能管理账号、查看用量。
- 会话用户被停用/删除时，下一次请求即失效。

### 5.4 旧数据迁移

- 启动时（或首个管理员创建后）：
  - auth 关闭 → 所有无 `user_id` 的任务/识别记录归 `local`
  - auth 开启 → 归首个管理员
- 迁移只补字段，不移动文件；已带 `user_id` 的记录不覆盖。
- 旧的一次性 `/api/detect` 临时媒体新增 `meta.json` 记录归属；
  无 meta 的历史临时文件不再对外提供（TTL 4 小时，影响可忽略）。

## 6. 数据归属与接口校验

记录新增字段：

- task JSON：`user_id`、`source_bytes`
- detect job JSON：`user_id`、`storage_bytes`（完成时计算）、
  每张图片记录新增 `size`
- compress job JSON：`user_id`、每项 `input_bytes` / `output_bytes`
- batch pack job（内存）：`user_id`，去重 key 包含 `user_id`

统一规则：

- 所有含 `task_id` / `job_id` / `run_id` 的接口先校验格式，再取记录，
  再校验 `record['user_id'] == current_user_id()`；不匹配一律 404。
- 列表/统计/CSV/批量删除/批量打包全部带当前用户过滤。
- `_get_task_or_404` 改为归属感知；detect/compress 各自新增
  `get_owned_or_404`。
- 后台线程（视频处理、打包、压缩）不依赖请求上下文，`user_id` 在
  创建记录时写入。

需要覆盖的路由：

| 模块 | 路由 |
|---|---|
| main | `/api/upload`（写 owner） |
| tasks | 状态、取消、下载、帧、裁剪文件、缩略图、帧列表、批量打包（3 条） |
| history | 列表、统计、详情、备注、裁剪列表、删除、批量删除、2 个 CSV |
| detect | options、创建 job、上传图片、finalize、列表、CSV、详情、备注、删除、批量删除、下载（3 条）、媒体、reprocess（2 条） |
| models | 列表（登录可见）、上传/默认/删除（管理员） |
| backup | 全部（管理员） |
| compress | 全部（登录 + owner） |

## 7. 上传限制、配额与磁盘

- 单文件：`MAX_CONTENT_LENGTH` 继续作为 Flask 硬限制；上传前用
  `request.content_length` 预检，保存后用实际大小复核；超限 413，
  消息包含真实 MB 上限。分片上传不存在，浏览器一次 POST。
- 每用户配额：默认 5120MB，管理员可改。上传前
  `used_bytes + incoming_bytes > quota` → 413，提示当前用量与配额。
- 用量聚合 `StorageService.usage(user_id)`：
  - 任务：`source_bytes`（若保留源视频）+ 完成结果中的实际
    `storage_bytes`（帧目录 + 裁剪 + 标注 + ZIP）
  - 识别：`storage_bytes`，运行中任务按已上传图片 `size` 估算
  - 压缩：每项输入（完成后删除，不计）+ 输出实际大小
  - 旧记录缺字段时按目录实际大小计算一次并回写记录
- 全局磁盘：`shutil.disk_usage(data_folder).free < disk_reserve_mb` →
  507，提示清理历史/压缩输出。
- 服务器示例配置：`MAX_VIDEO_MB=300`、`USER_QUOTA_MB=5120`、
  `DISK_RESERVE_MB=5120`、`KEEP_SOURCE_VIDEO=0`。
- 源视频删除：`video_processor` 在任务成功后计算存储大小；
  `keep_source_video=False` 时删除 `data/videos/<task_id>/`。
- 压缩输入：单项完成后立即删除；输出按 `compress_retention_days`
  在启动时与每日后台线程清理。
- 不做历史自动删除；配额与账号页用量提示促使用户手动清理。

## 8. 批量视频压缩

### 8.1 页面

`GET /compress`：批量选择视频 → 逐个上传 → 每个视频一个压缩项 →
实时进度/ETA → 结果列表（原大小、压缩后大小、节省比例、时长）→
单下 / 全部 ZIP / 删除。压缩档位：

| 档位 | 分辨率 | CRF | 帧率 | 适用 |
|---|---|---|---|---|
| tiny 极限 | 长边 ≤640 | 30 | ≤24 | 存档、预览 |
| balanced 均衡 | 长边 ≤720 | 26 | 原帧率 | 默认 |
| quality 高质量 | 长边 ≤1080 | 22 | 原帧率 | 保留细节 |
| shrink 仅减小 | 原分辨率 | 28 | 原帧率 | 不想改尺寸 |

命令模板：

```
ffmpeg -y -i INPUT -c:v libx264 -preset veryfast -crf N
  -vf "scale='min(W,iw)':-2" -c:a aac -b:a 96k
  -movflags +faststart -threads N -progress pipe:1 -nostats OUTPUT.mp4
```

仅当目标分辨率小于源分辨率时添加 `scale`；音频统一 AAC 96k 保证兼容。

### 8.2 后端

- `VideoCompressor`：线程队列，全局同时 1 个 ffmpeg 进程；
  持久化 `data/compress/<job_id>/job.json`、`items/<n>/input.mp4`、
  `items/<n>/output.mp4`；每个 job 支持多个视频（单次最多 20 个）。
- 上传接口逐个接收，保存后探测时长/分辨率（ffprobe），入队。
- 进度从 `-progress pipe:1` 的 `out_time_ms` 与总时长计算；
  失败保留 stderr 末 20 行用于诊断。
- ffmpeg/ffprobe 不可用：页面顶部提示安装命令，API 返回 503。
- 下载：单个输出、全部输出 ZIP；ZIP 即生成即下载（临时文件用后删除）。
- 取消：终止当前 ffmpeg 进程，标记 canceled。
- 归属：job 记录 `user_id`，所有接口校验。
- 压缩结果“去提取帧”：`POST /api/compress/<job_id>/items/<n>/extract`
  将输出复制到 `uploads/<new_task_id>/`，创建任务并按默认参数
  （20 帧、智能选择、不裁剪）启动；避免 3Mbps 下重复上传。
- 输出保留：默认 7 天；账号页与压缩页显示到期时间。

## 9. 部署（阿里云 99 元档）

目标系统：Ubuntu 22.04/24.04，2 vCPU，2GB RAM，40GB 磁盘，3Mbps。

- `requirements-server.txt`：Flask 栈 + numpy/opencv-headless/scipy/
  pandas/matplotlib/seaborn/pillow/PyYAML + onnxruntime CPU + onnx +
  requests/psutil + gunicorn。**不含** torch、ultralytics、DirectML。
- 服务器上模型库只接受 `.onnx`；`.pt` 转换在本地完成。
- Gunicorn：1 worker、4 threads、timeout 600、bind 127.0.0.1:8000。
  必须单 worker：任务状态、后台线程、登录限速都在进程内。
- systemd 服务 `video-frame-extractor.service`，工作目录
  `/opt/video-frame-extractor`，读取 `.env`。
- Nginx：`client_max_body_size` 与上限一致；上传/下载超时 600s；
  其余静态资源交给 Flask（本地 vendor 已内置）。
- 安装脚本 `deploy/install_ubuntu.sh`：安装 python3-venv、ffmpeg、
  nginx；创建系统用户；复制代码；建 venv；装依赖；生成 `.env`
  （随机 SECRET_KEY、邀请码）；安装并启动 systemd + Nginx。
- 文档：`deploy/README.md`，覆盖
  1) 控制台放行 22/80/443；
  2) 上传代码并执行脚本；
  3) IP 直连（无需备案）；
  4) 域名 + ICP 备案 + certbot HTTPS（大陆服务器必须备案）。
- `/healthz`：返回版本、认证开关、ffmpeg 可用、磁盘剩余、用户数。
- 备份：仅管理员，仍是整个 `data/`（含 `app.db`）。
- 日志：journalctl；应用日志 stdout。
- 性能：`MAX_CONCURRENT_TASKS=1`、`COMPRESS_THREADS=2`、
  服务端 ONNX CPU（优先 INT8 模型）。

## 10. 前端改动

- `base.html`：导航新增“压缩”；右侧用户菜单（用户名、账户、管理、
  退出）。登录/注册页使用独立简洁布局，不显示主导航。
- `common.js`：统一处理 401 → 跳转登录；`apiFetch` 保留现有 toast。
- 新增 `compress.js`、`account.js`（如需）、`admin.js`（如需）。
- 现有上传/轮询的错误处理展示后端消息（413/配额/磁盘）。
- 帮助页与 README 更新：账号、配额、压缩、部署、服务器限制。

## 11. 安全

- 密码哈希 Werkzeug scrypt；不记录明文。
- Cookie：HttpOnly、SameSite=Lax、HTTPS 时 Secure。
- 非 GET 请求若带 `Origin`/`Referer`，必须同源；测试/命令行客户端
  无该头时放行（仍依赖 SameSite）。
- 响应头：`X-Content-Type-Options: nosniff`、
  `X-Frame-Options: SAMEORIGIN`、`Referrer-Policy: same-origin`。
- 登录限速；管理员操作二次确认（前端）。
- 生产环境若 `SECRET_KEY` 仍为默认值，`/healthz` 标记 warning，
  安装脚本强制生成随机值。
- 所有文件路径继续经过现有 `validate_task_id` / 安全文件名校验；
  压缩输出文件名由服务端生成，不信任用户输入。

## 12. 错误处理

| 场景 | HTTP | 行为 |
|---|---|---|
| 未登录页面 | 302 | 跳登录 |
| 未登录 API | 401 | JSON，前端跳登录 |
| 无权限资源 | 404 | 不暴露存在性 |
| 单文件超限 | 413 | 显示真实上限 |
| 用户配额不足 | 413 | 显示已用/配额/本次大小 |
| 磁盘不足 | 507 | 提示清理 |
| ffmpeg 缺失 | 503 | 页面提示安装命令 |
| 压缩失败 | 记录 failed | 显示 stderr 摘要，可重试 |

## 13. 测试

- 既有测试：`init_app()` 默认关闭认证，`create_task` 等签名向后兼容，
  全量 pytest 必须通过。
- 新增：
  - `tests/test_auth.py`：首用户管理员、邀请码、登录/退出、停用、
    改密、管理员权限、登录限速。
  - `tests/test_isolation.py`：A 用户无法读取/删除/下载/打包 B 的
    任务、识别、压缩；列表/CSV 不含他人数据；批量删除不越权。
  - `tests/test_quota.py`：单文件上限、用户配额、磁盘预留（mock）、
    用量统计、源视频删除。
  - `tests/test_compressor.py`：档位命令生成、ffmpeg 缺失、进度解析、
    mock 压缩成功/失败、下载与归属。
  - `tests/test_migration.py`：旧记录归属迁移。
- 手工冒烟：本地 `python run.py` 走注册→登录→上传→提取→压缩→下载→
  配额提示；检查移动端导航。

## 14. 上线与回滚

1. 先在本地/测试目录运行全量测试与冒烟。
2. 服务器备份现有 `data/` 与代码。
3. 拉取新代码 → `pip install -r requirements-server.txt` →
   `.env` 配置 → `systemctl restart`。
4. 首次访问注册管理员；旧任务自动归属管理员。
5. 回滚：恢复上一版代码与 `data/` 备份；新增 `app.db` 与
   `compress/` 可保留（旧代码忽略）。

## 15. 验收标准

- 未登录无法访问任何业务页面/API；登录后只能看到自己的数据。
- 管理员可创建/停用/删除用户、重置密码、调整配额；不能误删最后一个管理员。
- 超过单文件上限或配额时上传被拒绝且提示清晰。
- 批量压缩可完成 ≥2 个视频，进度可见，结果可下载/打包，失败可诊断。
- 服务器依赖可在 Ubuntu 2C2G 上安装并启动；`/healthz` 正常；
  gunicorn 单 worker 下任务状态与后台线程正常。
- 既有测试全绿，新增测试覆盖越权与配额。

## 16. 风险与缓解

- **改动面大**：认证与归属校验涉及全部路由。缓解：统一 helper +
  越权测试逐项覆盖；保留 auth 关闭模式给既有测试。
- **2G 内存**：同时提取 + 压缩可能吃紧。缓解：各并发 1、
  ffmpeg 限线程、服务器不使用 torch。
- **3Mbps 带宽**：上传/下载慢。缓解：限制单文件、压缩输出、
  文档说明本地预压缩；压缩结果可直接提取避免二次上传。
- **旧数据归属**：迁移只补字段；多管理员场景归首个管理员，
  后续可在用户管理中转移（本次不做批量转移 UI）。
- **单 worker 阻塞**：长任务在后台线程，不占用请求线程；Gunicorn
  timeout 600s 覆盖大文件上传/下载。若未来扩容多 worker，需外置
  任务队列（非本次范围）。
