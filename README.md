# 视频帧提取器 (Video Frame Extractor)

一个功能强大、设计精美的视频帧提取工具，专为图像识别训练数据准备而设计。**支持一次选择多个视频批量处理**：每个视频自动提取 **N 张内容一致、清晰可用** 的图片，服务器自动排队、逐任务交付独立 ZIP，自带历史记录管理。响应式界面兼容桌面 / 平板 / 手机，可作为子模块轻松嵌入已有 Flask 系统。

## ✨ 主要功能

### 1. 智能自校准选帧（三模式自适应）
针对 **比色皿、培养皿、比色卡** 等实验室拍摄场景，即使拍摄过程中有手入镜、镜头晃动、对焦过程，最终输出的帧都是清晰、稳定、内容一致的目标对象。算法自动识别三种常见拍法：

| 拍法 | 表现 | 处理策略 |
|------|------|----------|
| 逐个停留 | 每个样品停留 1-2 秒 | 检出**稳定段**，段内按时间均匀分配名额（同一样品保留多张） |
| 固定机位取放 | 画面持续静止、样品进出 | 同上，稳定段内自校准去遮挡帧 |
| 缓慢横移扫拍 | 全程缓慢移动、无静止 | **扫拍模式**，按时间窗选"运动最小+最清晰"瞬间 |

**自校准一致性门**：段内以 medoid 帧为模板，门限由该视频数据自动标定（中位数 − k·MAD），无需手工调参；全局用灰度直方图 + 边缘密度做"场景族"弱门，只剔除黑屏 / 地面 / 人脸等非样品画面。稳定段检测同时参考灰度结构与饱和像素色相，**同机位溶液变色也会切开稳定段**（变色瞬间不入选）。**同一段停留内的多张近似帧全部保留**——它们是同一样品的多张训练照片；只按源帧号去重，不做视觉近重复坍缩。模糊 / 抖动 / 过渡帧不计入，因此当清晰稳定帧总数少于请求数时，按实际数量交付并明确告知（结果页、历史详情、metadata 三处标注目标数与实际数）。

### 2. 用户体验
- 🧪 **YOLO 自动裁剪比色皿（可选）**：内置 YOLOv8n 检测模型（OpenCV DNN 推理，零新增依赖），勾选后自动识别并裁剪 **比色皿（Cuvette）** 或 **溶液（Solution，液面区域）**，裁剪图与原图同名存入 ZIP 的 `crops/` 子文件夹，可直接作为训练图片使用；识别不到的帧保留原图并在结果与 metadata 中明确列出，绝不丢图
- 🎞️ **多视频批量处理**：文件选择框可一次勾选多个视频（或拖入多个），列出文件清单后一键批量提交
- 📤 **顺序上传 + 自动排队**：视频依次上传，每个上传后立即入队，逐行显示上传/处理进度，可单独取消某个视频
- 📊 **批量结果总览**：结束后汇总成功/失败/取消数量与总帧数；**一键下载全部**为一个合并 ZIP（每个视频一个子文件夹，含各自 metadata.json，另附 batch_summary.json），也可对每个视频单独查看帧画廊、下载独立 ZIP；单个视频损坏不影响整批
- 🎨 **美观界面**：现代化设计，响应式布局，完美适配手机/平板/桌面
- 📤 **真实上传进度**：XHR 上传进度条（手机大文件友好）
- 📊 **实时进度 + ETA**：阶段化进度（分析→筛选→导出→打包）与预计剩余时间
- 🔄 **刷新自动恢复**：页面刷新后自动回到批量处理中 / 结果页
- 🖼️ **即时预览**：处理完成后在线浏览所有提取的帧（画廊 / 大图）
- 📦 **一键下载**：所有图片打包为 ZIP（含元数据 metadata.json）
- 🔔 **Toast 通知**：操作反馈清晰直观
- 📱 **拖拽上传**：支持拖拽，移动端支持拍照/选择视频

### 3. 历史记录
- 自动保存所有处理任务（含**失败任务**：显示失败原因、仅可删除，可追溯）
- 缩略图预览、状态徽章（完成 / 失败 / 已取消）
- 一键下载 ZIP、帧画廊查看、一键删除（同时清理所有相关文件）

