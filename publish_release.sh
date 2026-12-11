#!/usr/bin/env bash
# ================================================================
# CuvetteStudio v1.3.3 GitHub 发布脚本
#
# 用法（Git Bash 中运行，从项目根目录）:
#   bash publish_release.sh
# 脚本会提示输入 GitHub Personal Access Token（输入时不回显）。
# 也可预先设置环境变量：GITHUB_TOKEN=xxx bash publish_release.sh
#
# 自动完成：创建仓库 -> SSH 推送源码 -> 创建 Release -> 上传两个 exe zip
# Token 权限要求：classic token 勾选 repo；fine-grained 需 Contents: write
# ================================================================
set -euo pipefail

REPO_OWNER="Hz7431"
REPO_NAME="video-frame-extractor"
REPO_DESC="CuvetteStudio - 比色皿视频帧提取与浓度分析桌面/网页工具"
TAG="v1.3.3"
RELEASE_TITLE="CuvetteStudio v1.3.3 - Windows 桌面版"
DIST_DIR="$(cd "$(dirname "$0")" && pwd)/desktop/dist"
CPU_ZIP="$DIST_DIR/CuvetteStudio-CPU-win-x64.zip"
GPU_ZIP="$DIST_DIR/CuvetteStudio-GPU-DirectML-win-x64.zip"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

if [ -z "${GITHUB_TOKEN:-}" ]; then
  read -r -s -p "请输入 GitHub Personal Access Token: " GITHUB_TOKEN
  echo
fi
export GITHUB_TOKEN
API_HDR=(-H "Authorization: Bearer $GITHUB_TOKEN" -H "Accept: application/vnd.github+json")

die() { echo "✗ $*" >&2; exit 1; }

echo "==> 1/5 验证 token"
USER_JSON=$(curl -sf "${API_HDR[@]}" https://api.github.com/user) || die "token 无效（Bad credentials）"
LOGIN=$(printf '%s' "$USER_JSON" | grep -o '"login": *"[^"]*"' | head -1 | cut -d'"' -f4)
echo "已登录: $LOGIN"

echo "==> 2/5 创建仓库（已存在则跳过）"
if curl -sf "${API_HDR[@]}" "https://api.github.com/repos/$REPO_OWNER/$REPO_NAME" >/dev/null; then
  echo "仓库已存在"
else
  printf '{"name":"%s","description":"%s","private":false}' "$REPO_NAME" "$REPO_DESC" > "$TMP_DIR/repo.json"
  curl -sf -X POST https://api.github.com/user/repos "${API_HDR[@]}" \
    --data-binary @"$TMP_DIR/repo.json" >/dev/null || die "创建仓库失败（检查 token 的 repo 权限）"
  echo "仓库已创建"
fi

echo "==> 3/5 推送源码（SSH）"
git remote remove origin 2>/dev/null || true
git remote add origin "git@github.com:$REPO_OWNER/$REPO_NAME.git"
git push -u origin HEAD:main || die "推送失败（确认 SSH key 已加到 GitHub）"
echo "源码已推送到 main"

echo "==> 4/5 创建 Release"
cat > "$TMP_DIR/release_body.md" <<'EOF'
## CuvetteStudio v1.3.3

Windows 10/11 x64 桌面版，免安装、免管理员、离线运行。

### 下载
- **CPU 版**（推荐大多数用户）：`CuvetteStudio-CPU-win-x64.zip`
- **GPU 版**（DirectML，需兼容显卡）：`CuvetteStudio-GPU-DirectML-win-x64.zip`

### 本次更新
- 一张图并排多支比色皿：合并框自动切分（11 支图 4 框 → 11 框）
- 梯度图液面高度对齐、皿体归一化
- 网页端识别逻辑同步，538 项测试通过

### SHA256 校验
| 文件 | SHA256 |
| --- | --- |
| CPU zip | `1dbd2cd057f835e50e0eb96ee8ee74d30a98cd6aea33c0291a03bccddbd4dff8` |
| GPU zip | `f34581205c9552182bbb46f78870c941287b1e37a1e4f37fa7064745b875a105` |
EOF
BODY_B64=$(base64 -w0 < "$TMP_DIR/release_body.md")
cat > "$TMP_DIR/release.json" <<EOF
{"tag_name":"$TAG","name":"$RELEASE_TITLE","body":"$(printf '%s' "$BODY_B64" | base64 -d | sed ':a;N;$!ba;s/\n/\\n/g; s/"/\\"/g')","draft":false,"prerelease":false}
EOF
RELEASE_JSON=$(curl -sf -X POST "https://api.github.com/repos/$REPO_OWNER/$REPO_NAME/releases" \
  "${API_HDR[@]}" --data-binary @"$TMP_DIR/release.json" 2>/dev/null) \
  || RELEASE_JSON=$(curl -sf "${API_HDR[@]}" \
      "https://api.github.com/repos/$REPO_OWNER/$REPO_NAME/releases/tags/$TAG") \
  || die "创建 Release 失败"
UPLOAD_URL=$(printf '%s' "$RELEASE_JSON" | grep -o '"upload_url": *"[^"]*"' | head -1 | cut -d'"' -f4 | sed 's/{?name,label}//')
echo "Release 已创建"

echo "==> 5/5 上传 exe zip 附件（共约 517MB，取决于网速）"
for zip in "$CPU_ZIP" "$GPU_ZIP"; do
  name=$(basename "$zip")
  echo "上传 $name ..."
  curl -sf -X POST "${UPLOAD_URL}?name=$name" "${API_HDR[@]}" \
    -H "Content-Type: application/zip" --data-binary @"$zip" >/dev/null \
    || die "上传 $name 失败"
  echo "✓ $name 完成"
done

echo ""
echo "============================================"
echo "发布完成！下载地址："
echo "https://github.com/$REPO_OWNER/$REPO_NAME/releases/tag/$TAG"
echo "============================================"
