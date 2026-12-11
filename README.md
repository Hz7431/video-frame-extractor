# 视频帧提取器 (Video Frame Extractor)

一个功能强大、设计精美的视频帧提取工具，专为图像识别训练数据准备而设计。**支持一次选择多个视频批量处理**：每个视频自动提取 **N 张内容一致、清晰可用** 的图片，服务器自动排队、逐任务交付独立 ZIP，自带历史记录管理。响应式界面兼容桌面 / 平板 / 手机，可作为子模块轻松嵌入已有 Flask 系统。

> **v2.0**：多用户与数据隔离 · 邀请码注册 · 弹性存储配额与磁盘保护 · 批量视频压缩 · 阿里云一键部署（见 [deploy/README.md](deploy/README.md)）。
>
> **CuvetteStudio 离线桌面版**：另提供 C# / WPF 的 Windows x64 自包含 CPU 与 DirectML GPU 版本，无账户、无管理员权限要求。源码、构建脚本和测试位于 [`desktop/`](desktop/README.md)；界面指南见 [`desktop/docs/desktop-user-guide.md`](desktop/docs/desktop-user-guide.md)，算法细节见 [`desktop/docs/desktop-algorithm.md`](desktop/docs/desktop-algorithm.md)。

## ✨ 主要功能

### 1. 智能自校准选帧（三模式自适应）

针对 **比色皿、培养皿、比色卡** 等实验室拍摄场景，即使拍摄过程中有手入镜、镜头晃动、对焦过程，最终输出的帧都是清晰、稳定、内容一致的目标对象。算法自动识别三种常见拍法：



| 拍法     | 表现           | 处理策略                            |
| ------ | ------------ | ------------------------------- |
| 逐个停留   | 每个样品停留 1-2 秒 | 检出**稳定段**，段内按时间均匀分配名额（同一样品保留多张） |
| 固定机位取放 | 画面持续静止、样品进出  | 同上，稳定段内自校准去遮挡帧                  |
| 缓慢横移扫拍 | 全程缓慢移动、无静止   | **扫拍模式**，按时间窗选 "运动最小 + 最清晰" 瞬间  |

**自校准一致性门**：段内以 medoid 帧为模板，门限由该视频数据自动标定（中位数 − k・MAD），无需手工调参；全局用灰度直方图 + 边缘密度做 "场景族" 弱门，只剔除黑屏 / 地面 / 人脸等非样品画面。稳定段检测同时参考灰度结构与饱和像素色相，**同机位溶液变色也会切开稳定段**（变色瞬间不入选）。**同一段停留内的多张近似帧全部保留**—— 它们是同一样品的多张训练照片；只按源帧号去重，不做视觉近重复坍缩。模糊 / 抖动 / 过渡帧不计入，因此当清晰稳定帧总数少于请求数时，按实际数量交付并明确告知（结果页、历史详情、metadata 三处标注目标数与实际数）。

### 2. 用户体验



* 🧪 **YOLO 自动裁剪目标区域（可选）**：**内置默认模型为用户训练的&#x20;**`item`**&#x20;单类模型**（YOLOv8s，ONNX Runtime 推理：**有显卡自动 GPU 加速、无显卡自动 INT8 量化**，见下方「加速引擎」）；同时支持**多类别 + 多目标（一帧多个）+ 每帧最优 / 全部两种模式 + 置信度 / 外扩边距可调 + 可选多角度增强识别**，默认每帧仅做一次正向推理（快速），勾选「多角度增强」后对侧向 / 远距离目标做旋转 × 多尺度 TTA（更稳、较慢）；裁剪图按类别存入 ZIP 的 `crops/<类别>/` 子文件夹（可在批量导出时改为平铺），可直接作为训练图片；可另生成 `annotated/` 标注预览图；识别不到的帧保留原图并在结果与 metadata 中明确列出，绝不丢图；结果页提供**裁剪效果统计**（检出率 / 总数 / 平均置信度 / 各类别计数 / 裁剪尺寸）与**裁剪图画廊**

* 🎯 **在线识别（/detect，支持多图批量）**：一次拖入 / 选中 **多张图片**（也支持 <kbd>Ctrl</kbd>+<kbd>V</kbd> 粘贴截图，单任务上限 300 张），逐张推理并**实时刷新进度与每张图的状态**；每张图产出**标注预览图**（框画在原图上）+ **裁剪图**，页面提供：
  * **统计看板**：图片数 / 有检出 / 未检出 / 目标总数 / 裁剪数 / 平均置信度 + **各类别裁剪数量条形图**
  * **图片卡片**：原图与标注图并排预览、单张耗时、检测明细表（类别 / 置信度 / 坐标 / 尺寸）
  * **便捷筛选**：全部 / 有检出 / 未检出 / 失败 四档筛选，按上传顺序 / 裁剪数 / 平均置信度 / 文件名排序，**显示置信度下限滑块**（只影响浏览，不改动已保存的结果）
  * **大图预览**：任意标注图 / 裁剪图点开即可 **缩放 / 旋转 / 拖动 / 左右切换 / 下载**（键盘 ← → + - 0 R Esc）
  * **打包下载**：全部或"仅当前筛选结果"，文件夹组织可选 **按类别 / 按图片 / 平铺**，可选附带标注预览图与 **YOLO 标签 txt**
  * **一键复制 YOLO 标签**（单张或全部）与 **导出检测明细 CSV**
  * 每张图识别完**立即写入历史记录**，中途停止 / 关页面 / 断电都不丢已完成的图片

* 🔢 **分页与视图（默认 3 行 × 5 列 = 每页 15 张）**：结果区支持 **简要平铺（默认）/ 详细平铺 / 列表** 三种视图；分页条**常驻在结果工具条下方**，提供「每页 5/10/15/20/30/50/100 张」「每行 2/3/4/5/6/8 张」「上一页 / 下一页」「填页码直接跳转」，并支持 <kbd>PgUp</kbd>/<kbd>PgDn</kbd> 翻页。**所有分页与视图偏好都会记在本机浏览器里，下次打开仍是你的设置**；分页条本身不会被隐藏，因此「每页 / 每行」这些设置项不会因为页数变化而消失。首页的「帧预览 / 裁剪图预览」弹窗、历史记录页、浓度梯度面板的可选裁剪图同样都带独立分页（默认每页 24 / 12 / 48），几百张图也不会堆成一条长列表

* ⚡ **只重跑未检出 / 失败**：批量调参时，不必把整批图片重新算一遍 —— 结果工具条上的「重跑未检出/失败」只把**未检出和识别失败**的图片重新送进推理（已成功检出的保留原结果），快捷键 <kbd>Shift</kbd>+<kbd>Enter</kbd>

* 🔖 **参数预设**：把常用的「模型 + 置信度 + IoU + 外扩边距 + 增强 + 旋转方向」组合存成预设，一键套用 / 删除，最多 12 组，保存在本机浏览器（`fe.detect.presets.v1`），不写服务器

* 📄 **浓度对照 CSV**：在浓度梯度面板里把「浓度 ↔ 裁剪图文件名 ↔ 置信度 ↔ 来源图片 ↔ 旋转方向」导出为 UTF-8 CSV（带 BOM，Excel 直接打开不乱码），可直接当作浓度-图像数据集的索引表，配合下游浓度预测流程