### 4. 健壮性 & 性能
- ✅ **事务性文件操作**：任何失败/取消 → 帧、视频、上传文件全部回滚清空，不残留脏数据
- ✅ **任务可取消**：排队中 / 处理中均可取消，无残留
- ✅ **启动恢复（reaper）**：服务重启时自动把中断的任务标记为失败并清理半成品与孤儿文件，杜绝"后台有数据、页面不显示"
- ✅ **原子写入**：任务状态文件先写临时文件再原子重命名
- ✅ **并发排队**：默认最多 3 个任务并行，其余排队并显示等待提示（批量提交的视频自动依次执行）
- ✅ **高效采样**：自适应密度抽帧（内存占用封顶几十 MB）、grab 跳帧、到达最后目标帧即停
- ✅ **手机视频旋转纠正**：自动读取旋转元数据（best-effort，不支持时不报错）
- ✅ **后台线程处理**：上传后立即返回 202，不阻塞 HTTP 请求

## 🚀 快速开始

### 环境要求
- Python 3.9+
- 依赖仅 3 个：`Flask`、`opencv-python-headless`、`numpy`（无 scikit-image，规避二进制兼容问题）

### 安装与运行

```bash
cd video-frame-extractor
pip install -r requirements.txt
python run.py
```

启动后访问: http://localhost:5000 （历史页：http://localhost:5000/history）

### 打包为 EXE（免 Python 环境运行）

把工具分发给没有 Python 环境的电脑（实验室同门/公共机）时，可打包为单文件 exe：

```bash
# 1) 一次性准备构建环境
python -m venv .venv
.venv\Scripts\pip install -r requirements-dev.txt pyinstaller

# 2) 构建（约 1–2 分钟）
.venv\Scripts\python -m PyInstaller --noconfirm VideoFrameExtractor.spec
```

产物：`dist/VideoFrameExtractor.exe`（单文件约 65MB，双击即用，无需安装任何依赖）。

**exe 与 `python run.py` 的行为差异**（均为桌面工具安全默认值，可用环境变量覆盖）：

| 项 | python run.py | exe（frozen） | 覆盖方式 |
|----|---------------|---------------|----------|
| 监听地址 | 0.0.0.0 | 127.0.0.1（不暴露局域网） | `HOST` |
| DEBUG/reloader | 开 | 关（reloader 无法在 frozen 下重启进程） | `DEBUG=true` |
| 端口 | 5000 | 5000 起依次探测 10 个端口，全占用则随机空闲端口（启动横幅会提示实际端口） | `PORT` |
| 自动开浏览器 | 关 | 启动后自动打开 | `OPEN_BROWSER=0` 关闭 |
| 数据目录 | 项目根 `data/` | **exe 所在目录**旁的 `data/` | `DATA_FOLDER` |

注意事项：

- **不要直接在 `dist/` 里长期运行 exe**：`dist/` 是构建输出目录，重新打包会被清空，而 `data/`（你的视频与导出帧）就生成在 exe 旁边。请把 exe 复制到独立工作文件夹（如桌面新建「视频帧提取器」文件夹）后再双击运行；
- 重新打包前请先关闭正在运行的 exe：`dist/VideoFrameExtractor.exe` 被占用时，PyInstaller 的 `--clean` 会因无法删除旧文件而构建失败；
- **不要把 exe 放进 Program Files 等无写权限目录**，`data/` 需要写权限；放桌面或任意普通文件夹即可；
- Windows Defender / 部分杀软可能对 PyInstaller 单文件程序误报，这是已知现象（未签名的自解压程序特征所致）。可信使用场景加白名单即可；如需彻底规避，把 spec 中 `EXE(...)` 改为 onedir 模式（多文件目录，误报率低）；
- 单文件模式首次启动需自解压到临时目录，比直接运行慢几秒，属正常现象；
- exe 启动后控制台窗口显示访问地址与数据目录，**关闭窗口或 Ctrl+C 即退出服务**；处理中的任务会被启动恢复机制标记为失败并清理，不留脏数据。

