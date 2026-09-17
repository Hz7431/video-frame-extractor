# 视频帧提取工具 设计规格（v2）

- 日期：2026-09-17
- 状态：待用户复审
- 范围：在现有 `video-frame-extractor/` 脚手架基础上就地修复与强化（方案 A）

## 1. 背景与目标

用户拍摄比色皿 / 培养皿视频（同一浓度下多个样品、或一组样品的连续视频），需要从中
自动导出 N 张内容一致、清晰可用的图片，供后续图像识别训练。要求：

1. Web 页面兼容桌面、平板、手机；
2. Flask 构建，能以子模块形式简单集成进已有系统；
3. 历史记录可预览拆分图片、可直接下载 ZIP；
4. 界面美观、提示完善、操作简单、响应快；
5. 事务化批处理：任何一步失败（上传成功但切割失败、取消、服务中断）都必须完整回滚，
   不允许出现"后台有文件、页面无记录"或任务永久卡死；
6. 长视频处理有进度条与剩余时间预估；中断恢复后无脏状态；
7. 代码分层清晰；
8. 智能自校准选帧：三种拍摄姿势都可能出现，输出帧必须都是"样品照片"，
   自动剔除手遮挡、镜头晃动、运动模糊、过渡画面。

### 非目标（本期不做）

- 用户认证 / 多用户配额；
- Celery/Redis 分布式队列、WebSocket 推送（单机线程 + 轮询满足需求）；
- 视频在线播放编辑、裁剪等增强功能；
- 内网离线打包（默认公网 CDN，离线本地化仅在文档中说明切换方法）。

## 2. 现有代码问题（本次必须修复）

| # | 问题 | 影响 |
|---|------|------|
| P1 | `scikit-image` 在 Python 3.9 + numpy 2 环境二进制不兼容，`import skimage` 崩溃 | 服务无法启动 |
| P2 | `atomic_write(path,'w',encoding='utf-8')` 签名不支持 `encoding`/text mode | 创建任务即 500 |
| P3 | 路由层各自 `TaskManager()` / `VideoProcessor()`，绕过单例初始化；取消标志到不了工作线程 | 取消功能完全失效 |
| P4 | 工作线程收到取消后直接 `return`，不调用 `cancel_task` | 任务永久停在 processing，页面无限轮询 |
| P5 | 服务重启后 processing/pending 任务永远卡死，`uploads/` 残留孤儿文件 | 脏数据、状态不一致 |
| P6 | `create_app(config_override=...)` 的覆盖不生效（服务层直接读 `Config` 类属性） | 子模块集成路径配置无效 |
| P7 | task_id、frame 文件名未做格式校验，字符串拼接路径 | 路径穿越风险 |
| P8 | 每个候选帧在内存中保留全分辨率 BGR 图像（约 1.2GB / 200 帧 1080p） | 长视频 OOM |
| P9 | 视频被顺序通读两遍，第二遍不跳帧 | 长视频处理慢 |
| P10 | 前端无上传进度；刷新页面后进行中任务丢失；无失败任务展示 | 体验问题 |
| P11 | requirements 固定版本与实际环境（Flask 2.0.1 / numpy 2.0 / cv2 4.13）不符 | 全新机器装不起来 |
| P12 | 手机视频可能带旋转元数据，导出帧方向错误 | 训练图方向不对 |

## 3. 总体架构

保持三层分层，目录结构不变：

```
app/
├── __init__.py            # create_app 应用工厂 + Extractor 扩展 init_app
├── config.py              # Config 默认值（类属性）+ Settings 实例
├── extensions.py          # 【新】扩展装配：settings/TaskManager/VideoProcessor 生命周期
├── routes/                # 路由层：只做参数校验与 HTTP 序列化
│   ├── __init__.py        # frame_extractor_bp 蓝图
│   ├── main.py            # 页面 + /api/upload
│   ├── tasks.py           # 状态轮询/取消/下载/帧图片
│   └── history.py         # 历史列表/详情/删除
├── services/              # 业务层
│   ├── task_manager.py    # 任务记录 CRUD、状态机、持久化、启动恢复
│   ├── video_processor.py  # 后台线程工作流、事务编排、进度、ETA
│   └── frame_selector.py   # 智能选帧算法（采样/评分/稳定段/一致性门/分配）
├── utils/
│   ├── transaction.py     # FileTransaction + atomic_text_write/atomic_binary_write
│   ├── validation.py      # 【新】task_id 校验、文件名安全、帧数范围
│   └── exceptions.py      # 异常体系
├── static/  templates/    # 前端（结构沿用，补交互）
tests/                       # 【新】pytest
data/                        # 运行时数据（uploads/videos/frames/archives/tasks）
```

