#!/usr/bin/env bash
# ================================================================
# CuvetteStudio GitHub 发布脚本（可重复运行，适配 AI 高频改代码）
#
# 用法（项目根目录，Git Bash）:
#   bash publish_release.sh                 # 版本号自动从 CHANGELOG 顶部读取
#   bash publish_release.sh v1.3.4           # 显式指定版本
#   GITHUB_TOKEN=xxx bash publish_release.sh v1.3.4
#
# Token 权限: classic token 勾 repo；fine-grained 需 Contents: write
# 源码推送走 SSH（已配置），API 操作用 GITHUB_TOKEN
# ================================================================
set -euo pipefail

REPO_OWNER="Hz7431"
REPO_NAME="video-frame-extractor"
REPO_DESC="CuvetteStudio - 比色皿视频帧提取与浓度分析桌面/网页工具"
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

# ---- 版本：参数优先，否则读 CHANGELOG 第一个 ## vX.Y.Z ----
if [ -n "${1:-}" ]; then
  TAG="$1"
else
  TAG=$(grep -m1 -oE '^## v[0-9]+\.[0-9]+\.[0-9]+' desktop/CHANGELOG.md | cut -d' ' -f2)
fi
[ -n "$TAG" ] || { echo "✗ 无法从 CHANGELOG 读取版本号，请显式传入：bash publish_release.sh v1.3.4" >&2; exit 1; }
RELEASE_TITLE="CuvetteStudio $TAG - Windows 桌面版"

# ---- Token ----
if [ -z "${GITHUB_TOKEN:-}" ]; then
  read -r -s -p "请输入 GitHub Personal Access Token（classic，勾选 repo）: " GITHUB_TOKEN
  echo
fi
export GITHUB_TOKEN
API_HDR=(-H "Authorization: Bearer $GITHUB_TOKEN" -H "Accept: application/vnd.github+json")
die() { echo "✗ $*" >&2; exit 1; }

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

