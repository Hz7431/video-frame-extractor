# 发布流程（适配 AI 高频改代码）

> 目标：任何人（包括 AI 助手）改完代码后，按本文档一条命令即可发布新版本到 GitHub Release，用户直接下载 exe。

## 核心原则

1. **版本号单一来源**：`desktop/CHANGELOG.md` 顶部的 `## vX.Y.Z` 就是版本号。发布脚本自动读取，不用手动改版本号。
2. **发布包与源码分离**：`desktop/dist/*.zip` 被 `.gitignore` 忽略，不进 git；只作为 Release 附件上传。这样仓库始终轻量，AI 改代码不会携带 500MB 二进制。
3. **可重复运行**：同一脚本再次运行会跳过已存在的仓库 / Release，覆盖同名附件，不产生重复资产。
4. **源码推送走 SSH**（已配好 key），**API 操作用 token**。SSH key 用于推代码，token 用于建仓库 / 建 Release / 传附件。

## 发布步骤

### 第一步：改完代码后，先更新 CHANGELOG

每次 AI 改完代码并验证通过后，在 `desktop/CHANGELOG.md` 顶部插入新版本段落：

```markdown
## v1.3.4 · 2026-12-12

### 本次改了什么
- 一句话说明改动（用户视角）
- 另一句说明
```

版本号格式必须是 `## v数字.数字.数字`，发布脚本靠它识别版本。

### 第二步：重建发布包

```powershell
cd desktop
powershell -ExecutionPolicy Bypass -File .\scripts\build-release.ps1 -Configuration Both
```

产出（脚本自动做 SHA256 校验）：

- `desktop/dist/CuvetteStudio-CPU-win-x64.zip`
- `desktop/dist/CuvetteStudio-GPU-DirectML-win-x64.zip`
- `desktop/dist/release-manifest.json`（含 SHA256，发布脚本据此读取文件名和校验值）

### 第三步：提交代码

```bash
cd "/g/训练数据/video-frame-extractor"
git add -A
git commit -m "feat: 本次改动说明"
```

### 第四步：一键发布

```bash
bash publish_release.sh
```

脚本自动按顺序做：

1. 校验 token（读环境变量 `GITHUB_TOKEN`，没有则提示输入，不回显）
2. 建仓库（已存在跳过）
3. SSH 推送 `main` 分支 + 创建并推送 tag（版本号来自 CHANGELOG）
4. 建 Release，说明正文从 CHANGELOG 该版本段落自动抽取，附带 SHA256 表格
5. 上传两个 zip（同名先删后传，可重复运行）

输出下载地址：`https://github.com/Hz7431/video-frame-extractor/releases/tag/vX.Y.Z`

### 显式指定版本

如果 CHANGELOG 暂时没更新，可以显式传版本号：

```bash
bash publish_release.sh v1.3.4
```

## Token 准备（只做一次）

1. 打开 https://github.com/settings/tokens
2. **Generate new token (classic)**
3. Note 填 `video-frame-extractor-publish`，Expiration 选 90 天（或 No expiration）
4. 勾选 **`repo`** 一整组（含 repo:status / repo_deployment / public_repo 等）
5. 生成后立即复制（只显示一次）

使用方式二选一：

```bash
# 方式 A：脚本运行时提示输入（推荐，token 不落盘）
bash publish_release.sh

# 方式 B：环境变量（适合 CI / 自动化）
GITHUB_TOKEN=ghp_xxx bash publish_release.sh v1.3.4
```

Token 过期后重新生成一个即可，其他流程不变。

## AI 改代码时的注意事项

- AI 每次改完代码，让它同步更新 `desktop/CHANGELOG.md` 顶部版本号和说明——这是发布流程的唯一版本来源。
- AI 改的是源码（app/、desktop/src/、tests/ 等），发布包 `desktop/dist/*.zip` 必须**重新构建**，否则 Release 里还是旧 exe。构建命令见上面第二步。
- 提交前确认 `git status` 干净；`.gitignore` 已排除 `.venv*`、`data/`、`weights/`、`desktop/dist/` 等大目录，AI 不会误提交 500MB 文件。
- 每次发布都会打一个 git tag（`vX.Y.Z`），GitHub 上可追溯每次改动对应的源码版本。

## 当前状态

- 源码已提交：`f91b449`（v1.3.3 全量源码）+ `fff94e9`（发布脚本 + 本文档）
- SSH 认证：可用（`Hi Hz7431!`）
- 发布包：v1.3.3，CPU 258M / GPU 259M，SHA256 已校验
- 仓库：尚未创建（等有效 token）
- 首次发布命令：生成 token 后运行 `bash publish_release.sh`，或先建空仓库再告诉我推源码
