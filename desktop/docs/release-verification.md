# CuvetteStudio 发布验证记录

验证日期：2026-12-09  
版本：1.3.0  
运行平台：Windows 10/11 x64（开发机：NVIDIA GeForce MX450）

本文件记录发布前的验证方法与结果；面向使用者的交付说明见 `dist\交付与验证说明.md`。

## 1. 发布结构

v1.3.0 沿用**便携目录**（非单文件）：

- 入口 `CuvetteStudio.exe` 152,576 字节（apphost），托管程序集与 .NET 运行时为独立 DLL。
- `runtime\models\item.onnx`、`runtime\tools\ffmpeg.exe`、`runtime\tools\ffprobe.exe` 随包携带，Release 直接读取 EXE 同级目录。
- 不使用 `PublishSingleFile` / `IncludeNativeLibrariesForSelfExtract`，也没有模型与 FFmpeg 的内嵌资源。
- 缺失运行文件时给出明确提示：“请完整解压 ZIP，不要只复制 EXE”。

打包脚本 `scripts\build-release.ps1`（`-Configuration Both`）依次执行：编译与测试 → publish → 复制 runtime/docs/licenses → `scripts\verify-package.ps1` 离线启动验证 → 写入 `docs\启动验证.json`、`docs\功能验证.json`、`docs\版本与校验.json` → 生成 ZIP 与 `dist\release-manifest.json`。

## 2. 自动化测试

