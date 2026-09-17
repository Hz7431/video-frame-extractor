# 视频帧提取器 (Video Frame Extractor)

一个功能强大、设计精美的视频帧提取工具，专为图像识别训练数据准备而设计。支持智能帧筛选、进度实时显示、历史记录管理，具有响应式界面兼容桌面/平板/手机。

## ✨ 主要功能

### 1. 智能帧选择 (Self-Calibration)
- **模糊检测**：使用拉普拉斯方差算法自动过滤失焦/抖动的模糊帧
- **稳定段检测**：通过 SSIM 结构相似度识别相机稳定的时间段，跳过移动/遮挡/过渡过程
- **质量评分**：综合考虑清晰度、对比度、亮度，选择最佳帧
- **均匀分布**：最终选择的帧在时间上均匀分布，覆盖整个视频的稳定段

非常适合**比色皿、培养皿、比色卡**等实验室拍摄场景：即使拍摄过程中有手入镜、镜头晃动、对焦过程，最终输出的帧都是清晰、稳定、内容一致的目标对象。

### 2. 用户体验
- 🎨 **美观界面**：现代化设计，响应式布局，完美适配手机/平板/桌面
- 📊 **实时进度**：带进度条和预计剩余时间 (ETA) 显示
- 🖼️ **即时预览**：处理完成后可在线浏览所有提取的帧
- 📦 **一键下载**：所有图片打包为 ZIP（含元数据 metadata.json）
- 🔔 **Toast 通知**：操作反馈清晰直观
- 📱 **拖拽上传**：支持拖拽文件上传，移动端支持拍照/选择视频

### 3. 历史记录
- 自动保存所有处理任务
- 缩略图预览
- 支持批量下载
- 一键删除（同时清理所有相关文件）
- 帧画廊查看（可逐张下载）

### 4. 健壮性 & 性能
- ✅ **事务性文件操作**：处理失败自动清理所有中间文件，不会残留脏数据
- ✅ **原子写入**：任务状态文件先写临时文件再重命名，防止损坏
- ✅ **任务可取消**：处理中可随时取消，无残留
- ✅ **断点友好**：后端线程守护，异常不会崩溃整个服务
- ✅ **后台线程处理**：上传后立即返回，不阻塞 HTTP 请求
- ✅ **高效采样**：长视频自动抽帧分析，速度快内存占用低

## 🚀 快速开始

### 环境要求
- Python 3.8+
- pip

### 安装与运行

```bash
# 进入项目目录
cd video-frame-extractor

# 安装依赖
pip install -r requirements.txt

# 运行
python run.py
```

启动后访问: http://localhost:5000

### 环境变量配置

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `PORT` | 5000 | 服务端口 |
| `HOST` | 0.0.0.0 | 监听地址 |
| `DEBUG` | true | 调试模式 |
| `SECRET_KEY` | dev-secret-key... | Flask secret key |
| `DATA_FOLDER` | ./data | 数据存储根目录 |

## 🔌 集成到已有 Flask 系统

本项目使用**蓝图 (Blueprint)** 设计，可以非常轻松地作为子模块集成到已有的 Flask 系统中：

### 方式一：使用应用工厂

```python
from video_frame_extractor.app import create_app

# 可以通过 config_override 自定义路径
extractor_app = create_app(config_override={
    'DATA_FOLDER': '/path/to/your/data/storage',
    'MAX_CONTENT_LENGTH': 1000 * 1024 * 1024,  # 1GB
})

# 挂载到主应用（如果使用 DispatcherMiddleware）
from werkzeug.middleware.dispatcher import DispatcherMiddleware
app = DispatcherMiddleware(main_app, {
    '/video-frames': extractor_app
})
```

### 方式二：直接注册蓝图（推荐）

```python
from video_frame_extractor.app.routes import frame_extractor_bp
from video_frame_extractor.app.config import Config

# 初始化文件夹
Config.init_folders()

# 注册蓝图，指定 url_prefix
your_app.register_blueprint(frame_extractor_bp, url_prefix='/tools/video-frames')
```