## 🔌 集成到已有 Flask 系统（子模块）

项目提供 **扩展装配点** `init_app`，三行代码即可挂进宿主应用，全部路由自动带上 `url_prefix`：

```python
from app.extensions import init_app
from app.config import Settings

settings = Settings.from_overrides({'DATA_FOLDER': '/var/data/frames'})
init_app(your_flask_app, settings, url_prefix='/tools/video-frames')
# 页面:  /tools/video-frames/         历史: /tools/video-frames/history
# API:   /tools/video-frames/api/...
```

前端所有请求经 `apiUrl()` 基于蓝图根路径拼接，子路径挂载无需改动前端代码。

独立运行仍用应用工厂：

```python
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
│   │   ├── tasks.py             # 任务状态 / 取消 / 下载 / 帧服务
│   │   └── history.py           # 历史列表 / 详情 / 删除
│   ├── services/                # 业务逻辑层
│   │   ├── video_processor.py   # 后台处理工作流（并发排队 / 事务回滚）
│   │   ├── frame_selector.py    # 智能选帧算法（SSIM / 稳定段 / 自校准门 / 三模式）
│   │   └── task_manager.py      # 任务状态机 / 进度 / ETA / 启动恢复
│   ├── utils/                   # 工具层
│   │   ├── exceptions.py        # 自定义异常
│   │   ├── transaction.py       # 事务性文件操作（原子写入 / 回滚）
│   │   └── validation.py        # task_id / 文件名强校验（防路径穿越）
│   ├── static/                  # 前端静态资源（css/ js/）
│   └── templates/               # Jinja2 模板（base/index/history）
├── data/                        # 数据存储（自动创建）
│   ├── uploads/                 # 上传临时文件（成功后清除）
│   ├── videos/                  # 原视频归档（按任务 id 分目录）
│   ├── frames/                  # 提取的帧 + 缩略图（按任务 id 分目录）
│   ├── archives/                # ZIP 压缩包
│   └── tasks/                   # 任务状态 JSON（持久化）
├── requirements.txt
├── requirements-dev.txt
├── VideoFrameExtractor.spec       # PyInstaller 打包配置（构建单文件 exe）
├── conftest.py                  # 共享合成视频夹具
├── tests/                       # pytest 测试（164 个用例）
├── run.py                       # 启动脚本
└── README.md
```

## 🧠 智能算法说明

1. **采样**：自适应密度抽帧（候选数 ≈ min(总帧数, max(目标×10, 120))，封顶 600），只保留 320px 灰度缩略图与指标，内存占用封顶几十 MB。
2. **帧质量评分**：Laplacian 清晰度 (0.6) + 对比度 (0.25) + 曝光度 (0.15)，min-max 归一化。
3. **稳定段检测**：OpenCV 自实现 SSIM（11×11 窗）计算相邻候选的灰度结构相似度，并与饱和像素色相直方图相关系数取较小值；连续 ≥4 帧超过阈值 (0.82) 判为稳定段，段两端各收 1 帧，保证移动 / 变色过渡帧永不入选。
4. **自校准一致性门（段内严格）**：以 medoid 帧为模板，门限 = max(下限, 中位数 − 2×1.4826×MAD)，自动剔除手遮挡 / 晃过 / 对焦糊帧，无需手工调参。
5. **全局弱门（全局宽松）**：灰度直方图 + Canny 边缘密度的稳健 MAD 离群检测，只剔除黑屏 / 地面 / 人脸等非样品画面；多数帧异常时自动失效，不反杀正常帧。
6. **三模式分配**：稳定覆盖比 ≥0.3 → 纯 stable；>0 → mixed（稳定段 + 扫拍补充）；=0 → sweep（时间窗内选"质量 − 运动惩罚"最高帧）；大余数法按段长比例分配名额。
7. **足量保留（同一样品多张照片）**：通过上述门控的每个源帧都是可用的训练照片，**同一稳定停留段内的近似帧不再视觉去重**，按时间序回填直到凑满请求数（stable 模式回填池仅限通过一致性门的稳定段成员，过渡帧永不回填）；只对被两条分配路径重复选中的同一源帧号去重。
8. **不足额交付**：当清晰稳定帧总数少于请求数时，按实际能筛选出的数量交付，结果页、历史详情和 ZIP 内 metadata 均标注"目标 X 张，最多筛选出 N 张"；完全筛不出可用帧才报错。关闭智能模式（均匀抽帧）或视频总帧数不足时，按视频实际帧数均匀交付。