* 🖼️ **统一大图预览**：帧 / 裁剪图 / 梯度图统一走灯箱（缩放 / 旋转 / 拖动 / 左右切换 / 下载），不再依赖浏览器新开标签页

* 🚫 **不再刷 404**：站点图标改为内联 SVG（并补了 `/favicon.ico` 兜底路由），控制台不会再出现 `Failed to load resource: 404` 噪音

* 🧠 **模型库（/models）**：网页上传自己的 YOLO 权重，`.onnx`**&#x20;直接用、**`.pt`**&#x20;上传后由内置 CPU 版 ultralytics/torch 自动转换并自动识别类别名**（无需开发机、无需联网），自动探测输出布局 / 类别数 / 输入尺寸，可设默认、可删除，**无需重新打包 exe 即可换模型**

* 🔁 **重新识别并导出**：对已完成任务的已提取帧更换模型 / 类别 / 模式后**重新在线识别**并导出新的裁剪 ZIP（可选多角度增强），不必重新处理视频

* 🎞️ **多视频批量处理**：文件选择框可一次勾选多个视频（或拖入多个），列出文件清单后一键批量提交

* 📤 **顺序上传 + 自动排队**：视频依次上传，每个上传后立即入队，逐行显示上传 / 处理进度，可单独取消某个视频

* 📊 **批量结果总览**：结束后汇总成功 / 失败 / 取消数量与总帧数；**一键下载全部**为一个合并 ZIP（含原始帧与裁剪图；可切换「图片平铺 / 按视频分子文件夹」与「裁剪图按 `crops/类别/` 分文件夹 / 平铺到 `crops/`」），也可对每个视频单独查看帧画廊、下载独立 ZIP；单个视频损坏不影响整批

* 🎨 **美观界面**：现代化设计，响应式布局，完美适配手机 / 平板 / 桌面

* 💬 **参数提示气泡**：所有页面的每个参数旁都有 `?` 图标，**鼠标悬停 / 键盘聚焦 / 移动端点击**即显示"这个参数是什么意思、怎么调、推荐取值"，新手不用查文档也能上手

* 📖 **使用指南（/help）**：内置完整说明页 —— 功能总览、**三步快速入门**、**参数详解表**（识别模型 / 置信度 / IoU / 外扩边距 / 多角度增强 / 帧数 / 模型库参数）、典型使用场景、输出文件与目录说明、**常见问题 FAQ**、运行环境与性能

* 🔌 **完全离线可用**：界面样式与图标资源（Tailwind / Font Awesome）已内置到 `app/static/vendor/`，**断网也能正常打开页面**（本地资源缺失时才回退 CDN）

* 📤 **真实上传进度**：XHR 上传进度条（手机大文件友好）

* 📊 **实时进度 + ETA**：阶段化进度（分析→筛选→导出→打包）与预计剩余时间

* 🔄 **刷新自动恢复**：页面刷新后自动回到批量处理中 / 结果页

* 🖼️ **即时预览**：处理完成后在线浏览所有提取的帧（画廊 / 大图）

* 📦 **一键下载**：所有图片打包为 ZIP（含元数据 metadata.json）

* 🔔 **Toast 通知**：操作反馈清晰直观

* 📱 **拖拽上传**：支持拖拽，移动端支持拍照 / 选择视频

### 3. 历史记录

**两个标签页**：`视频提取任务` 与 `在线识别记录`（`/history#detect` 直达第二个）。

视频提取任务：

* 自动保存所有处理任务（含**失败任务**：显示失败原因、仅可删除，可追溯）

* **筛选与分页**：关键词（文件名 / 备注 / 任务 ID）、状态、日期范围筛选，分页浏览

* **汇总统计条**：任务总数 / 成功 / 失败 / 累计帧数 / 累计大小

* 缩略图预览、状态徽章（完成 / 失败 / 已取消）、**裁剪统计与裁剪图画廊**

* **备注编辑**：给任务加备注（≤500 字），方便管理与检索

* **批量操作**：勾选多任务一键批量删除

* **CSV 导出**：任务清单 CSV 与裁剪统计 CSV（带当前筛选条件）

* 一键下载 ZIP、帧画廊查看、一键删除（同时清理所有相关文件）、**重新识别并导出**（复用已完成任务的帧，换模型 / 类别 / 模式重新裁剪导出）

在线识别记录：

* 每次「在线识别」会话自动落盘为一条记录（`data/detect_jobs/<job_id>/`），**关闭软件 / 重启服务后依然存在**；服务重启时未收尾的任务会标记为「已中断」并保留已完成的图片

* 缩略图、状态徽章（全部成功 / 部分成功 / 失败 / 已中断）、模型与**本次使用的参数**（conf / IoU / 外扩边距 / 增强）、图片数与文件名

* **行内备注自动保存**、关键词 / 状态 / 日期筛选、分页、**批量删除**

* **查看结果**：一键跳回 `/detect?job=<id>`，用完整的结果界面回看（大图预览、按置信度筛选、重新打包下载）

* **一键下载 ZIP**（按类别组织）、**导出识别记录 CSV**

### 4. 健壮性 & 性能



* ✅ **事务性文件操作**：任何失败 / 取消 → 帧、视频、上传文件全部回滚清空，不残留脏数据

* ✅ **任务可取消**：排队中 / 处理中均可取消，无残留

* ✅ **启动恢复（reaper）**：服务重启时自动把中断的任务标记为失败并清理半成品与孤儿文件，杜绝 "后台有数据、页面不显示"

* ✅ **原子写入**：任务状态文件先写临时文件再原子重命名

* ✅ **并发排队**：默认最多 3 个任务并行，其余排队并显示等待提示（批量提交的视频自动依次执行）

* ✅ **高效采样**：自适应密度抽帧（内存占用封顶几十 MB）、grab 跳帧、到达最后目标帧即停

* ✅ **手机视频旋转纠正**：自动读取旋转元数据（best-effort，不支持时不报错）

* ✅ **后台线程处理**：上传后立即返回 202，不阻塞 HTTP 请求

* ⚡ **推理性能优化（裁剪 / 识别）**：


  * **双引擎自动选择（DirectML + INT8 混合）**：有显卡（NVIDIA / AMD / Intel 核显，DirectML 统一覆盖）走 GPU，无显卡自动回退 CPU INT8 量化；启动时控制台与页面顶部横幅提示检测到的显卡型号与预计倍率（本机实测 GPU 比纯 CPU 快约 7\~8 倍、CPU INT8 比旧版快约 3.8 倍）

  * 视频裁剪与在线识别**默认只做 1 次正向视角推理**；需要识别侧向 / 远距离目标时再勾选「多角度增强」（4 个旋转 × 5 个尺度的 TTA，约 20 倍耗时但更稳）。30 帧裁剪端到端由约 81 秒降至约 7 秒（约 11 倍）

  * 检测后处理（约 8400 个锚点）整体 NumPy 向量化，单视角后处理由约 17ms 降至约 0.2ms；预处理改用单次 `blobFromImage`

  * 模型按 model\_id 全局缓存复用：切换置信度 / 重复请求不再重新加载 12MB 网络，也不再向系统临时目录堆积模型副本（进程退出时自动清理）

  * 裁剪在抽帧同时对**内存帧**直接进行，省去每帧一次 JPEG 落盘再读回解码；缩略图同样复用内存帧

  * 打包 ZIP 时对已是压缩格式的 JPEG 直接 STORED（仅 metadata.json 用 DEFLATE），打包提速约 15 倍，真实照片体积几乎不变

  * 采样阶段的色调直方图改在 320px 降采样图上计算，避免全分辨率 HSV 转换

