# 阿里云部署指南（Ubuntu + Nginx + gunicorn）

目标机器：阿里云轻量应用服务器 99 元档（2 vCPU / 2 GB / 40 GB / 3 Mbps，
Ubuntu 22.04 或 24.04）。整套服务只占一个进程：gunicorn **1 worker + 4
threads**，任务进度、压缩线程都在进程内，因此**不要**调大 worker 数量。

```
浏览器 ──HTTP/HTTPS──> Nginx :80/:443 ──> gunicorn 127.0.0.1:8000 (1 worker)
                                             ├── ffmpeg 压缩子进程
                                             ├── ONNX Runtime CPU 识别
                                             └── SQLite(data/app.db) + JSON 任务记录
```

---

## 1. 控制台准备

1. 轻量服务器控制台 →「防火墙」放行 **22、80、443**（如果以后上 HTTPS，
   443 必须放行）。
2. 记录服务器**公网 IP**。
3. （可选）创建快照，便于回滚。

> 注意：不打开 80 端口，浏览器会一直超时；不打开 22 端口，SSH 会连不上。

## 2. 上传代码并安装

在本地项目根目录执行（Windows 可用 Git Bash / WSL）：

```bash
rsync -avz \
  --exclude '.venv' --exclude 'data' --exclude 'data_smoke' \
  --exclude 'dist' --exclude 'build' --exclude 'runs' --exclude '__pycache__' \
  ./ root@<公网IP>:/root/video-frame-extractor/
```

登录服务器并执行安装脚本：

```bash
ssh root@<公网IP>
cd /root/video-frame-extractor
bash deploy/install_ubuntu.sh
```

脚本会完成：

- 安装 `python3-venv`、`ffmpeg`、`nginx`、`rsync`、`curl`；
- 创建系统用户 `vfe`，把代码同步到 `/opt/video-frame-extractor`；
- 创建 `.venv` 并安装 `requirements-server.txt`（**不含 torch / ultralytics**）；
- 生成 `.env`：随机 `SECRET_KEY` 与注册邀请码，数据目录 `/opt/video-frame-extractor/data`；
- 安装并启动 `video-frame-extractor.service`；
- 写入 Nginx 站点配置，停用默认站点，`nginx -t` 后重载；
- 访问 `/healthz` 做一次健康检查，并打印邀请码。

脚本可重复执行：升级代码后再跑一次即可，**不会覆盖 `.env` 和 `data/`**。

## 3. 用 IP 直接访问（无需备案）

浏览器打开 `http://<公网IP>/`：

1. **第一个注册的账号自动成为管理员**；
2. 之后的账号注册需要安装脚本打印的邀请码（也可在 `.env` 的
   `REGISTRATION_CODE` 修改后重启服务）；
3. 管理员可在「管理」页面创建/停用账号、重置密码、调整弹性配额（新账号默认不限额）。

IP 访问使用 HTTP，`.env` 中保持 `SESSION_COOKIE_SECURE=0`，否则浏览器不会
保存登录 Cookie，表现为“登录后又回到登录页”。

## 4. 域名 + HTTPS（可选，大陆服务器需备案）

1. 域名解析：添加 A 记录指向服务器公网 IP；
2. 阿里云 ICP 备案（大陆节点必须，约 1~3 周）；
3. 备案通过后安装证书：

```bash
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d your-domain.com
```

4. 编辑 `/opt/video-frame-extractor/.env`：

```ini
SESSION_COOKIE_SECURE=1
```

5. 重启服务：

```bash
sudo systemctl restart video-frame-extractor
```

certbot 会自动续期（`systemctl list-timers | grep certbot` 可确认）。

## 5. 配置说明（`/opt/video-frame-extractor/.env`）

默认策略：新账号**不设个人配额**，按需弹性使用服务器空间，只有
`DISK_RESERVE_MB` 安全保留线是硬保护。只有需要约束个别账号时，才在管理页
单独设置配额（`0` = 不限额），无需提前给 30 个账号分配额度。

| 变量 | 默认（env.example） | 说明 |
| --- | --- | --- |
| `SECRET_KEY` | 安装时随机生成 | 登录 Cookie 签名密钥，泄露后需立即更换 |
| `DATA_FOLDER` | `/opt/video-frame-extractor/data` | 所有用户数据与 `app.db` 都在这里 |
| `AUTH_ENABLED` | `1` | 服务器上必须为 1 |
| `REGISTRATION_CODE` | 安装时随机生成 | 注册邀请码，建议定期更换 |
| `MAX_VIDEO_MB` | `300` | 单个视频上限；Nginx 的 `client_max_body_size` 需 ≥ 此值 |
| `USER_QUOTA_MB` | `0` | 新账号的个人存储配额；`0` = 不限额（推荐，按需弹性使用） |
| `DISK_RESERVE_MB` | `5120` | 磁盘保留空间，低于此值时拒绝上传（507） |
| `MAX_CONCURRENT_TASKS` | `1` | 同时执行的视频任务数；2C2G 建议 1 |
| `KEEP_SOURCE_VIDEO` | `0` | 提取完成后删除源视频，省空间 |
| `COMPRESS_THREADS` | `2` | 每个 ffmpeg 压缩任务使用的线程数 |
| `COMPRESS_RETENTION_DAYS` | `7` | 压缩结果保留天数，过期自动清理 |
| `SESSION_COOKIE_SECURE` | `0` | 上 HTTPS 后改为 1 |