### 3.1 配置与扩展装配（修复 P6）

- `Config` 只保留默认常量。
- `Settings` 为普通 dataclass，字段 = Config 中的全部可配置项（新增
  `MAX_CONCURRENT_TASKS = 2`、`blur_floor = 40`、`stability_threshold = 0.82`
  等算法常量，统一集中在 config.py 顶部）；
  `Settings.from_overrides(overrides)` 以 `Config` 默认值为底、用覆盖字典生成实例。
- `create_app(config_override=None)`：
  1. 构造 `settings`；
  2. `app.config.from_object(settings)`（同时支持宿主系统用 Flask config 覆盖）；
  3. 调用 `ExtractorExtension.init_app(app, settings)`，把 `TaskManager(settings)`、
     `VideoProcessor(settings, task_manager)` 存入 `app.extensions['frame_extractor']`；
  4. 注册蓝图；
  5. `init_app` 末尾执行一次启动恢复（见 §6）。
- 路由统一通过 `current_app.extensions['frame_extractor']` 取服务对象，
  不再使用模块级单例。
- 工作线程在启动时绑定具体的 `settings` 与服务实例，不依赖 Flask 上下文。

### 3.2 子模块集成方式（README 同步更新）

- 方式一（应用工厂挂载子应用）：`create_app(config_override={'DATA_FOLDER': ...})`
  + `DispatcherMiddleware`。
- 方式二（蓝图注册，推荐）：宿主 app 调用
  `frame_extractor.init_app(app, settings)` 后 `register_blueprint(bp, url_prefix=...)`。
  未 init 直接访问蓝图路由时返回 500 并在日志给出明确错误。

所有 API 路径保持不变（见 §8），蓝图带 `url_for` 端点前缀，前端所有 URL
改用 `url_for` 注入的 JS 基础路径变量，确保挂在子路径下资源路径不错。

## 4. 智能选帧算法（frame_selector.py 重写）

输入：视频文件路径、目标帧数 N、是否智能模式。输出：`SelectedFrame(frame_idx, timestamp, score, reason)` 列表。

### 4.1 采样

- 候选数 `K = clamp(min(总帧数, max(N*10, 120)), N, 600)`。
- 候选索引在时间轴上等距：`np.linspace(0, total-1, K)`。
- 每个候选只保留：
  - 全指标计算用的 320px 灰度小图（≤ 120KB）；
  - 数值指标。**不保留全分辨率帧**（修复 P8，全程内存上限约 100MB 量级）。

### 4.2 单帧指标

- `sharpness`：Laplacian 方差（清晰度）；
- `brightness`：灰度均值；`contrast`：灰度标准差；
- `quality_score`：视频内 min-max 归一化后
  `0.6*清晰度 + 0.25*对比度 + 0.15*曝光分`，曝光分 = `1 - |亮度-128|/255`。
  权重在代码顶部命名为常量。
- 硬剔除：`sharpness < max(blur_floor, 全视频清晰度中位数*0.3)`。
  `blur_floor` 默认 40（实验室清晰画面通常 >100，运动模糊通常 <30）。

### 4.3 相邻关系与稳定段检测

- 相邻候选计算自实现 SSIM（320px 灰度，OpenCV 实现：均值/方差/协方差的
  统一滤波公式，常量 C1/C2，约 40 行；彻底移除 scikit-image，修复 P1）。
- `motion = 1 - ssim`。
- 稳定段：连续 ≥ `stable_window`（默认 4）个相邻对 SSIM ≥ `stability_threshold`
  （默认 0.82）的候选序列。段的两端各向内收一个候选，避免把过渡边缘帧选入。
- **自适应分流**：
  - 稳定段覆盖候选比例 ≥ 30%：按 §4.4 稳定模式选帧；
  - < 30%：判定为扫拍/移动视频，按 §4.5 扫拍模式；
  - 混合视频：稳定段内用稳定模式，段外时间窗用扫拍模式，名额按时长比例分配。