echo "==> 1/6 验证 token"
if ! USER_JSON=$(curl -sf "${API_HDR[@]}" https://api.github.com/user); then
  die "token 无效（Bad credentials）。请到 https://github.com/settings/tokens 生成 classic token 并勾选 repo"
fi
LOGIN=$(printf '%s' "$USER_JSON" | grep -o '"login": *"[^"]*"' | head -1 | cut -d'"' -f4)
echo "已登录: $LOGIN"

echo "==> 2/6 确认发布包（从 release-manifest.json 读取）"
python - "$TMP_DIR/assets.tsv" <<'PY'
import json, os, sys
m = json.load(open("desktop/dist/release-manifest.json", encoding="utf-8"))
rows = []
for x in m:
    p = "desktop/dist/" + os.path.basename(x["Zip"])
    assert os.path.isfile(p), f"缺少发布包: {p}"
    rows.append(os.path.basename(p) + "\t" + p + "\t" + x["ZipSHA256"])
open(sys.argv[1], "w", encoding="utf-8").write("\n".join(rows) + "\n")
PY
[ -s "$TMP_DIR/assets.tsv" ] || die "manifest 中没有发布包"
while IFS=$'\t' read -r n _ s; do echo "  $n  sha256=${s,,}"; done < "$TMP_DIR/assets.tsv"

echo "==> 3/6 创建仓库（已存在则跳过）"
if curl -sf "${API_HDR[@]}" "https://api.github.com/repos/$REPO_OWNER/$REPO_NAME" >/dev/null; then
  echo "仓库已存在"
else
  printf '{"name":"%s","description":"%s","private":false}' "$REPO_NAME" "$REPO_DESC" > "$TMP_DIR/repo.json"
  curl -sf -X POST https://api.github.com/user/repos "${API_HDR[@]}" \
    --data-binary @"$TMP_DIR/repo.json" >/dev/null || die "创建仓库失败（检查 token 的 repo 权限）"
  echo "仓库已创建"
fi

echo "==> 4/6 推送源码与 tag（SSH）"
git remote remove origin 2>/dev/null || true
git remote add origin "git@github.com:$REPO_OWNER/$REPO_NAME.git"
git push -u origin HEAD:main || die "推送 main 失败（确认 SSH key 已加到 GitHub）"
if git rev-parse -q --verify "refs/tags/$TAG" >/dev/null; then
  echo "本地 tag $TAG 已存在"
else
  git tag -a "$TAG" -m "$RELEASE_TITLE"
  echo "已创建 tag $TAG"
fi
git push origin "$TAG" 2>/dev/null || echo "远端 tag 已存在，跳过"
echo "源码与 tag 已推送"

# ---- Release body：从 CHANGELOG 抽取该版本段落（Python 直接以 UTF-8 写文件） ----
echo "==> 5/6 创建/更新 Release"
python - "$TAG" "$TMP_DIR/release_body.md" <<'PY'
import re, sys
tag, dest = sys.argv[1], sys.argv[2]
lines = open("desktop/CHANGELOG.md", encoding="utf-8").read().splitlines()
out, on = [], False
for ln in lines:
    if re.match(r"^## v\d+\.\d+\.\d+", ln):
        if on: break
        on = ln.split()[1] == tag
        continue
    if on: out.append(ln)
if not out:
    out = [f"## {tag}", "", "详见 desktop/CHANGELOG.md"]
open(dest, "w", encoding="utf-8").write("\n".join(out).strip())
PY
cp "$TMP_DIR/release_body.md" "$TMP_DIR/release_full.md"
cat >> "$TMP_DIR/release_full.md" <<'EOF'


### 下载
- CPU 版：`CuvetteStudio-CPU-win-x64.zip`（推荐）
- GPU 版：`CuvetteStudio-GPU-DirectML-win-x64.zip`（DirectML）

### SHA256 校验
| 文件 | SHA256 |
| --- | --- |
EOF
while IFS=$'\t' read -r n _ s <&3; do printf '| %s | `%s` |\n' "$n" "${s,,}" >> "$TMP_DIR/release_full.md"; done 3< "$TMP_DIR/assets.tsv"

python - "$TAG" "$RELEASE_TITLE" "$TMP_DIR/release_full.md" "$TMP_DIR/release.json" <<'PY'
import json, sys
tag, title, body_path, out = sys.argv[1:]
body = open(body_path, encoding="utf-8").read()
json.dump({"tag_name": tag, "name": title, "body": body, "draft": False, "prerelease": False},
          open(out, "w", encoding="utf-8"), ensure_ascii=False)
PY

if RELEASE_JSON=$(curl -sf "${API_HDR[@]}" \
    "https://api.github.com/repos/$REPO_OWNER/$REPO_NAME/releases/tags/$TAG"); then
  REL_ID=$(printf '%s' "$RELEASE_JSON" | grep -o '"id": *[0-9]*' | head -1 | grep -o '[0-9]*')
  curl -sf -X PATCH "${API_HDR[@]}" \
    "https://api.github.com/repos/$REPO_OWNER/$REPO_NAME/releases/$REL_ID" \
    --data-binary @"$TMP_DIR/release.json" >/dev/null || die "更新 Release 失败"
  echo "Release $TAG 已更新"
else
  RELEASE_JSON=$(curl -sf -X POST "https://api.github.com/repos/$REPO_OWNER/$REPO_NAME/releases" \
    "${API_HDR[@]}" --data-binary @"$TMP_DIR/release.json") || die "创建 Release 失败"
  echo "Release $TAG 已创建"
fi
UPLOAD_URL=$(printf '%s' "$RELEASE_JSON" | grep -o '"upload_url": *"[^"]*"' | head -1 | cut -d'"' -f4 | sed 's/{?name,label}//')

echo "==> 6/6 上传 exe zip（同名 asset 先删后传，保证可重复）"
EXISTING=$(curl -sf "${API_HDR[@]}" \
  "https://api.github.com/repos/$REPO_OWNER/$REPO_NAME/releases/tags/$TAG" || true)
while IFS=$'\t' read -r n p s <&3; do
  if printf '%s' "$EXISTING" | grep -q "\"name\": *\"$n\""; then
    AID=$(printf '%s' "$EXISTING" | python -c 'import json,sys; d=json.load(sys.stdin); print(next((a["id"] for a in d.get("assets",[]) if a["name"]==sys.argv[1]), ""))' "$n")
    [ -z "$AID" ] || curl -sf -X DELETE "${API_HDR[@]}" \
      "https://api.github.com/repos/$REPO_OWNER/$REPO_NAME/releases/assets/$AID" >/dev/null || true
  fi
  echo "上传 $n（$(du -h "$p" | cut -f1)）..."
  curl -sf -X POST "${UPLOAD_URL}?name=$n" "${API_HDR[@]}" \
    -H "Content-Type: application/zip" --data-binary @"$p" >/dev/null || die "上传 $n 失败"
  echo "  ✓ $n 完成"
done 3< "$TMP_DIR/assets.tsv"

echo ""
echo "============================================"
echo "发布完成：$TAG"
echo "https://github.com/$REPO_OWNER/$REPO_NAME/releases/tag/$TAG"
echo "============================================"