## 🔒 API 接口

| 方法 | 路径 | 说明 | 异常行为 |
|------|------|------|----------|
| GET | `/` | 上传页面 | 200 |
| GET | `/history` | 历史记录页面 | 200 |
| POST | `/api/upload` | 上传视频开始处理 | 400 格式不支持/无文件；413 超过 500MB；202 成功返回 task_id |
| GET | `/api/task/<id>` | 任务状态/进度（轮询） | 404 不存在；400 非法 id |
| POST | `/api/task/<id>/cancel` | 取消任务 | 200 已请求/已结束 |
| GET | `/api/task/<id>/download` | 下载 ZIP | 404 未完成/不存在 |
| GET | `/api/task/<id>/frames` | 列出所有帧信息 | 404 未完成/不存在 |
| GET | `/api/task/<id>/frame/<file>` | 获取单张图片 | 404 非法文件名/不存在 |
| GET | `/api/task/<id>/thumbnail` | 获取缩略图 | 404 未完成/不存在 |
| GET | `/api/task/<id>/details` | 任务完整详情 | 404/400 |
| GET | `/api/history?limit=N` | 历史列表（含失败/取消任务） | 200 |
| GET | `/api/batch/download?task_ids=<id>,<id>` | 一键下载多个已完成任务的合并 ZIP（按视频分子文件夹） | 400 无/非法 id；404 任务不存在；409 含未完成任务 |
| DELETE | `/api/task/<id>` | 删除任务及相关文件（幂等） | 200 |

### 上传参数

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `video` | File | 是 | 视频文件（mp4/avi/mov/mkv/webm/flv/wmv，≤500MB） |
| `frame_count` | int | 否 | 提取帧数，默认 20，范围 1-500 |
| `smart_selection` | bool | 否 | 智能筛选，默认 true |
| `crop_cuvette` | bool | 否 | 开启 YOLO 比色皿裁剪，默认 false；开启但服务器无模型文件时返回 400 |
| `crop_class` | str | 否 | 裁剪对象：`Cuvette`（比色皿整体，默认）或 `Solution`（溶液液面区域）；仅 `crop_cuvette=true` 时生效，其他值返回 400 |

### 任务状态

`pending`（排队中）→ `processing` → `analyzing` → `extracting` → `packaging` → `completed`；任意阶段可 `cancelled`；异常 → `failed`（含失败原因）；服务重启中断 → `failed`（"服务重启导致任务中断，请重新上传视频"）。

## 🧪 比色皿检测模型（YOLO 裁剪）

内置模型为用户训练的 **YOLOv8n**（`app/models/cuvette.onnx`，12MB，由 `cuvette_train/weights/best.pt` 以 opset 12 导出），类别 `{0: 'Cuvette', 1: 'Solution'}`。

推理走 **OpenCV DNN**（`opencv-python-headless` 自带），**不引入 torch / ultralytics / onnxruntime**，因此 exe 体积只增加约 12MB。该实现已在 8 张真实帧上与 ultralytics PyTorch 结果逐框比对：同类同框，Cuvette 最优框 IoU ≥ 0.90，置信度差 ≤ 0.02。

| 换模型的方式 | 适用场景 | 是否需要重新打包 exe |
|-------------|---------|-------------------|
| 设环境变量 `CUVETTE_MODEL=D:\path\to\新模型.onnx` | 临时换模型测试 | 否 |
| 直接用 `python run.py` 开发时替换 `app/models/cuvette.onnx` | 开发调试 | 否 |
| 重训后替换 `app/models/cuvette.onnx` 再重新打包 | 分发给同事/其他机器 | 是 |