| 配置 | 结果 | 耗时 | 报告 |
|---|---:|---:|---|
| Debug | 35 / 35 通过 | 30 s | `test-results\` |
| Cpu | 35 / 35 通过 | 30 s | `test-results\Cpu-tests.trx` |
| Gpu | 35 / 35 通过 | 30 s | `test-results\Gpu-tests.trx` |

其中 `GradientEvidenceTests.RealBatch_EveryCuvetteIsTheSameSize` 是**真实批次回归**：把 `CUVETTE_EVIDENCE_CROPS` 指向真实批次（11 个浓度，每个 50 张裁剪图）的镜像目录后，按正式参数（Scale=2、Gap=14、cuvette 对齐）渲染整条梯度图，再回读成品像素断言：

| 断言 | 要求 | 实测 |
|---|---|---|
| 每格都按整支皿体渲染 | `BodyAligned == 11`、`ContentFallback == 0` | 11 / 0 |
| 皿体宽度一致 | 极差 ≤ max(6px, 中位 × 15%) | 极差 4px |
| 底边同线 | 极差 ≤ 2px | 0px |
| 水平居中 | 每格中心偏离格中心 ≤ 6px | ≤ 1px |
| 液面同线 | 11 格液面行极差 ≤ max(6px, 2% 格高) | 3px |

未设置该环境变量时测试自动早退（跳过真实数据依赖），因此 CI 与普通机器上仍然可运行。

真实双视频集成测试（`15.mp4` + `150.mp4`，各请求 3 帧）：


| 项目 | CPU | GPU-DirectML |
|---|---:|---:|
| 推理后端 | ONNX Runtime · CPU · 4 线程 | ONNX Runtime · DirectML · NVIDIA GeForce MX450 · 设备 0 |
| 耗时 | 20.857 s | 21.289 s |
| 帧 / 裁剪 | 3 / 3（两个视频） | 3 / 3（两个视频） |
| 梯度图 | 412 × 505，整支对齐 2 / 2 | 412 × 505，整支对齐 2 / 2 |
| 续做复用文件 | 是 | 是 |
| 导出 ZIP 条目 | 18 | 18 |

报告：`test-results\integration-cpu.json`、`test-results\integration-gpu.json`（同时复制进包内 `docs\功能验证.json`）。

## 3. 离线启动验证（`scripts\verify-package.ps1`）

对每个正式包执行：

1. 校验 13 个必需文件存在，入口 EXE < 2 MB；
2. 比对随包模型与 FFmpeg 的 SHA-256 与源文件一致；
3. 把整个目录复制到隔离副本，设置 `CUVETTE_DATA_DIR` 为全新数据目录，并把 PATH 限制为 `C:\Windows\System32;C:\Windows`；
4. 启动并按**窗口标题**定位主窗口（避免输入法状态窗口抢占 `MainWindowHandle`），校验标题与界面文本（必须出现“视频帧提取”）；
5. `PrintWindow` 截图（锁屏下也能得到真实窗口内容）；
6. 校验数据目录中**没有** `runtime` 解包残留。

| 项目 | CPU | GPU-DirectML |
|---|---:|---:|
| 结果 | 通过 | 通过 |
| 耗时（含复制约 250 MB） | 4.65 s | 5.83 s |
| DLL 数量 | 468 | 467 |
| 解包内嵌资源 | 否 | 否 |
| 主窗口 / 界面内容 | 已验证 / 已验证 | 已验证 / 已验证 |

报告：`test-results\startup-Cpu|startup-Gpu\startup-report.json`（同时复制进包内 `docs\启动验证.json`）。

## 4. 正式包界面验收

### 4.1 五页导航（`scripts\ui-smoke.ps1`）

对 `dist\CuvetteStudio-CPU\CuvetteStudio.exe` 与 `dist\CuvetteStudio-GPU-DirectML\CuvetteStudio.exe` 执行五页验收：导航点击、预期文本、截图、安全退出。

- CPU：PASS，截图 `test-results\ui-v1.3-cpu\01-extract.png … 05-guide.png`
- GPU：PASS，截图 `test-results\ui-v1.3-gpu\01-extract.png … 05-guide.png`

### 4.2 真实 11 视频批次的梯度预览证据

用真实裁剪图（浓度 0、5、10、15、20、30、50、100、150、200、250 μM，每个视频 60 张裁剪图）构建工作区，启动**正式包**并打开「浓度梯度对比」，等待状态栏出现对齐结果后截图：

| 项目 | CPU | GPU-DirectML |
|---|---|---|
| 状态栏 | `1400×428px · 整支比色皿对齐 11/11 · 2 个略高已裁齐 · 11 个已改用完整比色皿的裁剪图` | 同左 |
| 选中视频 | 已选 11 / 11 个视频 | 已选 11 / 11 个视频 |
| 截图 | `test-results\ui-v1.3-cpu\gradient-cpu.png` | `test-results\ui-v1.3-gpu\gradient-gpu.png` |
| 报告 | `test-results\ui-v1.3-cpu\gradient-cpu.json` | `test-results\ui-v1.3-gpu\gradient-gpu.json` |

逐图复查确认：11 支比色皿**等宽、等高、底边在同一条基线、皿口完整可见**；预览框按图片比例贴合，没有上下空白黑带；排版选项一屏可见，没有内部滚动条；侧栏版本号显示 `v1.3.0`。

同一批次的导出图（网页与桌面逐图一致）见 `test-results\gradient-body\gradient-cuvette.png` 与 `desktop-cuvette.png`（1651 × 505，cell 133 × 400）。

## 5. 本版修复与优化（v1.3.0）

- **梯度对齐基准改为整支比色皿**（`CuvetteBody.cs`）：每支缩放到同一宽度与同一高度，底边落在同一基线；公共高度由最矮一支决定（纵向校正 ≤ 10%），更高的比色皿裁顶，**不再补空白**。
- **自动选图**（`GradientItemFactory.BodyCandidates` / `Measure`）：每个视频在最多 12 张均匀抽样裁剪图里测量皿体，优先使用皿体完整且高宽比最接近批次中位数的一张；实测 11 个视频的皿体高宽比由 2.32–3.84 收敛到 3.23–3.76。
- **选图与测量移出界面线程**并按「路径 + 长度 + 修改时间」缓存，选项改动时界面不再卡顿。
- **梯度页布局重排**：左侧选择批次与浓度，右侧大预览 + 4 列紧凑排版选项；预览框按图片实际比例贴合显示；新增「查看大图」。
- **侧栏版本号改为读取程序集版本**（此前硬编码 `v1.2.0`，与实际版本不一致）。
- 网页端同步：同一整支对齐算法（`app/services/gradient_body.py`），梯度预览框改为贴合图片高度（`.fe-stage.hug`）。

## 6. 本版修复的脚本问题（此前脚本从未运行过）

- `@(a -eq b, c -eq d) -notcontains $false` 被 PowerShell 解析为单个表达式，导致哈希校验误报；改为逐项比较后 `-and`。
- `$pid` 是只读自动变量，改名 `$processId`。
- 通过类型变量访问静态属性（`$auto.ProcessIdProperty`）返回空，改为 `[Type]::Property` 与 `::new(...)`。
- 截图由 `CopyFromScreen` 改为 `PrintWindow`（锁屏下前者只能得到锁屏画面），并在校验前把窗口置前。
- 启动验证由“任意窗口句柄”改为“按标题定位主窗口”，避免输入法状态窗口干扰。

## 7. 验证边界

- 未在第二台物理 Windows 电脑上实测。
- GPU 版依赖 Windows 自带 DirectML（Windows 10 1903+ / Windows 11）；包内未附带 `DirectML.dll`，与测试输出目录的原生组件集合一致（`onnxruntime.dll` 为 DirectML 构建）。
- 五页 UI 自动化不覆盖系统文件选择器等原生对话框，也不覆盖暂停/取消按钮的端到端点击；核心取消与续做逻辑由测试覆盖。
- GPU 只加速 YOLO 推理；解码、编码与磁盘写入仍占明显耗时。
- 网页端本轮只改了梯度预览框的 CSS（贴合图片高度），未在浏览器中重新截图；网页梯度图本身由真实批次渲染图与 531 项测试验证。
- 开发机屏幕为 1920×1080 @ 150% 缩放，窗口实际为 1180×760 逻辑像素（最小尺寸），本轮布局在该尺寸下验收；更大窗口下预览会等比放大。