注册后可以访问:
- `/tools/video-frames/` - 提取页面
- `/tools/video-frames/history` - 历史记录
- `/tools/video-frames/api/...` - 所有 API 接口

## 📁 项目结构

```
video-frame-extractor/
├── app/
│   ├── __init__.py              # Flask 应用工厂
│   ├── config.py                # 配置文件（易扩展）
│   ├── routes/                  # 路由层
│   │   ├── __init__.py          # 蓝图定义
│   │   ├── main.py              # 主页/上传 API
│   │   ├── tasks.py             # 任务状态/下载 API
│   │   └── history.py           # 历史记录 API
│   ├── services/                # 业务逻辑层
│   │   ├── video_processor.py   # 视频处理核心
│   │   ├── frame_selector.py    # 智能帧选择算法
│   │   └── task_manager.py      # 任务管理/进度追踪/ETA
│   ├── utils/                   # 工具层
│   │   ├── exceptions.py        # 自定义异常
│   │   └── transaction.py       # 事务性文件操作
│   ├── static/                  # 前端静态资源
│   │   ├── css/style.css
│   │   └── js/{common.js, main.js, history.js}
│   └── templates/               # Jinja2 模板
│       ├── base.html
│       ├── index.html
│       └── history.html
├── data/                        # 数据存储（自动创建）
│   ├── uploads/                 # 上传临时文件
│   ├── videos/                  # 原视频归档
│   ├── frames/                  # 提取的帧
│   ├── archives/                # ZIP 压缩包
│   └── tasks/                   # 任务状态 JSON（持久化）
├── requirements.txt
├── run.py                       # 启动脚本
└── README.md
```

## 🧠 智能算法说明

### 帧质量评分
对每个候选帧计算以下指标并加权：
1. **清晰度 (50%)**：Laplacian 方差，值越高越清晰
2. **对比度 (30%)**：灰度标准差，值越高细节越丰富
3. **亮度 (20%)**：偏离中间灰(128)的程度，偏好正常曝光

### 稳定段检测
- 相邻帧计算 SSIM 结构相似度
- 连续 N 帧（默认5帧）相似度超过阈值（0.85）视为稳定段
- 过渡期（相机移动、手遮挡等）帧被排除
- 如果没有长稳定段，自动降级为均匀采样模式

### 选帧策略
- 按稳定段时长比例分配帧数
- 在每个时间段内选取评分最高的帧
- 最终结果按帧索引排序，保证时序

## 🔒 API 接口

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/` | 上传页面 |
| GET | `/history` | 历史记录页面 |
| POST | `/api/upload` | 上传视频开始处理 (multipart/form-data) |
| GET | `/api/task/<id>` | 获取任务状态/进度 (用于轮询) |
| POST | `/api/task/<id>/cancel` | 取消任务 |
| GET | `/api/task/<id>/download` | 下载 ZIP 压缩包 |
| GET | `/api/task/<id>/frames` | 列出所有帧信息 |
| GET | `/api/task/<id>/frame/<file>` | 获取单张图片 |
| GET | `/api/task/<id>/thumbnail` | 获取缩略图 |
| GET | `/api/task/<id>/details` | 获取任务完整详情 |
| GET | `/api/history` | 获取历史列表 |
| DELETE | `/api/task/<id>` | 删除任务及相关文件 |

### 上传参数

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `video` | File | 是 | 视频文件 |
| `frame_count` | int | 否 | 需要提取的帧数，默认20，范围1-500 |
| `smart_selection` | bool | 否 | 是否启用智能筛选，默认true |

## 🛠️ 开发说明

### 代码质量
- 严格分层：routes → services → utils
- 完整的类型提示（docstrings）
- 自定义异常体系，错误处理清晰
- 日志记录完整
- 前端模块化，代码可读性强

### 扩展建议
- 添加 Celery + Redis 支持分布式任务队列（当前使用线程）
- 添加 WebSocket (Socket.IO) 实现服务端推送替代轮询
- 添加用户认证（如果需要多用户隔离）
- 添加更多图像处理选项（裁剪、 resize、格式转换）

## 📝 许可证

MIT