### 5. 多用户、配额与批量压缩

* 👥 **简单用户模块**：邀请码注册，**第一个注册的账号自动成为管理员**；管理员可创建 / 停用账号、重置密码、调整弹性配额、删除用户（连同其数据）；「账户」页可改密码、查看用量与服务器剩余空间。
* 🔐 **数据隔离**：视频任务、在线识别记录、压缩任务、模型与备份均按 `user_id` 归属；跨用户访问一律返回 404；服务重启后自动把旧的本地记录迁移给首个账号。
* 📊 **弹性配额与磁盘保护**：新账号默认**不限额**，按需使用服务器空间；`DISK_RESERVE_MB`（默认 5GB）是唯一硬保护，低于保留线时返回 507。管理员可随时给个别账号设上限，或一键全部恢复不限额；任务完成后可按 `KEEP_SOURCE_VIDEO=0` 删除源视频。
* 🗜️ **批量视频压缩（/compress）**：一次最多 20 个视频，四档预设（640p / 1280p / 1920p / 仅压缩），服务器端 ffmpeg 逐项显示进度、可取消；支持单个下载、ZIP 打包，以及**直接“去提取帧”**免重新上传；结果默认保留 7 天。
* ⚙️ **上传限制**：单视频上限（服务器示例 300MB）、单图 40MB / 任务 300 张、Nginx 与应用双层限制，超限给出明确提示。

## 🚀 快速开始

### 环境要求



* Python 3.9+

* 核心依赖：`Flask`、`opencv-python-headless`、`numpy`、`onnxruntime-directml`（GPU/CPU 自动推理）；`.pt` 权重转换另需 CPU 版 `torch`/`ultralytics`。完整清单见 `requirements.txt`

### 安装与运行



```
cd video-frame-extractor
pip install -r requirements.txt
python run.py
```