### 4.4 稳定模式（逐个停留 / 固定机位取放）

- 每个稳定段独立做一致性门：
  1. 段内以 SSIM 找 **medoid**（与其余帧平均相似度最高的帧）作模板；
  2. 计算每帧与 medoid 的相似度分布，门限
     `gate = max(0.55, median(sim) - 2*MAD(sim))`——阈值由本段数据自标定，
     手遮挡、异物入画、对焦糊帧因相似度低于 gate 被剔除；
  3. 不同比色皿外观不同，此门**只在同一稳定段内生效**，不跨段比较。
- 名额按段长度（时长）比例分配，最大余数法保证总数精确等于 N。
- 段内选择：先按时间把名额等距落位，每个落位取 ±1 邻窗内 quality_score 最高者。

### 4.5 扫拍模式（缓慢横移不停留）

- 时间轴等分为 N 个时间窗；
- 每窗评分 `window_score = quality_score - λ * 局部运动分`
  （局部运动分 = 与前后相邻候选的平均 motion；λ 默认 0.35），
  即在该窗中选"相对最稳且最清晰"的瞬间；
- 固定机位取放但停留很短的混合场景同样由此路径覆盖。

### 4.6 全局弱门与去重

- 全局弱门（只防空镜/黑屏/明显异物画面，不要求样品长得一样）：
  对每帧算 HSV 直方图与 Canny 边缘密度，与全部候选的中位数比较，
  仅当**颜色直方图相关 < 0 且边缘密度偏离中位数 > 3 倍 MAD** 两者同时成立才剔除。
- 近重复去重：结果按时间排序后贪心扫描，相邻 SSIM > 0.95 时保留 quality 更高者，
  被删名额从全局剩余高分候选（优先稳定段内）中按时间最均匀原则回补。

### 4.7 兜底链（保证任务不因算法严格而失败）

1. 门限过滤后候选不足 N：先按 0.5 步长逐级放松自适应门限，最多放松 3 级；
2. 仍不足：扫拍模式全视频均匀窗选；
3. 最终帧数 < N：任务仍可成功，只要 ≥ `min(3, N)`；
   result 中写 `warnings: ["仅选出 M 张高置信帧，建议检查拍摄稳定性"]`，
   前端结果页黄色警告条展示；
4. 可读帧为 0 / 视频无法打开：抛 `VideoCorruptError`，任务失败并回滚。
- 非智能模式（用户关闭开关）：跳过 §4.3–4.6，直接时间轴等距 N 帧。

## 5. 处理工作流与事务（video_processor.py 重写）

### 5.1 上传与启动（routes/main.py）

1. 校验 multipart 字段、扩展名（白名单）、文件非空；帧数 clamp 到 [1, 500]。
2. `task_manager.create_task()` 立即落一条 `pending` 记录（原子写）。
3. 文件流式保存到 `uploads/<task_id>/source.<ext>`：
   - 保存失败 / 大小为 0：`fail_task`、删除整个任务目录、返回 400。
4. 启动后台线程成功后立即返回 `202 {task_id}`；线程启动失败同样失败回滚。

### 5.1.1 并发控制

- `VideoProcessor` 内部持有 `threading.BoundedSemaphore(settings.MAX_CONCURRENT_TASKS)`
  （默认 2）。工作线程启动后先排队获取信号量；排队期间任务保持 pending，
  进度消息为"排队中，前方还有 X 个任务"（X 由等待计数给出）。
- 排队期间收到取消：置取消标志，线程不获取信号量直接结束，任务 → cancelled 并回滚。
- 信号量在工作线程 `finally` 中释放；终态记录与排队计数互不依赖。

### 5.2 工作线程阶段与进度

| 阶段 | 进度 | 状态 |
|------|------|------|
| 建工作目录、移动上传文件到 `videos/<task_id>/` | 3–5 | processing |
| 打开视频、读元数据 | 5–8 | processing |
| 采样分析（4.1–4.3） | 10–60 | analyzing |
| 选帧（4.4–4.7，纯内存计算，秒级） | 60–65 | analyzing |
| 定位提取：`grab()` 跳帧 + `retrieve()` 解码目标帧，命中最后一个目标即停止 | 70–92 | extracting |
| 写帧 JPEG → 生成缩略图 → 写 ZIP + metadata.json（先写 `.tmp` 再 rename） | 92–99 | packaging |
| complete_task 写 result（原子），事务 commit | 100 | completed |