从 `.pt` 重新导出 ONNX：

```bash
python -c "from ultralytics import YOLO; YOLO(r'path\to\best.pt').export(format='onnx', imgsz=640, opset=12, simplify=True)"
# 把导出的 best.onnx 复制为 app/models/cuvette.onnx
```

**注意事项**

- **多角度自动检测**：训练集里的比色皿一律竖直，而实拍视频常把它横置——横置时置信度会掉到 0.12 左右（几乎必然漏检）。检测器因此会对每个视角（原图/ 90° / 180° / 270°）各推理一次，取最高分，并把框坐标**映射回原图**，因此**裁剪图保持你原始的拍摄朝向**（不会把图转过来）。实测同一批 20 帧实拍视频，检出率从 0% 提升到 100%（置信度 0.82~0.87）。代价是单帧推理耗时约为原来的 4 倍；
- 检出率取决于阈值 `crop_conf_threshold`（默认 0.35）。实测手机实拍视频里大量帧的置信度在 0.26~0.48 之间，若发现漏检多可降到 0.25，误检多则升到 0.5；
- 拍到画面边缘、被手遮挡或严重侧视的比色皿容易漏检——这类帧会保留原图并在结果页与 metadata 中列出，不会静默丢图；
- 裁剪图默认外扩 8%（`crop_margin`），避免切到皿壁；小于 `crop_min_side`（32px）的检出框视为误检丢弃；
- 模型加载耗时约 1 秒（12MB 文件复制 + 网络初始化），只在首次启用裁剪时发生，之后进程内复用；并发任务共用一把锁，串行推理。

## 📦 下载内容

ZIP 内含按时间顺序命名的图片 + `metadata.json`。开启比色皿裁剪时额外含 `crops/` 子文件夹（裁剪图与原图同名；未检出目标区域的帧不进入 `crops/`，其原图仍保留在根目录），`metadata.json` 的 `crop` 字段记录裁剪对象、margin、裁剪图列表与未检出帧的源帧号：

```
frames_xxxxxxxx.zip
├── cuvette-01_00s0012f_001.jpg       # 原图（智能筛选后的完整画面）
├── ...
├── crops/
│   ├── cuvette-01_00s0012f_001.jpg   # 裁剪出的比色皿区域，可直接作为训练图片
│   └── ...
└── metadata.json
```

**图片命名规则（纯英文/ASCII）**：`<视频名前缀>_<秒数>s<源视频帧号>f_<序号>.jpg`。例如视频 `cuvette-01.mp4` 的第 7 张导出图位于第 83 秒、对应源视频第 2490 帧，导出为 `cuvette-01_083s2490f_007.jpg`。

- **视频名前缀**：上传视频的文件名（去扩展名），自动把 Windows 非法字符（`\ / : * ? " < > |`）与空白替换为下划线，并**剔除所有非 ASCII 字符（含中文）**，最长 60 字符；纯中文视频名清洗后为空时回退为 `video_<任务ID前8位>`（如 `video_a1b2c3d4_00s0012f_001.jpg`），保证纯英文且跨任务不重名（训练数据建议源视频直接用英文/数字命名）；
- **秒数 + 源视频帧号**：该帧在视频中的整数秒位置（后缀 `s`）与在原视频中的帧号（后缀 `f`，同一秒内多帧也不重名），按本视频时长/总帧数自适应补零；
- **序号**：3 位零填充（`001` 起），**严格按时间顺序编号**；配合补零，文件名字典序即时间顺序，可直接用于时序模型训练；
- ZIP 内文件按时间顺序写入，`metadata.json` 中 `frame_files` / `frame_timestamps` / `frame_source_frames` 三个平行数组同样按时间顺序排列；其中记录的源视频名仍保留原始中文文件名，不受文件名英文化影响。