启动后访问: [http://localhost:5000](http://localhost:5000) （历史页：[http://localhost:5000/history](http://localhost:5000/history)）

### 打包为 EXE（免 Python 环境运行）

把工具分发给没有 Python 环境的电脑（实验室同门 / 公共机）时，可打包为 exe：



```
# 1) 一次性准备构建环境（Python 3.9）。
#    requirements-dev.txt 已锁定全部依赖：CPU 版 torch + ultralytics（让 exe
#    直接接收 .pt）、onnxruntime-directml（GPU 加速）、pyinstaller。
#    绝不要用训练用的 CUDA 版 torch，否则 GPU 运行库会让包膨胀到 5GB 以上。
python -m venv .venv_build
.venv_build\Scripts\python -m pip install -r requirements-dev.txt

# 2) 构建（约 2-3 分钟）。先关掉 ultralytics 构建期自动联网升级。
set YOLO_AUTOINSTALL=false
.venv_build\Scripts\python -m PyInstaller --noconfirm --clean VideoFrameExtractor.spec

# 3) 分发给别人时，把 dist 目录打成 zip（自动附带《使用说明.txt》，
#    自动排除运行期生成的 data/ 目录，ZIP_STORED 不压缩以加快打包）。
.venv_build\Scripts\python tools\pack_release_zip.py
```

> `--clean` 会先删除 `dist/VideoFrameExtractor`。如果该目录已被旧版本
> 填满（2000+ 文件），某些安全软件/沙箱会拦截批量删除导致构建中断——
> 此时先手工把旧的 `dist/VideoFrameExtractor` 改名或删掉再跑构建。

产物：`dist/VideoFrameExtractor/` 目录（onedir 模式，约 **720MB**，含 `VideoFrameExtractor.exe`、CPU 版 torch/ultralytics、**onnxruntime-directml 双引擎（DirectML.dll + INT8 模型）** 与全部依赖）。**把整个&#x20;**`VideoFrameExtractor`**&#x20;文件夹拷到目标电脑，双击其中的&#x20;**`VideoFrameExtractor.exe`**&#x20;即可运行，无需安装 Python，也无需联网**：有显卡自动 GPU 加速（N 卡 / A 卡 / Intel 核显，DirectML 为 Windows 自带组件），无显卡自动 CPU INT8；模型库页面直接上传 `.pt` 权重即可自动转换并识别类别名。

> 体积说明：日常推理走 ONNX Runtime（加载 42.6MB FP32 或 14.1MB INT8 模型）；约 720MB 的大头来自内置 CPU 版 torch/ultralytics（用于一次性 
>
> `.pt→.onnx`
>
>  转换）与 onnxruntime-directml。安装包
>
> **不含任何 CUDA/cuDNN 运行库**
>
> （GPU 走 DirectML，不依赖厂商 CUDA），
>
> `.pt→.onnx`
>
>  转换强制在 CPU 上完成（仅一次 trace，约数秒）。
> onedir 模式说明：目录模式比单文件更稳（单文件归档阶段在部分机器上会被实时杀毒扫描拖住导致构建卡死），构建快、误报低，分发时整个文件夹一起拷走即可。若确实需要单个 exe 文件，把 spec 中 
>
> `EXE(...)`
>
> /
>
> `COLLECT(...)`
>
>  改回单文件写法（
>
> `EXE(pyz, a.scripts, a.binaries, a.datas, ...)`
>
> ）即可。

**exe 与&#x20;**`python run.py`**&#x20;的行为差异**（均为桌面工具安全默认值，可用环境变量覆盖）：



| 项              | python run.py | exe（frozen）                               | 覆盖方式                |
| -------------- | ------------- | ----------------------------------------- | ------------------- |
| 监听地址           | 0.0.0.0       | 127.0.0.1（不暴露局域网）                         | `HOST`              |
| DEBUG/reloader | 开             | 关（reloader 无法在 frozen 下重启进程）              | `DEBUG=true`        |
| 端口             | 5000          | 5000 起依次探测 10 个端口，全占用则随机空闲端口（启动横幅会提示实际端口） | `PORT`              |
| 自动开浏览器         | 关             | 启动后自动打开                                   | `OPEN_BROWSER=0` 关闭 |
| 数据目录           | 项目根 `data/`   | **exe 所在目录**旁的 `data/`                    | `DATA_FOLDER`       |

注意事项：



* **不要直接在&#x20;**`dist/`**&#x20;里长期运行 exe**：`dist/` 是构建输出目录，重新打包会被清空，而 `data/`（你的视频与导出帧）就生成在 exe 旁边。请把 `dist/VideoFrameExtractor` 整个文件夹复制到独立工作文件夹（如桌面新建「视频帧提取器」文件夹）后再双击运行；

* 重新打包前请先关闭正在运行的 exe：exe 文件被占用时，PyInstaller 的 `--clean` 会因无法删除旧文件而构建失败；

* **不要把 exe 放进 Program Files 等无写权限目录**，`data/` 需要写权限；放桌面或任意普通文件夹即可；

* Windows Defender / 部分杀软可能对 PyInstaller 程序误报，这是已知现象（未签名程序特征所致）。可信使用场景加白名单即可；

* exe 启动后控制台窗口显示访问地址与数据目录，**关闭窗口或 Ctrl+C 即退出服务**；处理中的任务会被启动恢复机制标记为失败并清理，不留脏数据。

## 🔌 集成到已有 Flask 系统（子模块）

项目提供 **扩展装配点** `init_app`，三行代码即可挂进宿主应用，全部路由自动带上 `url_prefix`：



```
from app.extensions import init_app
from app.config import Settings

settings = Settings.from_overrides({'DATA_FOLDER': '/var/data/frames'})
init_app(your_flask_app, settings, url_prefix='/tools/video-frames')
# 页面:  /tools/video-frames/         历史: /tools/video-frames/history
# API:   /tools/video-frames/api/...
```

前端所有请求经 `apiUrl()` 基于蓝图根路径拼接，子路径挂载无需改动前端代码。

独立运行仍用应用工厂：



```
from app import create_app
app = create_app(config_override={'DATA_FOLDER': '/srv/frames-data'})
```

如需挂在主应用的不同路径下，可配合 `werkzeug.middleware.dispatcher.DispatcherMiddleware`。

## 📁 项目结构



```
video-frame-extractor/
├── app/
│   ├── __init__.py              # 应用工厂 create_app()
│   ├── extensions.py            # 扩展装配点 init_app()/get_extension()（子模块集成入口）
│   ├── config.py                # Settings dataclass：全部配置项 + 算法常量
│   ├── routes/                  # 路由层（全部经 get_extension() 取服务）
│   │   ├── __init__.py          # 蓝图定义
│   │   ├── main.py              # 主页 / 上传 API
│   │   ├── tasks.py             # 任务状态 / 取消 / 下载 / 帧服务 / 裁剪图服务
│   │   ├── history.py           # 历史列表 / 筛选分页 / 备注 / 批量删除 / CSV / 裁剪画廊
│   │   ├── detect.py            # 在线识别 / tool-media / 重新识别导出
│   │   ├── models.py            # 模型库（列表 / 上传 / 默认 / 删除）
│   │   └── accel.py             # 加速引擎信息（GET /api/accel）
│   ├── services/                # 业务逻辑层
│   │   ├── video_processor.py   # 后台处理工作流（并发排队 / 事务回滚 / 裁剪集成）
│   │   ├── frame_selector.py    # 智能选帧算法（SSIM / 稳定段 / 自校准门 / 三模式）
│   │   ├── task_manager.py      # 任务状态机 / 进度 / ETA / 启动恢复 / 查询 / 备注
│   │   ├── cuvette_detector.py  # 通用 YOLO 检测器（cv2.dnn 回退引擎；v8/v9/v11 与 v5 双布局）
│   │   ├── ort_detector.py      # ONNX Runtime 检测器（GPU DirectML / CPU INT8）
│   │   ├── accel.py             # 加速引擎探测 / 显卡枚举 / 基准测速 / 自动选择
│   │   ├── model_registry.py    # 模型库注册 / 探测 / .pt 转换 / 检测器装配
│   │   ├── detect_jobs.py       # 在线识别任务持久化（多图批量 + 历史记录，原子写入）
│   │   ├── detect_export.py     # 识别结果导出（ZIP 三布局 / YOLO 标签 / metadata / CSV）
│   │   ├── crop_stats.py        # 裁剪效果统计（检出率 / 置信度 / 尺寸 / 类别计数）
│   │   └── annotate.py          # 检测框标注绘制
│   ├── utils/                   # 工具层
│   │   ├── exceptions.py        # 自定义异常
│   │   ├── transaction.py       # 事务性文件操作（原子写入 / 回滚）
│   │   └── validation.py        # task_id / 文件名强校验（防路径穿越）
│   ├── static/                  # 前端静态资源
│   │   ├── css/                 # style.css（基础）+ app.css（提示气泡 / 灯箱 / 卡片 / 帮助页）
│   │   ├── js/                  # common.js（Toast / 提示气泡 / 灯箱 / 工具函数）等
│   │   └── vendor/              # 内置 Tailwind 与 Font Awesome（离线可用，缺失才回退 CDN）
│   └── templates/               # Jinja2 模板（base/_macros/index/history/detect/models/help）
├── data/                        # 数据存储（自动创建）
│   ├── uploads/                 # 上传临时文件（成功后清除）
│   ├── videos/                  # 原视频归档（按任务 id 分目录）
│   ├── frames/                  # 提取的帧 + 缩略图（按任务 id 分目录）
│   ├── archives/                # ZIP 压缩包 + 在线识别临时媒体（tool_media/）
│   ├── models/                  # 模型库（上传的权重 + manifest.json）
│   ├── detect_jobs/             # 在线识别历史（每个任务一个文件夹：job.json + 图片 + 裁剪 + 导出缓存）
│   └── tasks/                   # 任务状态 JSON（持久化）
├── requirements.txt
├── requirements-dev.txt
├── tools/                       # 辅助脚本
│   ├── pack_release_zip.py      # 把 dist 目录打成可分发的 zip（自动附《使用说明.txt》，排除 data/）
│   ├── pack_readme.txt          # 打给使用者的《使用说明.txt》原文
│   ├── quantize_int8.py         # ONNX INT8 量化（CPU 引擎用模型）
│   └── dataset_splitter/        # labelImg 标注 → YOLO 数据集划分
├── VideoFrameExtractor.spec       # PyInstaller 打包配置（onedir，含 CPU torch/ultralytics）
├── conftest.py                  # 共享合成视频夹具
├── tests/                       # pytest 测试（335 个用例，含在线识别任务 API 全流程）
├── run.py                       # 启动脚本
└── README.md
```

## 🧠 智能算法说明



1. **采样**：自适应密度抽帧（候选数 = min(总帧数, max(目标, 目标 ×10, 120))，封顶 600，且不低于请求张数），只保留 320px 灰度缩略图与指标，内存占用封顶几十 MB。

2. **帧质量评分**：Laplacian 清晰度 (0.6) + 对比度 (0.25) + 曝光度 (0.15)，min-max 归一化。

3. **稳定段检测**：OpenCV 自实现 SSIM（11×11 窗）计算相邻候选的灰度结构相似度，并与饱和像素色相直方图相关系数取较小值；连续 ≥4 帧超过阈值 (0.82) 判为稳定段，段两端各收 1 帧，保证移动 / 变色过渡帧永不入选。

4. **自校准一致性门（段内严格）**：以 medoid 帧为模板，门限 = max (下限，中位数 − 2×1.4826×MAD)，自动剔除手遮挡 / 晃过 / 对焦糊帧，无需手工调参。

5. **全局弱门（全局宽松）**：灰度直方图 + Canny 边缘密度的稳健 MAD 离群检测，只剔除黑屏 / 地面 / 人脸等非样品画面；多数帧异常时自动失效，不反杀正常帧。

6. **三模式分配**：稳定覆盖比 ≥0.3 → 纯 stable；>0 → mixed（稳定段 + 扫拍补充）；=0 → sweep（时间窗内选 "质量 − 运动惩罚" 最高帧）；大余数法按段长比例分配名额。

7. **足量保留（同一样品多张照片）**：通过上述门控的每个源帧都是可用的训练照片，**同一稳定停留段内的近似帧不再视觉去重**，按时间序回填直到凑满请求数（stable 模式回填池仅限通过一致性门的稳定段成员，过渡帧永不回填）；只对被两条分配路径重复选中的同一源帧号去重。

8. **不足额交付**：当清晰稳定帧总数少于请求数时，按实际能筛选出的数量交付，结果页、历史详情和 ZIP 内 metadata 均标注 "目标 X 张，最多筛选出 N 张"；完全筛不出可用帧才报错。关闭智能模式（均匀抽帧）或视频总帧数不足时，按视频实际帧数均匀交付。

> 📘 更完整的方向校正、选帧分配、TTA 兜底、裁剪转正等算法细节与配置口径，见 [docs/algorithm.md](docs/algorithm.md)。

## 🔒 API 接口



| 方法     | 路径                                                                    | 说明                                                                                                   | 异常行为                                           |
| ------ | --------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------- | ---------------------------------------------- |
| GET    | `/`                                                                   | 上传页面                                                                                                 | 200                                            |
| GET    | `/history`                                                            | 历史记录页面                                                                                               | 200                                            |
| GET    | `/detect`                                                             | 在线识别页面                                                                                               | 200                                            |
| GET    | `/models`                                                             | 模型库页面                                                                                                | 200                                            |
| GET    | `/help`                                                               | 使用指南页（功能 / 参数 / 入门 / FAQ，模板里的上限与默认值由服务端注入）                                                             | 200                                            |
| GET    | `/api/accel`                                                          | 加速引擎信息（引擎 / 显卡型号 / 倍率 / 横幅文案）                                                                        | 200                                            |
| POST   | `/api/upload`                                                         | 上传视频开始处理                                                                                             | 400 格式不支持 / 无文件；413 超过 500MB；202 成功返回 task\_id |
| GET    | `/api/task/<id>`                                                      | 任务状态 / 进度（轮询）                                                                                        | 404 不存在；400 非法 id                              |
| POST   | `/api/task/<id>/cancel`                                               | 取消任务                                                                                                 | 200 已请求 / 已结束                                  |
| GET    | `/api/task/<id>/download`                                             | 下载 ZIP                                                                                               | 404 未完成 / 不存在                                  |
| GET    | `/api/task/<id>/frames`                                               | 列出所有帧信息                                                                                              | 404 未完成 / 不存在                                  |
| GET    | `/api/task/<id>/frame/<file>`                                         | 获取单张图片                                                                                               | 404 非法文件名 / 不存在                                |
| GET    | `/api/task/<id>/crop-file/<file>`                                     | 获取裁剪图（支持 `类别/文件名` 路径）                                                                                | 404 非法路径 / 不存在                                 |
| GET    | `/api/task/<id>/thumbnail`                                            | 获取缩略图                                                                                                | 404 未完成 / 不存在                                  |
| GET    | `/api/task/<id>/details`                                              | 任务完整详情                                                                                               | 404/400                                        |
| GET    | `/api/task/<id>/crops`                                                | 裁剪画廊数据（文件列表 / 统计 / 类别）                                                                               | 409 未完成                                        |
| PATCH  | `/api/task/<id>`                                                      | 修改任务备注（`{"note": "..."}`，≤500 字）                                                                     | 404/400                                        |
| POST   | `/api/tasks/batch-delete`                                             | 批量删除任务（`{"ids": [...]}`，≤200）                                                                        | 400 空列表                                        |
| GET    | `/api/history?q=&status=&date_from=&date_to=&limit=&offset=`          | 历史列表（筛选 / 分页 + 汇总统计）                                                                                 | 200                                            |
| GET    | `/api/history/export-csv`                                             | 导出任务清单 CSV（带当前筛选）                                                                                    | 200                                            |
| GET    | `/api/history/crop-stats-csv`                                         | 导出裁剪统计 CSV（带当前筛选）                                                                                    | 200                                            |
| GET    | `/api/batch/download?task_ids=<id>,<id>&flat=0\|1&crop_classify=0\|1` | 一键下载多个已完成任务的合并 ZIP（含裁剪图；flat=0 按视频分子文件夹，flat=1 平铺；crop\_classify=1 裁剪图在 `crops/类别/`，=0 平铺到 `crops/`） | 400 无 / 非法 id；404 任务不存在；409 含未完成任务             |
| POST   | `/api/batch/pack`                                                     | 批量打包（异步，进度轮询；参数同 download）                                                                           | 400/404/409                                    |
| GET    | `/api/detect/options`                                                 | 在线识别页需要的模型列表、默认参数与服务端上限                                                                              | 200                                            |
| POST   | `/api/detect/jobs`                                                    | **新建识别任务**（`model_id/conf/iou/margin/enhance/min_conf/max_det/note`）                                    | 400 模型不可用；201 返回 `job_id` 与 `media_prefix`    |
| POST   | `/api/detect/jobs/<id>/images`                                        | **上传并识别一张图片**（`image`）；识别完立即落盘                                                                    | 404 任务不存在；400 无图 / 无法解析 / 超出张数上限；413 超出单图大小 |
| POST   | `/api/detect/jobs/<id>/finalize`                                      | 结束任务、结算状态与汇总统计                                                                                        | 404 不存在                                       |
| GET    | `/api/detect/jobs?q=&status=&date_from=&date_to=&limit=&offset=`      | **在线识别历史列表**（筛选 / 分页 + 汇总统计）                                                                            | 200                                            |
| GET    | `/api/detect/jobs/export-csv`                                          | 导出识别记录 CSV（带当前筛选）                                                                                      | 200                                            |
| GET    | `/api/detect/jobs/<id>`                                               | 任务完整详情（逐图检测框 / 裁剪清单 / 统计）                                                                              | 404/400                                        |
| PATCH  | `/api/detect/jobs/<id>`                                               | 修改备注（`{"note": "..."}`，≤500 字）                                                                        | 404/400                                        |
| DELETE | `/api/detect/jobs/<id>`                                               | 删除任务及其全部图片、裁剪图与导出缓存                                                                                     | 200                                            |
| POST   | `/api/detect/jobs/batch-delete`                                       | 批量删除识别记录（`{"ids": [...]}`，≤200）                                                                      | 400 空列表                                        |
| GET    | `/api/detect/jobs/<id>/download?layout=class\|image\|flat&annotated=0\|1&labels=0\|1&indices=1,3` | 打包下载 ZIP：文件夹组织方式 / 是否带标注预览 / 是否带 YOLO 标签 / 只下载指定序号的图片（结果缓存在任务目录内）                                          | 404 任务或子集不存在；409 无图片                          |
| GET    | `/api/detect/jobs/<id>/images/<n>/download`                           | 下载单张图的 ZIP（原图 + 标注 + 裁剪 + YOLO 标签）                                                                     | 404 图片不存在                                      |
| GET    | `/api/detect/jobs/<id>/detections.csv`                                | 导出检测明细 CSV（每行一个框）                                                                                      | 404 不存在                                        |
| GET    | `/api/detect/jobs/<id>/media/<path>`                                  | 任务内媒体（原图 / 标注图 / 缩略图 / 裁剪图）                                                                          | 404/400                                        |
| POST   | `/api/detect`                                                         | 一次性在线识别单张图片（`image` + `model_id/conf/iou/margin`），媒体走 4 小时 TTL 的 `tool_media/`；新页面已改用上面持久化的任务接口            | 400 无图 / 无法解析 / 模型不可用                          |
| GET    | `/api/tool-media/<id>/<file>`                                         | 在线识别 / 重识别产出的标注图与裁剪图（4 小时 TTL 自动清理）                                                                  | 404/400                                        |
| POST   | `/api/task/<id>/reprocess-crop`                                       | 对已完成任务重新识别并导出裁剪 ZIP（`model_id/classes/mode/margin/conf/annotate/enhance/max_frames`）                 | 409 未完成；400 非法类别 / 模式                          |
| GET    | `/api/task/<id>/reprocess-crop/<run>/file`                            | 下载重识别产出的 ZIP                                                                                         | 410 已过期                                        |
| GET    | `/api/models`                                                         | 模型列表（含默认标记）                                                                                          | 200                                            |
| POST   | `/api/models/upload`                                                  | 上传模型（`model` + `name/class_names/imgsz`）                                                             | 400 格式 / 类别名不符                                 |
| POST   | `/api/models/<id>/default`                                            | 设为默认模型                                                                                               | 404 未知模型                                       |
| DELETE | `/api/models/<id>`                                                    | 删除自定义模型                                                                                              | 400 内置模型；404 未知                                |
| DELETE | `/api/task/<id>`                                                      | 删除任务及相关文件（幂等）                                                                                        | 200                                            |

### 上传参数



| 字段                | 类型    | 必填 | 说明                                                     |
| ----------------- | ----- | -- | ------------------------------------------------------ |
| `video`           | File  | 是  | 视频文件（mp4/avi/mov/mkv/webm/flv/wmv，≤500MB）              |
| `frame_count`     | int   | 否  | 提取帧数，默认 20，范围 1-500                                    |
| `smart_selection` | bool  | 否  | 智能筛选，默认 true                                           |
| `crop_cuvette`    | bool  | 否  | 开启 YOLO 裁剪，默认 false；开启但服务器无模型文件时返回 400                 |
| `model_id`        | str   | 否  | 使用的模型（模型库 ID，默认取默认模型）；仅 `crop_cuvette=true` 时生效        |
| `crop_classes`    | str   | 否  | 识别类别（逗号分隔，如 `Cuvette,Solution`），须在所选模型类别内；默认该模型第 1 类   |
| `crop_mode`       | str   | 否  | `single`（每帧最优目标，默认）或 `multi`（全部目标，一帧多个写 `_t2/_t3` 后缀）  |
| `crop_margin`     | float | 否  | 裁剪框外扩比例，**默认 0（严格按模型框裁剪，不留额外边距）**，范围 0-0.5           |
| `crop_conf`       | float | 否  | 置信度阈值，默认 0.35，范围 0.05-0.95                             |
| `annotate`        | bool  | 否  | 是否生成标注预览图（ZIP 内 `annotated/` 文件夹），默认 false             |
| `enhance`         | bool  | 否  | 多角度增强（旋转 × 多尺度 TTA），默认 false；侧向 / 远距离目标检不出时开启，约 20 倍耗时 |

> 旧参数 
>
> `crop_class`
>
> （单类别）仍兼容：等价于 
>
> `crop_classes=<类别>`
>
> 。

### 任务状态

`pending`（排队中）→ `processing` → `analyzing` → `extracting` → `packaging` → `completed`；任意阶段可 `cancelled`；异常 → `failed`（含失败原因）；服务重启中断 → `failed`（"服务重启导致任务中断，请重新上传视频"）。

## 🧪 检测模型与加速引擎（YOLO 裁剪）

内置模型为用户训练的 **YOLOv8s**（`weights/best.pt`，单类别 `{0: 'item'}`，约 11.1M 参数 / 28.4 GFLOPs），已导出为两份：



| 模型   | 路径                                    | 大小     | 用途               |
| ---- | ------------------------------------- | ------ | ---------------- |
| FP32 | `app/models/item.onnx`（opset 13）      | 42.6MB | GPU 路径（DirectML） |
| INT8 | `app/models/item_int8.onnx`（QDQ 混合量化） | 14.1MB | CPU 路径（无显卡）      |

推理走 **ONNX Runtime**：



* **有显卡**：DirectML 执行提供商（`DmlExecutionProvider`），统一覆盖 NVIDIA / AMD / Intel 核显，无需安装 CUDA/cuDNN；

* **无显卡**：自动加载 INT8 混合量化模型 + CPU 多线程。INT8 只量化 backbone/neck 与 head 的 3×3 卷积，最终分类 / 回归 logits 卷积与 DFL 保持 FP32（否则类别置信度崩塌、全漏检）。实测 8 张真实图，INT8 与 FP32 检测框 IoU 均值 0.993、置信度差约 0.001。

单帧延迟（640×640，开发机实测）：旧版 cv2.dnn 0.366s → ORT FP32 CPU 0.199s → ORT INT8 CPU 0.093s（**比旧版快约 3.9 倍**）→ ORT DML GPU 0.022s（**比纯 CPU 快约 8 倍、比旧版快约 16 倍**）。

> 兼容性：若环境未安装 ONNX Runtime，检测会自动回退 OpenCV DNN（
>
> `cv2.dnn`
>
> ），功能不缺失（仅无加速）。
> 为了让 exe 也能直接接收 
>
> `.pt`
>
>  训练权重，安装包额外内置了 CPU 版 torch/ultralytics，仅用于上传时的一次性 
>
> `.pt→.onnx`
>
>  转换，不参与日常推理。



| 换模型的方式                                              | 适用场景              | 是否需要重新打包 exe |
| --------------------------------------------------- | ----------------- | ------------ |
| **网页「模型库」上传**（.onnx 或 .pt）                          | 随时换模型 / 多模型并存，设默认 | 否            |
| 设环境变量 `CUVETTE_MODEL=D:\path\to\新模型.onnx`           | 临时换模型测试           | 否            |
| 直接用 `python run.py` 开发时替换 `app/models/cuvette.onnx` | 开发调试              | 否            |
| 重训后替换 `app/models/cuvette.onnx` 再重新打包               | 分发给同事 / 其他机器      | 是            |

模型库上传的 `.onnx` 支持 **YOLOv8/v9/v11**（输出 `1×(4+类别数)×N`）与 **YOLOv5**（`1×N×(5+类别数)`）两种导出布局，上传时自动探测类别数 / 输入尺寸并做单次前向验证。

`.pt`**&#x20;权重可直接上传**：exe 内置 CPU 版 ultralytics/torch，会在上传时自动把 `.pt` 导出为 ONNX（opset 12，CPU 上数秒，无需开发机、无需联网），并**自动读取权重里的类别名**（`model.names`），无需手动填写；如在表单里手动填写类别名则以手动为准。导出失败（权重损坏 / 非 YOLO 检测模型）时会给出明确错误，原始文件不入库。开发机若要手动预转换，命令如下：



```
python -c "from ultralytics import YOLO; YOLO(r'path\to\best.pt').export(format='onnx', imgsz=640, opset=12, simplify=True, device='cpu')"
# 把导出的 best.onnx 复制为 app/models/cuvette.onnx
```

**注意事项**



* **多角度自动检测**：训练集里的比色皿一律竖直，而实拍视频常把它横置 —— 横置时置信度会掉到 0.12 左右（几乎必然漏检）。检测器因此会对每个视角（原图 / 90° / 180° / 270°）各推理一次，取最高分，并把框坐标**映射回原图**，因此**裁剪图保持你原始的拍摄朝向**（不会把图转过来）。实测同一批 20 帧实拍视频，检出率从 0% 提升到 100%（置信度 0.82\~0.87）。代价是单帧推理耗时约为原来的 4 倍；

* 检出率取决于阈值 `crop_conf_threshold`（默认 0.35）。实测手机实拍视频里大量帧的置信度在 0.26\~0.48 之间，若发现漏检多可降到 0.25，误检多则升到 0.5；

* 拍到画面边缘、被手遮挡或严重侧视的比色皿容易漏检 —— 这类帧会保留原图并在结果页与 metadata 中列出，不会静默丢图；

* 裁剪图**默认不额外外扩**（`crop_margin = 0`，裁出的图就是模型认定的目标框），想多留一点皿壁边缘把 `crop_margin` 调到 `0.05` 即可；小于 `crop_min_side`（32px）的检出框视为误检丢弃；

* 模型加载耗时约 1 秒（12MB 文件复制 + 网络初始化），只在首次启用裁剪时发生，之后进程内复用；并发任务共用一把锁，串行推理。

## 📦 下载内容

ZIP 内含按时间顺序命名的图片 + `metadata.json`。开启裁剪时额外含 `crops/<类别>/` 子文件夹（裁剪图与原图同名；同一帧多个同类目标自动追加 `_t2/_t3` 后缀；未检出目标区域的帧不进入 `crops/`，其原图仍保留在根目录），开启标注时含 `annotated/` 预览图；`metadata.json` 的 `crop` 字段记录模型、类别、模式、margin、**裁剪统计（检出率 / 总数 / 平均置信度 / 各类别计数）**、裁剪图列表与未检出帧的源帧号：



```
frames_xxxxxxxx.zip
├── cuvette-01_00s0012f_001.jpg       # 原图（智能筛选后的完整画面）
├── ...
├── crops/
│   └── Cuvette/
│       ├── cuvette-01_00s0012f_001.jpg   # 裁剪出的比色皿区域，可直接作为训练图片
│       └── ...
├── annotated/                          # （可选）带检测框的标注预览图
│   └── cuvette-01_00s0012f_001.jpg
└── metadata.json
```

**图片命名规则（纯英文 / ASCII）**：`<视频名前缀>_<秒数>s<源视频帧号>f_<序号>.jpg`。例如视频 `cuvette-01.mp4` 的第 7 张导出图位于第 83 秒、对应源视频第 2490 帧，导出为 `cuvette-01_083s2490f_007.jpg`。



* **视频名前缀**：上传视频的文件名（去扩展名），自动把 Windows 非法字符（`\ / : * ? " < > |`）与空白替换为下划线，并**剔除所有非 ASCII 字符（含中文）**，最长 60 字符；纯中文视频名清洗后为空时回退为 `video_<任务ID前8位>`（如 `video_a1b2c3d4_00s0012f_001.jpg`），保证纯英文且跨任务不重名（训练数据建议源视频直接用英文 / 数字命名）；

* **秒数 + 源视频帧号**：该帧在视频中的整数秒位置（后缀 `s`）与在原视频中的帧号（后缀 `f`，同一秒内多帧也不重名），按本视频时长 / 总帧数自适应补零；

* **序号**：3 位零填充（`001` 起），**严格按时间顺序编号**；配合补零，文件名字典序即时间顺序，可直接用于时序模型训练；

* ZIP 内文件按时间顺序写入，`metadata.json` 中 `frame_files` / `frame_timestamps` / `frame_source_frames` 三个平行数组同样按时间顺序排列；其中记录的源视频名仍保留原始中文文件名，不受文件名英文化影响。

选择视频后，页面会在浏览器本地读取视频时长并提示（如 "视频时长约 0:08，可设置 1-500 张"）。**帧数可在 1-500 之间自由设置，不按时长限死**：系统会尽量保留全部清晰、稳定的画面（同一段停留会保留多张近似照片，适合训练数据扩样）；若视频中合格的清晰稳定帧少于请求数量（例如请求 100 张但只有 80 张合格），则按实际数量（80 张）生成，并在结果页、历史详情和 metadata 中明确标注目标数与实际数，绝不用模糊 / 过渡帧凑数。

### 批量一键下载的目录结构

批量结果页的 "一键下载全部" 把多个已完成任务打包为**一个 ZIP，每个源视频一个子文件夹**，兼顾一次下载与分组管理（子文件夹名即样品标签，可直接作为分类目录）：



```
frames_batch_20261010_164636.zip
├── 6/
│   ├── 6_00s0009f_001.jpg
│   ├── ...
│   └── metadata.json          # 该视频的帧数/时间戳/警告等
├── 6_5/
│   ├── 6_5_00s0009f_001.jpg   # 文件名内部的点转为下划线，6 与 6.5 永不混淆
│   ├── ...
│   └── metadata.json
└── batch_summary.json         # 整批任务清单（任务 id / 源视频 / 子文件夹 / 帧数 / 警告）
```

同名视频的子文件夹自动追加任务 ID 前 8 位以避免覆盖；每个视频仍保留单独下载 ZIP 的入口。

## ⚙️ 配置项



| 配置字段                                                         | 默认值                          | 说明                                                                                  |
| ------------------------------------------------------------ | ---------------------------- | ----------------------------------------------------------------------------------- |
| `data_folder`                                                | `./data`                     | 数据根目录（环境变量 `DATA_FOLDER`）                                                           |
| `secret_key`                                                 | dev...                       | Flask secret（环境变量 `SECRET_KEY`）                                                     |
| `max_content_length`                                         | 500MB                        | 上传上限                                                                                |
| `allowed_extensions`                                         | mp4/avi/mov/mkv/webm/flv/wmv | 允许的格式                                                                               |
| `default_frame_count` / `min_frames` / `max_frames`          | 20 / 1 / 500                 | 提取帧数范围                                                                              |
| `frame_quality` / `thumbnail_width`                          | 95 / 320                     | JPEG 质量 / 缩略图宽度                                                                     |
| `blur_floor`                                                 | 40.0                         | 清晰度下限（模糊剔除）                                                                         |
| `stability_threshold`                                        | 0.82                         | 稳定段 SSIM 阈值                                                                         |
| `stable_window`                                              | 4                            | 稳定段最少连续帧数                                                                           |
| `candidate_floor` / `candidate_multiplier` / `candidate_cap` | 120 / 10 / 600               | 采样密度参数                                                                              |
| `stable_coverage_ratio`                                      | 0.30                         | 稳定覆盖比分流阈值                                                                           |
| `motion_penalty`                                             | 0.35                         | 扫拍模式运动惩罚权重                                                                          |
| `cuvette_model_path`                                         | `app/models/item.onnx`       | 内置 YOLO FP32 模型（GPU 用）；同目录 `item_int8.onnx` 为 CPU 用；环境变量 `CUVETTE_MODEL` 可指向重训后的新模型 |
| `crop_conf_threshold`                                        | 0.35                         | 裁剪检测置信度阈值（检出率低可降到 0.25，误检多可升到 0.5）                                                  |
| `crop_iou_threshold`                                         | 0.45                         | 裁剪检测 NMS IoU 阈值                                                                     |
| `crop_margin`                                                | **0**（0 = 不留白）                | 裁剪框向外扩展比例（按检测框自身宽高），0 表示严格按模型框裁剪                                                       |
| `crop_min_side`                                              | 32                           | 裁剪图最小边长（像素），过小的检出框视为误检丢弃                                                            |
| `crop_mode_default`                                          | `single`                     | 默认裁剪模式（`single`/`multi`）                                                            |
| `crop_classes_default`                                       | `(item,)`                    | 默认识别类别                                                                              |
| `detect_media_ttl_seconds`                                   | 14400（4h）                    | 在线识别 / 重识别**临时**文件保留时长，超时自动清理                                                         |
| `detect_job_folder`                                          | `data/detect_jobs`           | 在线识别**历史记录**的存放目录（持久保存，不受 TTL 影响）                                                     |
| `detect_max_images_per_job`                                  | 300                          | 单个识别任务最多上传多少张图片                                                                      |
| `detect_max_image_bytes`                                     | 41943040（40MB）              | 单张图片大小上限                                                                             |
| `detect_thumb_width`                                         | 480                          | 识别结果缩略图宽度（用于卡片与历史预览）                                                                 |
| `max_reprocess_frames`                                       | 100                          | 「重新识别并导出」默认最多处理的帧数（上限 500）                                                          |
| `max_concurrent_tasks`                                       | 3                            | 最大并行处理任务数                                                                           |
| `progress_save_interval`                                     | 1.0                          | 进度落盘间隔（秒）                                                                           |
| `auth_enabled`                                               | `False`（独立运行默认 `True`）       | 是否启用登录与数据隔离（环境变量 `AUTH_ENABLED`）                                                     |
| `registration_code`                                          | 空                            | 注册邀请码；首个账号免邀请码并成为管理员（`REGISTRATION_CODE`）                                            |
| `user_quota_mb` / `disk_reserve_mb`                          | 0 / 5120                     | 新账号个人配额（MB，`0` = 不限额）/ 服务器磁盘保留空间（MB）；设置上限后超出返回 413，触及保留线返回 507                     |
| `keep_source_video`                                          | `True`                       | 提取完成后是否保留源视频；服务器建议 `0` 节省空间                                                     |
| `compress_enabled`                                           | `True`                       | 是否开放批量压缩页（`COMPRESS_ENABLED`）                                                      |
| `compress_threads` / `compress_max_items` / `compress_retention_days` | 2 / 20 / 7                   | 每个压缩任务的 ffmpeg 线程数 / 单批视频数 / 结果保留天数                                                  |
| `session_cookie_secure`                                      | `False`                      | 仅 HTTPS 时设为 `True`（`SESSION_COOKIE_SECURE`）                                             |

运行参数环境变量：`PORT`（默认 5000）、`HOST`（默认 0.0.0.0；exe 下默认 127.0.0.1）、`DEBUG`（默认 true；exe 下默认 false）、`OPEN_BROWSER`（exe 下默认开启）、`VFE_FORCE_CPU=1`（即使有显卡也强制走 CPU INT8，用于排查 GPU 问题或对比测试）。

## ☁️ 服务器部署（阿里云 99 元档）

目标环境：Ubuntu 22.04 / 24.04，2 vCPU / 2 GB / 40 GB。完整步骤（安全组、上传、
`.env` 配置、IP 访问、域名 + 备案 + HTTPS、备份、升级、排错）见
**[deploy/README.md](deploy/README.md)**。

```bash
# 服务器上（代码已上传到 /root/video-frame-extractor）
cd /root/video-frame-extractor
sudo bash deploy/install_ubuntu.sh
```

要点：

* gunicorn **1 worker + 4 threads**，不要调大 worker（任务状态与后台线程在进程内）；
* 服务器依赖见 `requirements-server.txt`，**不含** torch / ultralytics / DirectML，模型只支持 `.onnx`；
* 服务器示例配置：`MAX_VIDEO_MB=300`、`USER_QUOTA_MB=0`、`DISK_RESERVE_MB=5120`、
  `MAX_CONCURRENT_TASKS=1`、`KEEP_SOURCE_VIDEO=0`、`COMPRESS_THREADS=2`；
* 健康检查：`curl http://127.0.0.1/healthz`，返回版本、ffmpeg 可用性、磁盘剩余与用户数。

## 🛰️ 离线部署

**已经内置，开箱即用**：Tailwind 与 Font Awesome 的本地副本已随程序打包在 `app/static/vendor/` 下，`base.html` 优先加载本地文件，只有本地文件缺失时才回退公网 CDN。因此：

* 断网 / 内网环境下页面样式与图标**完全正常**；
* 识别、裁剪、打包、历史记录全部在本机完成，**图片不会上传到任何服务器**；
* 想更新前端资源时，把新版本的 `tailwind.js` 与 `fontawesome/` 覆盖到 `app/static/vendor/` 即可。

## 🧪 测试



```
python -m pytest tests/ -v   # 404 个用例：单元（校验/事务/状态机/选帧/启动工具/加速引擎/检测/朝向映射/模型库）+ API（含多视频批量/合并 ZIP/裁剪校验/在线识别/多图识别任务/历史筛选）+ 用户与隔离（认证/配额/跨用户 404）+ 压缩（ffmpeg 端到端/API 生命周期）+ 端到端（含裁剪集成）
```

端到端覆盖：稳定段视频只选稳定帧、停留段内多帧足量保留、稳定帧不足请求数时按实际数量交付并带警告、扫拍视频 sweep 模式、**多视频批量提交（并发 + 排队，每任务独立 ZIP）、一键合并 ZIP（按视频分子文件夹）与批量中单个视频失败隔离**、API 取消清理全部目录、模拟重启恢复（中断任务标记失败 + 孤儿清理 + 已完成任务保留）、ZIP 内容校验。

在线识别任务的专项覆盖（`tests/test_detect_jobs.py`）：多图上传逐张落盘、外扩边距 0 / 自定义值下的裁剪坐标、失败与"未检出"状态、历史列表筛选与分页、备注与删除、批量删除、**重启后记录仍在（未收尾的任务标记为已中断且保留图片）**、ZIP 三种布局 / 关闭标注 / 关闭标签 / 子集下载 / 单图下载、检测明细与记录 CSV、页面渲染。

## 📝 许可证

MIT