- ETA：维护"已处理视频帧 / 耗时"的滑动平均速率，按剩余视频帧数估算，
  每 1s 最多落盘一次进度（减少 JSON 写放大）；提取阶段用 grab 速率估算。
- 写 JPEG 后校验返回值与文件大小，失败抛 `FrameExtractionError`。
- 缩略图：提取完成后从 `frame_0001.jpg` 缩放生成 320px 宽 `thumb.jpg`，
  工作线程不再持有全分辨率帧（修复 P8）。
- 旋转：打开视频时以 `getattr(cv2, 'CAP_PROP_ORIENTATION_META', None)`
  最佳努力读取方向，对提取帧做对应旋转/翻转；属性不存在或读取异常时静默跳过（P12）。

### 5.3 事务边界（utils/transaction.py 修复 P2）

- `atomic_text_write(path, text)` / `atomic_binary_write(path, data)`：
  同目录 `.tmp` + `os.replace`，替代当前签名错误的 `atomic_write`。
- `FileTransaction` 语义保持：注册的文件/目录，仅当成功 commit 才保留；
  异常或取消时在 `finally` 中全部容错删除（删失败只记日志，不二次抛错）。
- 注册内容：`frames/<task_id>/`、`videos/<task_id>/`、`uploads/<task_id>/`、
  `archives/<file>.zip.tmp`（ZIP 正式 rename 后改注册正式路径）。
- 成功 commit 后：保留帧目录、视频归档目录、ZIP；删除 `uploads/<task_id>/`。
- 取消：路由把 cancel 标志设到**本请求内的同一个 VideoProcessor 实例**
  （修复 P3）。线程在每个候选帧/每个提取帧循环点检查标志；
  检测到取消时抛内部 `TaskCancelled` 异常走统一回滚路径，
  并调用 `task_manager.cancel_task()`（修复 P4），状态 = cancelled。

### 5.4 任务状态机

```
pending → processing → analyzing → extracting → packaging → completed
   │          │             │            │            │
   └──────────┴─────────────┴────────────┴────────────┴──→ failed（任何异常）
                           任意阶段 ──→ cancelled（用户取消，统一回滚）
```

终态（completed/failed/cancelled）不可逆；对终态任务再发取消返回 200 幂等提示。

## 6. 启动恢复（修复 P5）

`TaskManager` 初始化（`init_app` 时同步执行一次，秒级）：

1. 加载 `tasks/*.json`；
2. 状态为 pending/processing/analyzing/extracting/packaging 的记录
   → 标记 failed，error = "服务重启导致任务中断，请重新上传"；
3. 按记录清理可能存在的 `frames/<id>/`、`videos/<id>/`、`uploads/<id>/`、
   未完成的 `archives/*.tmp`；
4. 扫描 `uploads/` 下没有对应任务记录的孤儿目录，直接清除；
5. 所有清理操作容错并记日志，单条失败不影响其他记录。

## 7. 前端（沿用 Tailwind 风格，补交互）

- 所有 fetch URL 改为由 `base.html` 注入
  `window.FE_CONFIG = {apiBase: "{{ url_for(...) }}"}` 或等价前缀，支持子路径挂载。
- 上传改 **XHR**：`upload.onprogress` 真实进度条（0–100%，含速率与"剩余上传时间"），
  上传完成后平滑切换到后端处理进度；断网/失败可重试，不残留选择的文件。
- 进度轮询：1s 起步，连续 10 次无进展退避到 3s；终态或离开页面清理定时器。
- 页面加载时读 `localStorage['vfe.activeTask']`：
  - 任务仍在跑 → 直接渲染处理中界面并恢复轮询；
  - 已 completed → 渲染结果页；failed/cancelled → 提示并清除。
- 结果页：有 `warnings` 时显示黄色警告条与文案。
- 历史页：展示 completed / failed / cancelled 三类终态记录
  （失败卡片显示原因、红色徽章，只提供"删除"，不显示下载/查看）；
  completed 保持现有缩略图、画廊、下载、删除。
- 画廊：懒加载、ESC/遮罩关闭（已有）保持；逐张下载保持。
- 手机交互复核：拖拽区在触摸端隐藏拖拽提示、数字输入与滑块联动、
  大图画廊限制并发（`loading="lazy"` 已有）。