选择视频后，页面会在浏览器本地读取视频时长并提示（如"视频时长约 0:08，可设置 1-500 张"）。**帧数可在 1-500 之间自由设置，不按时长限死**：系统会尽量保留全部清晰、稳定的画面（同一段停留会保留多张近似照片，适合训练数据扩样）；若视频中合格的清晰稳定帧少于请求数量（例如请求 100 张但只有 80 张合格），则按实际数量（80 张）生成，并在结果页、历史详情和 metadata 中明确标注目标数与实际数，绝不用模糊 / 过渡帧凑数。

### 批量一键下载的目录结构

批量结果页的"一键下载全部"把多个已完成任务打包为**一个 ZIP，每个源视频一个子文件夹**，兼顾一次下载与分组管理（子文件夹名即样品标签，可直接作为分类目录）：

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

| 配置字段 | 默认值 | 说明 |
|----------|--------|------|
| `data_folder` | `./data` | 数据根目录（环境变量 `DATA_FOLDER`） |
| `secret_key` | dev... | Flask secret（环境变量 `SECRET_KEY`） |
| `max_content_length` | 500MB | 上传上限 |
| `allowed_extensions` | mp4/avi/mov/mkv/webm/flv/wmv | 允许的格式 |
| `default_frame_count` / `min_frames` / `max_frames` | 20 / 1 / 500 | 提取帧数范围 |
| `frame_quality` / `thumbnail_width` | 95 / 320 | JPEG 质量 / 缩略图宽度 |
| `blur_floor` | 40.0 | 清晰度下限（模糊剔除） |
| `stability_threshold` | 0.82 | 稳定段 SSIM 阈值 |
| `stable_window` | 4 | 稳定段最少连续帧数 |
| `candidate_floor` / `candidate_multiplier` / `candidate_cap` | 120 / 10 / 600 | 采样密度参数 |
| `stable_coverage_ratio` | 0.30 | 稳定覆盖比分流阈值 |
| `motion_penalty` | 0.35 | 扫拍模式运动惩罚权重 |
| `cuvette_model_path` | `app/models/cuvette.onnx` | YOLO 比色皿识别模型（环境变量 `CUVETTE_MODEL` 可指向重训后的新模型，无需改代码） |
| `crop_conf_threshold` | 0.35 | 裁剪检测置信度阈值（检出率低可降到 0.25，误检多可升到 0.5） |
| `crop_iou_threshold` | 0.45 | 裁剪检测 NMS IoU 阈值 |
| `crop_margin` | 0.08 | 裁剪框向外扩展比例（按检测框自身宽高的 8%） |
| `crop_min_side` | 32 | 裁剪图最小边长（像素），过小的检出框视为误检丢弃 |
| `max_concurrent_tasks` | 3 | 最大并行处理任务数 |
| `progress_save_interval` | 1.0 | 进度落盘间隔（秒） |

运行参数环境变量：`PORT`（默认 5000）、`HOST`（默认 0.0.0.0；exe 下默认 127.0.0.1）、`DEBUG`（默认 true；exe 下默认 false）、`OPEN_BROWSER`（exe 下默认开启）。

## 🛰️ 离线部署

前端 Tailwind 与 FontAwesome 走公网 CDN（默认）。内网离线环境只需：

1. 下载 `https://cdn.tailwindcss.com` 与 FontAwesome CSS（及其字体文件）到 `app/static/vendor/`；
2. 修改 `app/templates/base.html` 中两行 CDN 引用为 `{{ url_for('static', filename='vendor/...') }}`。

除此之外无任何外网依赖。

## 🧪 测试

```bash
python -m pytest -v        # 164 个用例：单元（校验/事务/状态机/选帧/启动工具/比色皿检测/朝向映射）+ API（含多视频批量/合并 ZIP/裁剪校验）+ 端到端（含裁剪集成）
```

端到端覆盖：稳定段视频只选稳定帧、停留段内多帧足量保留、稳定帧不足请求数时按实际数量交付并带警告、扫拍视频 sweep 模式、**多视频批量提交（并发+排队，每任务独立 ZIP）、一键合并 ZIP（按视频分子文件夹）与批量中单个视频失败隔离**、API 取消清理全部目录、模拟重启恢复（中断任务标记失败 + 孤儿清理 + 已完成任务保留）、ZIP 内容校验。

## 📝 许可证

MIT