修改 `.env` 后执行 `sudo systemctl restart video-frame-extractor` 生效。

## 6. 日常运维

```bash
# 服务状态 / 日志
systemctl status video-frame-extractor
journalctl -u video-frame-extractor -f
journalctl -u video-frame-extractor -n 200 --no-pager

# Nginx 日志
tail -f /var/log/nginx/access.log /var/log/nginx/error.log

# 健康检查
curl -s http://127.0.0.1/healthz
# {"status":"ok","version":"2.0.0","auth_enabled":true,
#  "ffmpeg":true,"disk_free_mb":xxxx,"users":n}
```

`ffmpeg` 为 `false` 时，压缩页不可用；`disk_free_mb` 接近
`DISK_RESERVE_MB` 时上传会被拒绝。

### 备份

只备份 `/opt/video-frame-extractor/data/`（包含 `app.db` 与所有文件）。
推荐停机备份，保证 SQLite 与文件一致：

```bash
sudo systemctl stop video-frame-extractor
sudo tar czf /root/vfe-data-$(date +%F).tar.gz -C /opt/video-frame-extractor data
sudo systemctl start video-frame-extractor
```

把压缩包下载到本地或上传到 OSS。恢复时解压回原路径并
`chown -R vfe:vfe /opt/video-frame-extractor/data`。

### 升级

```bash
# 本地重新 rsync 代码后，在服务器上：
cd /root/video-frame-extractor
bash deploy/install_ubuntu.sh   # 重装依赖 + 重启；.env 与 data 保留
```

升级前建议先做一次备份。

## 7. 常见问题

**上传报 413**
- 若提示“文件过大”：同时检查 `.env` 的 `MAX_VIDEO_MB`，以及 Nginx 站点配置里的
  `client_max_body_size`（默认 520m）。改完都要重启/重载。
- 若提示“存储配额不足”：该账号被单独设了上限，管理员在「管理」页把配额改为
  `0`（不限额）或点「全部设为不限额」即可。
- 大视频建议先到「压缩」页压到 640p/1280p 再提取帧。

**提示磁盘空间不足（507）**
- 服务器磁盘可用空间已低于 `DISK_RESERVE_MB`。提示中会显示该账号已占用量，
  可按提示到「历史记录」或「压缩」页删除旧文件；管理页顶部可查看整块磁盘用量。
- 也可调小 `DISK_RESERVE_MB`；同时检查 `/var/log` 是否占满。

**页面 502 Bad Gateway**
- gunicorn 没起来：`journalctl -u video-frame-extractor -n 100 --no-pager`
  查看原因（常见：依赖没装完、`data/` 权限不对、端口被占）。
- 确认 `systemctl status video-frame-extractor` 为 active。

**压缩一直失败 / 提示 ffmpeg 不可用**
- `which ffmpeg` 是否有输出；`ffmpeg -version` 能否执行。
- 缺失时 `sudo apt install -y ffmpeg` 后重启服务。
- 检查 `/healthz` 的 `ffmpeg` 字段。

**内存不足（OOM，服务被系统杀掉）**
- 确认 `MAX_CONCURRENT_TASKS=1`、`COMPRESS_THREADS=2`；
- 2G 内存建议增加 2G swap：
  ```bash
  fallocate -l 2G /swapfile && chmod 600 /swapfile
  mkswap /swapfile && swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
  ```
- 在线识别优先使用 INT8 量化的 `.onnx` 模型。

**上传/下载很慢**
- 99 元档带宽 3 Mbps，理论约 375 KB/s；300 MB 视频需要十几分钟。
  尽量在本地先压缩，或升级带宽/使用 OSS。

**模型上传提示无法转换 `.pt`**
- 服务器版不含 torch/ultralytics，只支持 `.onnx`。请在本地用桌面版
  转换后再上传 `.onnx`。

**邀请码泄露 / 想换邀请码**
- 修改 `.env` 的 `REGISTRATION_CODE`，然后重启服务；已注册账号不受影响。

**忘记管理员密码**
- 让另一位管理员在「管理」页面重置；若没有其他管理员，可在服务器上停服
  后用 Python 调用 `app.services.user_store.UserStore` 重置，或从备份恢复。

## 8. 卸载

```bash
sudo systemctl disable --now video-frame-extractor
sudo rm -f /etc/systemd/system/video-frame-extractor.service
sudo rm -f /etc/nginx/sites-enabled/video-frame-extractor \
           /etc/nginx/sites-available/video-frame-extractor
sudo nginx -t && sudo systemctl reload nginx
# 数据目录确认不再需要后再删除：
# sudo rm -rf /opt/video-frame-extractor
```