- Toast、空态、加载态、错误态保持现有组件。

## 8. HTTP 接口（路径不变，行为微调）

| 方法 | 路径 | 变化 |
|------|------|------|
| GET | `/`、`/history` | 不变 |
| POST | `/api/upload` | 先建任务再存盘；202 |
| GET | `/api/task/<id>` | ETA 字段不变；可能返回 warnings |
| POST | `/api/task/<id>/cancel` | **修复**：真正取消 |
| GET | `/api/task/<id>/download` | 仅 completed，否则 404 |
| GET | `/api/task/<id>/frames`、`/frame/<file>`、`/thumbnail`、`/details` | 不变；全部加 UUID/文件名格式校验（P7），用 `send_from_directory` |
| GET | `/api/history` | 返回全部终态任务（含 failed/cancelled），带 status 与 error 摘要 |
| DELETE | `/api/task/<id>` | 容错清理 frames/videos/archive/记录，永远幂等成功 |

错误响应统一 `{error: string}`；413（超 500MB）由全局错误处理器返回中文 JSON。

## 9. 数据布局

```
data/
├── uploads/<task_id>/source.<ext>      # 成功后删除
├── videos/<task_id>/<id>_<safe>.mp4    # 原视频归档
├── frames/<task_id>/frame_0001.jpg ... # 训练图片
│                     └── thumb.jpg
├── archives/frames_<id8>.zip           # ZIP：帧图 + metadata.json
└── tasks/<task_id>.json                # 任务状态（原子写，临时文件 .tmp）
```

ZIP 内 `metadata.json` 字段沿用现有结构，新增 `warnings`、`selection_mode`
（stable/sweep/mixed/uniform）。

## 10. 依赖

- requirements 只保留：`Flask>=2.0,<4`、`opencv-python-headless>=4.8`、`numpy>=1.24`。
  现有代码的图像读写全部走 cv2，Pillow 一并移除；scikit-image、python-dateutil 移除。
- 验证当前机器（Python 3.9，Flask 2.0.1，cv2 4.13，numpy 2.0）可直接运行；
  不重装用户环境。

## 11. 测试计划（pytest）

单元测试：
- SSIM 自实现与恒等图/噪声图边界值；
- quality_score 归一化、模糊硬剔除；
- 稳定段切分（含首尾收一格）；
- medoid 一致性门：合成"清晰段 + 黑帧/遮挡帧"，断言遮挡帧被剔除；
- 扫拍模式：合成全程缓慢平移序列，断言输出时间均匀且落在低运动位置；
- 去重与兜底链：合格帧不足时逐级放宽，warnings 正确写出；
- FileTransaction：成功保留、异常全清、取消全清；原子写中断无半成品；
- TaskManager 状态机：取消必须到 cancelled、终态不可逆；
- 启动恢复：构造 processing 脏记录 + uploads 孤儿目录，执行恢复后断言全部清理；
- task_id/文件名校验拒绝穿越串；
- Settings 覆盖真正生效。

端到端（合成视频，cv2.VideoWriter）：
1. 正常视频：帧数、文件名序号、ZIP、metadata、缩略图全部正确；
2. 含运动模糊/遮挡段视频：选出的帧全部来自清晰稳定段；
3. 处理中取消：轮询得到 cancelled 且磁盘四类产物全部不存在；
4. 处理中"杀线程"后重新 init_app：任务变 failed 且无残留；
5. 上传损坏文件：400/失败任务，无残留；
6. 非智能模式：帧数严格等于 N 且时间等距。

真机验收：单测与端到端通过后，由用户提供 1–2 段手机实拍样片跑真实数据，
检查方向、清晰度、内容一致性与耗时；不达标只调算法常量，不改架构。

## 12. 风险与缓解

- 稳定段阈值在不同手机/光照下表现不一 → 阈值自标定 + 逐级放宽兜底，
  常量集中可调；
- OpenCV 无法读取部分手机机型的旋转元数据 → 最佳努力 + README 拍摄说明；
- 线程模式下极端并发（同时几十个 500MB 视频）会吃满 CPU/IO →
  本期限制：处理用全局信号量（默认 2 并发，超出排队 pending），文档注明；
- 浏览器 CDN 依赖 → README 写明离线本地化两行替换方法。
