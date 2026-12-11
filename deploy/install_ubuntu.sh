#!/usr/bin/env bash
# ==================================================================
# 视频帧提取器 一键安装 / 升级脚本
#
#   sudo bash deploy/install_ubuntu.sh
#
# 适用：Ubuntu 22.04 / 24.04（阿里云轻量应用服务器 2C2G 即可）
# 特性：幂等；重复执行只会更新依赖并重启服务，不会覆盖 .env 与 data/。
# ==================================================================
set -euo pipefail

INSTALL_DIR="/opt/video-frame-extractor"
SERVICE_NAME="video-frame-extractor"
RUN_USER="vfe"
PORT=80

log()  { printf '\033[1;32m[安装]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[提示]\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31m[错误]\033[0m %s\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "请用 sudo 运行：sudo bash deploy/install_ubuntu.sh"

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
[[ -f "$SRC_DIR/wsgi.py" ]] || die "未找到 wsgi.py，请在项目根目录内运行本脚本"

# ---------- 1. 系统依赖 ----------
log "安装系统依赖（python3-venv / ffmpeg / nginx / rsync）…"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y python3 python3-venv ffmpeg nginx rsync curl \
    libglib2.0-0 libgomp1

# ---------- 2. 系统用户 ----------
if ! id -u "$RUN_USER" >/dev/null 2>&1; then
    log "创建系统用户 $RUN_USER …"
    useradd --system --create-home \
        --home-dir /var/lib/video-frame-extractor \
        --shell /usr/sbin/nologin "$RUN_USER"
fi

# ---------- 3. 部署代码 ----------
if [[ "$SRC_DIR" != "$INSTALL_DIR" ]]; then
    log "同步代码到 $INSTALL_DIR …"
    mkdir -p "$INSTALL_DIR"
    rsync -a \
        --exclude '.git' --exclude '__pycache__' --exclude '*.pyc' \
        --exclude '.venv' --exclude 'data' --exclude 'data_smoke' \
        --exclude '.env' --exclude 'dist' --exclude 'build' --exclude 'runs' \
        "$SRC_DIR"/ "$INSTALL_DIR"/
fi
APP_DIR="$INSTALL_DIR"

# ---------- 4. Python 虚拟环境 ----------
log "准备 Python 虚拟环境…"
if [[ ! -x "$APP_DIR/.venv/bin/python" ]]; then
    python3 -m venv "$APP_DIR/.venv"
fi
"$APP_DIR/.venv/bin/python" -m pip install --upgrade pip >/dev/null
"$APP_DIR/.venv/bin/pip" install -r "$APP_DIR/requirements-server.txt"

# ---------- 5. 环境变量 ----------
ENV_FILE="$APP_DIR/.env"
if [[ ! -f "$ENV_FILE" ]]; then
    log "生成 .env（随机 SECRET_KEY 与邀请码）…"
    SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
    INVITE_CODE="$(python3 -c 'import secrets; print(secrets.token_urlsafe(6))')"
    sed -e "s|^SECRET_KEY=.*|SECRET_KEY=${SECRET_KEY}|" \
        -e "s|^REGISTRATION_CODE=.*|REGISTRATION_CODE=${INVITE_CODE}|" \
        -e "s|^DATA_FOLDER=.*|DATA_FOLDER=${APP_DIR}/data|" \
        "$APP_DIR/deploy/env.example" > "$ENV_FILE"
else
    warn "已存在 $ENV_FILE，保留原配置（如需修改请编辑后重启服务）"
fi
chmod 600 "$ENV_FILE"
chown "$RUN_USER":"$RUN_USER" "$ENV_FILE"

DATA_DIR="$(grep -E '^DATA_FOLDER=' "$ENV_FILE" | head -1 | cut -d= -f2-)"
DATA_DIR="${DATA_DIR:-$APP_DIR/data}"
install -d -o "$RUN_USER" -g "$RUN_USER" "$DATA_DIR"

# 服务进程需要对代码目录有写权限（task JSON、模型库、上传目录等）
chown -R "$RUN_USER":"$RUN_USER" "$APP_DIR"

# ---------- 6. systemd ----------
log "安装 systemd 服务 $SERVICE_NAME …"
sed "s|__APP_DIR__|${APP_DIR}|g" \
    "$APP_DIR/deploy/video-frame-extractor.service" \
    > "/etc/systemd/system/${SERVICE_NAME}.service"
chmod 644 "/etc/systemd/system/${SERVICE_NAME}.service"
systemctl daemon-reload
systemctl enable "$SERVICE_NAME" >/dev/null
systemctl restart "$SERVICE_NAME"

# ---------- 7. Nginx ----------
log "配置 Nginx（端口 ${PORT}）…"
install -m 644 "$APP_DIR/deploy/nginx-video-frame-extractor.conf" \
    "/etc/nginx/sites-available/${SERVICE_NAME}"
ln -sf "/etc/nginx/sites-available/${SERVICE_NAME}" \
    "/etc/nginx/sites-enabled/${SERVICE_NAME}"
if [[ -L /etc/nginx/sites-enabled/default ]]; then
    warn "停用 Nginx 默认站点（sites-enabled/default），让本应用接管 80 端口"
    rm -f /etc/nginx/sites-enabled/default
fi
nginx -t
systemctl enable nginx >/dev/null
systemctl reload nginx

# ---------- 8. 防火墙 ----------
if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q 'Status: active'; then
    ufw allow 'Nginx Full' >/dev/null 2>&1 || true
    log "已在 ufw 中放行 80/443"
fi

# ---------- 9. 健康检查 ----------
log "等待服务启动…"
HEALTH_OK=0
for _ in $(seq 1 15); do
    if curl -fsS -m 3 http://127.0.0.1/healthz >/dev/null 2>&1; then
        HEALTH_OK=1
        break
    fi
    sleep 1
done

echo
echo "=============================================================="
if [[ "$HEALTH_OK" -eq 1 ]]; then
    echo "  安装完成，服务已启动"
    echo "  健康检查: $(curl -fsS -m 3 http://127.0.0.1/healthz)"
else
    echo "  安装完成，但健康检查未通过"
    echo "  请执行: journalctl -u ${SERVICE_NAME} -n 80 --no-pager"
fi
echo
echo "  访问地址 : http://<服务器公网IP>/"
echo "  邀请码   : $(grep -E '^REGISTRATION_CODE=' "$ENV_FILE" | cut -d= -f2-)"
echo "  配置文件 : $ENV_FILE"
echo "  查看日志 : journalctl -u ${SERVICE_NAME} -f"
echo "  重启服务 : systemctl restart ${SERVICE_NAME}"
echo
echo "  第一个注册的账号自动成为管理员。"
echo "  请确认阿里云防火墙/安全组已放行 22、80、443 端口。"
echo "=============================================================="
