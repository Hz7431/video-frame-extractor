# 算法与系统设计说明（Algorithm & System Notes）

本文档描述视频帧提取器从「上传视频」到「导出帧 / YOLO 裁剪图」全链路的算法细节、参数口径、关键判定规则，以及近期健壮性修复对应的实现位置。代码与本文档一一对应；默认取值见 `app/config.py`。

---

## 1. 总体数据流

```
上传视频 (mp4/avi/mov/...)
  └─ 方向校正（读取视频旋转元数据，避免二次旋转；无标签时内容级兜底）
       └─ Pass 1 候选采样：ffmpeg 单遍解码 + 双输出（全尺寸候选 / 320px 评分缩略图）
            └─ 智能选帧（清晰度 → 过曝惩罚 → 全局弱门 → 稳定段 → 一致性门 → 三模式分配）
                 └─ Pass 2 按选中帧号落盘 JPG（候选缓存直接改名，不再二次编码）
                      └─（可选）YOLO 裁剪：burn-in 求共识框 → 逐帧检测 → 套用共识几何 → 扩边 → 转正 → 落盘
```

关键约束：
- Pass 1 只保留 320px 灰度缩略图与标量指标，不缓存全分辨率帧；全分辨率帧只在 Pass 2 按选中序号读取一次，内存占用有上界。
- 所有落盘帧 / 裁剪图在交付时必须是**比色皿竖直、溶液在底部**的朝向；横向只是中间推理视角，不进入最终产物。

---

## 2. 方向校正（Orientation）

> 对应实现：`app/services/orientation.py`，调用点 `app/services/video_processor.py`、`app/routes/detect.py`。

### 2.1 问题背景
手机 / 相机常把画面以横屏存储，并在容器元数据里挂一个旋转标记（MP4 `side_data` rotation / display matrix、MOV `rotate` tag、图片 EXIF Orientation）。不同 OpenCV / FFmpeg 后端行为不一致：

- **自动校正型后端**：`retrieve()` 返回的帧已经是直立画面，`FRAME_WIDTH/HEIGHT` 报告的是互换后的显示尺寸；
- **未校正型后端**：返回原始存储帧，只通过 `CAP_PROP_ORIENTATION_META` 暴露标记，需要应用层手动旋转。

旧实现只读取 meta 标记并**无条件再旋转一次**。在自动校正型后端上，这等于把已经直立的竖帧又转了 90°，于是缩略图和落盘帧里比色皿变成横向躺倒（即反馈图 1 的现象）。

### 2.2 视频方向判定 `probe_video_rotation`

判定「是否还需要手动旋转」，步骤：

1. 读取 OpenCV meta 角度 `meta ∈ {0, 90, 180, 270}`（取不到记 0）。
2. 用 `ffprobe` 读取**存储**宽高 `(sw, sh)` 与旋转标记 `ff_rot`。
3. 若标记属于 90/270（会互换宽高）：
   - 比较 OpenCV 报告尺寸 `(cw, ch)` 与存储互换尺寸 `(sh, sw)`；
   - **已互换** ⇒ 解码器已自动校正 ⇒ 手动旋转 = `0`（不再二次旋转）；
   - **未互换** ⇒ 需要按标记手动旋转。
4. 180° 不改变宽高，无法从尺寸判断，信任 ffprobe / OpenCV 标记。
5. ffprobe 不可用时回退到 OpenCV meta 标记的保守判定。

角度约定沿用旧的 cv2 映射：`90 = 顺时针 90°`，`270 = 逆时针 90°`，`180 = 旋转 180°`；ffprobe 的 `-90` 仅用于判断是否存在 90/270 标记与读取存储尺寸，角度符号以 OpenCV meta 为准，避免两套符号约定冲突。

### 2.3 图片方向校正 `decode_image_bgr`
在线识别上传的图片先 `cv2.imdecode`，再用 Pillow `ImageOps.exif_transpose` 应用 EXIF Orientation；Pillow 缺失或图片无 EXIF 时回退原始解码结果。

### 2.4 落盘记录
任务 metadata 的 `video_info.rotation_applied` 记录本次实际施加的手动旋转角（`0` 表示解码器已自动校正、管线未再旋转），便于追溯历史横躺数据。

### 2.5 内容级方向兜底 `content_rotation`（无旋转标签的视频）
元数据可信时以元数据为准，但剪辑导出、录屏、转码后的视频经常**完全没有旋转标签，而画面里比色皿是躺着的**。此时只看元数据就会把横躺的比色皿原样交付。

`orientation.content_rotation()` 只看**一帧**（`cap.grab()+retrieve()` 首帧，不 seek），两步判定：

1. **廉价门控 `bright_region_aspect`**：比色皿画面是「暗背景 + 一个亮物体」，亮区列 / 行范围之比近似物体轮廓。竖置实测约 0.55、横置约 1.82；低于 `content_orientation_min_aspect`（默认 1.3）直接判定「不需要扶正」，**连检测器都不加载**；
2. **三视角检测**（`rotations=(0, 90, 270)`，单尺度，一次调用）：
   - 恒等视角出现**竖框**（宽高比 ≤ 1/1.15）⇒ 已经竖直，返回 `0`；
   - 旋转视角胜出（恒等视角检不出 / 置信度明显更低）⇒ 用该角度；
   - 恒等视角就是**横框** ⇒ 按框内亮像素列质心选 270 / 90，保证溶液落到下方（规则同 7.2）。

该兜底只在 `orientation == 0`（元数据未要求旋转）且 `content_orientation=True` 时执行；**额外旋转只作用于最终写出的帧与裁剪图**，候选评分与 ffmpeg 方向守卫不受影响。metadata / result 记录 `content_rotation`，并在 `warnings` 里追加提示；检测器任何异常都返回 `(0, '')`，绝不因方向判定让任务失败。

---

## 3. 候选帧采样（Pass 1）

> 对应实现：`app/services/video_processor.py`（Pass 1 / Pass 2），常量见 `config.py`。

- 候选密度随请求张数自适应，且**候选数不低于请求张数**（受总帧数与上限约束）：

  ```
  k = min(total_frames,
          max(requested, requested × candidate_multiplier, candidate_floor))
  k = min(k, candidate_cap, total_frames); k ≥ 1
  ```

  默认：`candidate_multiplier=10`、`candidate_floor=120`、`candidate_cap=600`。
- 候选序号用 `np.linspace(0, total-1, k)` 均匀铺开；Pass 1 对非候选帧只 `grab()` 跳帧，命中候选才 `retrieve()`。
- Pass 2 只对最终选中的帧号重新 `retrieve()` 原始分辨率帧，避免在内存里堆全分辨率序列。

### 3.1 帧质量评分 `score_candidates`
归一化后加权：

| 分量 | 权重 | 含义 |
| --- | --- | --- |
| Laplacian 清晰度 | 0.60 | 对焦是否清晰 |
| 对比度 | 0.25 | 画面层次是否可用 |
| 曝光度 | 0.15 | 过曝 / 欠曝惩罚 |

**过曝（高光裁剪）惩罚**：清晰度是拉普拉斯方差，传感器过曝时边缘被削平、噪声也被放大，过曝帧常常「看起来很锐」。因此每个候选额外记录 `clip_hi`（灰度 ≥ 250 的像素占比），评分时若某帧的 `clip_hi` 超过 `max(2%, 全片中位数 × 3)`，按超出比例线性扣分（最多 −50%）。这样「整片都过曝」不会误杀个别帧，而「只有这几帧过曝」会被明确降权。

### 3.2 全局弱门 `global_weak_gate`
- 灰度直方图 + Canny 边缘密度做稳健 MAD 离群检测，只剔除黑屏 / 纯背景 / 人脸等非样品画面；
- 当多数候选都异常（门限被极端值拉偏）时自动失效，不反杀正常帧；
- 再叠加清晰度下限 `blur_floor`（默认 40.0）。

---

## 4. 稳定段与一致性门

> 对应实现：`app/services/frame_selector.py`。

### 4.1 相邻帧相似度 `fill_pairwise_similarity`
灰度自实现 SSIM（11×11 窗）与「饱和像素色相直方图相关系数」取**较小值**：位置不变但溶液颜色变化（灰度 SSIM 看不出来）仍会打断稳定段。

SSIM 内核做了 uint8 直通优化：候选缩略图本来就是 uint8，直接用 `cv2.boxFilter(u8, CV_32F)` + `cv2.sqrBoxFilter` + 一次 `cv2.multiply(dtype=CV_32F)` 完成均值 / 方差 / 协方差，避免整幅转 float32。实测 1.895ms → 1.488ms/pair（1.27–1.6x），与旧 float 分支数值差 ≤ 2.4e-7；float 输入仍走旧分支，尺寸不匹配仍然抛 `ValueError`（防止 90/270 方向错配被静默接受）。

### 4.2 稳定段 `stable_segments`
- 相邻相似度连续 ≥ `stable_window`（默认 4）帧超过 `stability_threshold`（默认 0.82）判为一个稳定段；
- 段两端各收 1 帧作为边界缓冲；移动 / 变色过渡帧不进入稳定段集合。

### 4.3 段内一致性门 `consistency_filter`
- 以段内 medoid 帧为模板；
- 门限 = `max(下限, 中位数 − 2 × 1.4826 × MAD)`，自动剔除手遮挡 / 晃过 / 对焦糊帧，无需手工调参；
- 段过短时逐级放宽门限（0.55 → 0.45 → 0.35），保证至少保留 `min(3, 段长)` 张。

---

## 5. 三模式选帧与名额分配

> 对应实现：`SmartFrameSelector.select / _allocate / _pick_in_segment / _dedupe`。

### 5.1 模式判定
按稳定段覆盖到候选池的比例 `coverage`：

| 模式 | 条件 | 选帧来源 |
| --- | --- | --- |
| `stable` | coverage ≥ `stable_coverage_ratio`（默认 0.30） | 仅通过一致性门的稳定段成员 |
| `mixed` | 0 < coverage < 0.30 | 稳定段成员 + 扫拍补充其余槽位 |
| `sweep` | coverage = 0 | 全池「质量 − 运动惩罚」最高帧 |

### 5.2 段内名额分配 `_allocate`
大余数法按各段可用长度比例分配名额；段长为 0 时权重为 0，名额按比例分到其余段。

### 5.3 段内取帧 `_pick_in_segment`
- 在段内按均匀锚点铺开，每个锚点在 ±1 窗内取清晰度最高帧；
- **锚点去重补足**：短段或峰值聚集时，多个锚点可能落到同一帧；丢失的槽位用段内剩余帧按质量从高到低补足，保证整段贡献足额名额，而不是悄悄少给。

### 5.4 去重与回填 `_dedupe`
- 只对「两条分配路径重复选中的同一源帧号」去重；**同一停留段内的近似帧不做视觉去重**（同一样品多张照片是训练需要）。
- 回填优先级：先填首选池 `primary`，再填兜底池 `secondary`。
  - `stable` 模式：首选池 = 一致性门通过的稳定成员；**不用过渡 / 抖动帧回填**，不足就如实不足。
  - `mixed` / `sweep`：候选池整体作为回填池。

### 5.5 不足额交付口径
- 合格帧（通过全局弱门 + 清晰度下限的候选池）数量记入 `eligible_count`；
- 最终交付少于请求张数时，结果页、历史详情、ZIP `metadata.json` 均标注「目标 X 张，最多筛选出 N 张，合格候选共 M 张」；
- 完全筛不出可用帧才报错；关闭智能模式（均匀抽帧）或总帧数不足时，按视频实际帧数均匀交付。

---

## 6. YOLO 检测流水线

> 对应实现：`app/services/cuvette_detector.py`、`app/services/ort_detector.py`，调用点 `app/routes/detect.py`、`app/services/video_processor.py`。

### 6.1 预处理
- `scale_image` 按 zoom 缩放；`rotate_image` 按角度旋转；
- `letterbox` 等比垫灰到模型输入尺寸（保留长宽比，不拉伸）；
- `blobFromImage` 完成 BGR→RGB、`/255`、HWC→NCHW；
- 后处理把 letterbox 坐标反算回原图，再依次撤销 zoom 与旋转，最终框为**原图坐标**，并记录产生该框的视角与尺度。

### 6.2 TTA（测试时增强）视角网格
- 旋转视角 `ROTATIONS = (0, 90, 180, 270)`；
- 缩放尺度 `SCALES = (0.75, 1.0, 1.3, 1.7, 2.2)`；
- 视图按「先恒等、再同尺度旋转、最后缩放」的顺序排序，恒等视角优先，取景良好的画面只跑一次前向。

### 6.3 未检出自动兜底 TTA（本次修复重点）
默认 `enhance=False` 时只跑恒等视角 × 恒等尺度一次快速推理。这对「已经裁好、横置或目标占满画面」的回传裁剪图容易漏检（训练样本目标竖置、占比约一成，域偏移明显）。

规则（`auto_tta_on_miss`，默认开启）：
1. 首遍恒等视角 + 恒等尺度；
2. 若首遍无任何检出，自动补一轮轻量兜底：4 个旋转视角 × 兜底尺度 `tta_fallback_scales = (1.0, 0.75, 1.3)`；
3. 兜底结果与首遍结果合并，做跨视角同类 NMS 去重（见 6.4）；
4. 任务记录 `tta_rescued` 标记该图是否由兜底轮救回，便于排查。

`enhance=True` 直接跑完整 TTA 网格，不启用兜底短路。兜底开关与尺度均可在 `config.py` 调整；设 `auto_tta_on_miss=False` 可退回严格一遍推理。

### 6.4 跨视角去重 `dedupe_detections`
不同旋转 / 缩放视角可能重复框到同一物体。按类别分组，贪心按置信度排序，IoU ≥ 阈值（默认 `crop_iou_threshold=0.45`）的近重复框只保留最高置信度一条；不同类别不去重。

### 6.5 小框过滤
边长小于 `crop_min_side`（默认 32px）的框视为噪点跳过；`min_conf` / `max_det` 在检测结果之上再做置信度下限与数量上限过滤。

---

## 7. 裁剪扩边与转正

> 对应实现：`expand_box`、`orientation.rotate_crop / upright_landscape_crop`。

### 7.1 扩边 `expand_box`
按框自身宽高的 `margin` 比例四边外扩，裁剪到图像边界内；默认 `crop_margin=0.0`（严格按模型框），需要留白可调大。

### 7.2 裁剪转正规则 `rotate_crop`
- `auto`（默认）：竖图（高 ≥ 宽）保持不动；横图按溶液位置决定转向；
- 显式 `90 / 180 / 270`：始终按该角度旋转；`none / 0`：保持模型框原样。

**横图方向判定（`upright_landscape_crop`）**：目标竖置时溶液在底部；横置后溶液落在左边缘或右边缘。用亮像素列质心判断：

- 质心偏左（< 0.5）⇒ 溶液在左 ⇒ 逆时针 90°（270）转到下方；
- 质心偏右（≥ 0.5）⇒ 溶液在右 ⇒ 顺时针 90°（90）转到下方；
- 无明显亮信号时保守回退逆时针 90°。

> 旧实现对所有横图一律逆时针 90°，当溶液在右侧时会被转到上方；现在按溶液质心选择转向，保证溶液最终落在底部。

### 7.3 共识框：一个任务一套裁剪几何（`crop_consensus`）
实测真实比色皿素材（5 个任务、各约 20 帧、检测器为同一模型）：**框宽很稳（std 6.7–8.5px），但上边缘乱跳（y1 std 108–187px、高度 std 85–160px）**——检测器有时框整支比色皿，有时只框液面。与中位框的 IoU：min 0.23 / p10 0.37 / 中位 0.75。结果是同一样品的 20 张裁剪图有 **20 种不同尺寸**，训练时同一物体的尺度忽大忽小。

而「与中位框一致（IoU ≥ 0.35）的框的并集」高度在 5 个任务间高度一致（802 / 810 / 807 / 840 / 818px），说明**完整比色皿就是这么大**，只是检测器时准时不准。于是：

1. **Burn-in**：前 `crop_consensus_samples`（默认 5）帧只检测、先不写盘，把框攒起来；
2. **求共识框**：每类取各帧最高置信度框 → 中位框 → 与中位框 IoU ≥ `crop_consensus_iou`（默认 0.35）的框求**并集**；不足 3 帧一致则放弃共识（退回逐帧框）；
3. **套用**：之后每帧自己的框只要与共识框 IoU ≥ `crop_consensus_snap_iou`（默认 0.15）就**改用共识框**裁剪；明显不重叠（换了物体 / 画面真的动了）则保留自己的框。

两个阈值分工不同：**严格阈值决定「哪些框有资格定义共识」，宽松阈值决定「哪些帧采纳共识」**——只框液面的帧与整支比色皿 IoU 约 0.25，不足以塑造共识框，但足以证明是同一个物体、应当裁成同一几何。

代价与收益（真实视频，20 帧 + 裁剪）：因为 burn-in 用的是这些帧本来就要做的检测，**额外推理为 0**，整任务 +0.11s（8.22s → 8.33s）；裁剪几何从 **20 种 → 1 种**（全部 803×315，覆盖整支比色皿、竖直、溶液在底部）。`crop_meta` 记录 `consensus / consensus_boxes / consensus_frames`，可关闭（`crop_consensus=False`）退回逐帧框。

---

## 8. 结果统计与 metadata 字段

任务 / 识别记录中与算法相关的主要字段：

| 字段 | 含义 |
| --- | --- |
| `video_info.resolution` | 显示分辨率（已校正后） |
| `video_info.rotation_applied` | 管线实际施加的手动旋转角 |
| `video_info.content_rotation` | 内容级方向兜底追加的旋转角（0 = 未触发） |
| `frames.count` / `frames_requested` | 实际交付帧数 / 请求帧数 |
| `selection_mode` | `stable` / `mixed` / `sweep` / `uniform` |
| `eligible_count` | 通过质量 / 稳定门控的合格候选数 |
| `warnings` | 不足额、门控失效、内容扶正等提示 |
| `detections[].rotation / .scale` | 产生该框的 TTA 视角与尺度 |
| `tta_rescued` | 该图是否由未检出兜底 TTA 救回 |
| `skipped_small / filtered` | 小框跳过数 / 置信度或数量上限过滤数 |
| `crop.consensus` / `consensus_boxes` / `consensus_frames` | 是否启用共识框 / 每类共识框坐标 / 采纳共识框的帧数 |

---

## 9. 关键配置项（`app/config.py`）

| 配置 | 默认 | 说明 |
| --- | --- | --- |
| `default_frame_count` | 20 | 默认请求帧数 |
| `min_frames` / `max_frames` | 1 / 500 | 请求帧数合法区间 |
| `blur_floor` | 40.0 | 清晰度下限 |
| `stability_threshold` | 0.82 | 稳定段相似度阈值 |
| `stable_window` | 4 | 稳定段最小连续帧数 |
| `candidate_floor` | 120 | 候选数下限 |
| `candidate_multiplier` | 10 | 候选数相对请求数的倍率 |
| `candidate_cap` | 600 | 候选数上限 |
| `stable_coverage_ratio` | 0.30 | stable / mixed 覆盖比分界 |
| `motion_penalty` | 0.35 | sweep 模式运动惩罚系数 |
| `crop_conf_threshold` | 0.35 | 检测置信度阈值 |
| `crop_iou_threshold` | 0.45 | NMS / 去重 IoU 阈值 |
| `crop_margin` | 0.0 | 裁剪外扩比例 |
| `crop_min_side` | 32 | 小框最小边长 |
| `auto_tta_on_miss` | True | 未检出是否自动兜底 TTA |
| `tta_fallback_scales` | (1.0, 0.75, 1.3) | 兜底 TTA 使用的尺度 |
| `content_orientation` | True | 无旋转标签时是否做内容级方向兜底（2.5） |
| `content_orientation_min_aspect` | 1.3 | 亮区宽高比低于该值直接判定「已竖直」，不加载检测器 |
| `crop_consensus` | True | 是否启用共识框统一裁剪几何（7.3） |
| `crop_consensus_iou` | 0.35 | 哪些框有资格定义共识框 |
| `crop_consensus_snap_iou` | 0.15 | 哪些帧采纳共识框 |
| `crop_consensus_samples` | 5 | burn-in 帧数（同时是共识框的证据量） |
| `max_concurrent_tasks` | 2 | 同时处理的任务数；复测 4 视频 2 并发 19.53s、3 并发 19.55s，瓶颈在核显解码，提高并发无收益 |
| `ffmpeg_sampling` | True | 候选帧采样走 ffmpeg 单遍（失败自动回退 OpenCV） |
| `ffmpeg_hwaccel` | True | ffmpeg 采样时优先尝试 Intel QSV 硬解（`hevc_qsv` / `h264_qsv`） |
| `VFE_ORT_THREADS`（环境变量） | `max(1, min(4, cpu//2))` | onnxruntime CPU 推理线程数；实测 4 线程约 139ms/帧，8 线程约 249ms/帧（超线程反而更慢） |
| `VFE_FORCE_CPU`（环境变量） | 未设置 | 设为 `1` 时强制使用 CPU 推理，不启用 DirectML |
| `keep_source_video` | True | 成功后是否保留源视频；保留才能「重新处理」，代价是磁盘占用 |

---

## 10. 本次健壮性修复对照

| 反馈问题 | 根因 | 修复 | 涉及文件 |
| --- | --- | --- | --- |
| 提取帧 / 缩略图里比色皿横向躺倒 | 解码器已自动应用旋转元数据，管线又按 meta 二次旋转 90° | 新增方向探测：对比 ffprobe 存储尺寸与 OpenCV 报告尺寸，已互换即判定已校正，手动旋转置 0；图片走 EXIF 校正 | `services/orientation.py`、`services/video_processor.py`、`routes/detect.py` |
| 指定帧数后不能按数量裁剪 | 候选密度受倍率 / 上限挤压；短段锚点去重后槽位丢失；回填池口径不清 | 候选数下限不低于请求数；段内锚点去重后按质量补足；回填分首选 / 兜底池并记录合格候选数 | `services/frame_selector.py`、`services/video_processor.py` |
| 已裁剪的图片回传在线识别识别不出 | 默认仅恒等视角 + 恒等尺度，横置 / 近满幅裁剪图域偏移漏检 | 首遍无检出自动补多角度 + 多尺度兜底 TTA，跨视角 NMS 去重，记录 `tta_rescued` | `routes/detect.py`、`services/video_processor.py`、`services/cuvette_detector.py` |
| 横图裁剪可能被转到溶液朝上 | 旧规则对横图一律逆时针 90° | 按亮像素列质心选择 CW / CCW，使溶液落到下方 | `services/orientation.py` |
| 服务重启后任务失败且必须重新上传 | 恢复逻辑把源视频一并清理；事务回滚范围过大；debug reloader 会重启进程打断在跑任务 | 清理只删帧目录与归档临时文件；事务只回滚 `frame_dir`；新增一键「重新处理」（单任务 / 整批）；`run.py` 默认关闭 DEBUG reloader | `services/task_manager.py`、`services/video_processor.py`、`routes/history.py`、`static/js/history.js`、`run.py` |
| 帧提取太慢（单视频约 34s，多视频并发时 144s/视频） | 管线解码两遍（Pass 1 打分 + Pass 2 回读编码）；HEVC 逐帧 seek 极慢；推理线程数未调优 | 解码代价探测 + 候选帧 JPEG 缓存，Pass 2 改为文件重命名；ORT 线程调优与 `blobFromImage` 前处理；并发 3 → 2 | `services/video_processor.py`、`services/ort_detector.py`、`services/cuvette_detector.py`、`config.py` |
| 评分阶段白读 200+ 张全尺寸 JPEG（2.34s） | 采样只输出全尺寸候选，评分又整张读回再缩小 | ffmpeg 双输出：同一进程同时写全尺寸候选与 320px 缩略图，评分只读缩略图（11.7） | `services/ffmpeg_sampler.py`、`services/video_processor.py` |
| 短视频比长视频还慢 | QSV 有 ~1.9s 一次性初始化，短片硬解反而更慢 | 按「帧数 × 像素」估算代价自适应选择解码器顺序（11.8） | `services/ffmpeg_sampler.py` |
| 无旋转标签的视频里比色皿横躺 | 方向判定只信元数据；剪辑 / 转码后的视频没有标签 | 内容级方向兜底：亮区宽高比门控 + 三视角检测 + 溶液质心定方向（2.5） | `services/orientation.py`、`services/video_processor.py` |
| 同一任务 20 张裁剪图有 20 种尺寸 | 检测器有时框整支比色皿、有时只框液面，上边缘乱跳 100–400px | 共识框：burn-in 攒框求并集，之后重叠的帧统一用同一几何（7.3） | `services/video_processor.py` |
| 过曝帧因为「边缘锐利」被优先选中 | 清晰度指标对高光裁剪不敏感 | 记录 `clip_hi` 并按超出比例扣分（最多 −50%）（3.1） | `services/frame_selector.py` |
| 梯度图里比色皿大小不一（15/30 明显更矮） | 共识框上线前提取的任务，裁剪图混着「整支比色皿」与「只框液面」两种几何，取中间那张等于抽奖 | 两步补救：先在同任务已有裁剪图里挑几何匹配的（0 推理），没有才回原帧取**最高框**重裁；渲染改为纯几何归一（12.3） | `routes/gradient.py`、`services/batch_gradient.py` |
| 面板等大了，比色皿仍不一样大、底部不齐 | 对齐对象是**照片**而不是**比色皿**；液柱占皿体的比例各不相同（弯月面、反光、检测框留白），按液柱对齐时皿体宽高自然不同 | 整支比色皿对齐 `align='cuvette'`（默认）：定位**玻璃皿体**（亮度 + 梯度 + 液柱掩码）→ 统一皿体宽度 → 统一可见高度（≤10% 纵向校正，仍更高则裁顶）→ 底边同一基线；并自动改用同一视频中**皿体完整**的裁剪图（12.4） | `services/gradient_body.py`、`services/gradient.py`、`services/batch_gradient.py`、`routes/gradient.py`、`static/js/gradient-batch.js`、`templates/detect.html` |
| 其他颜色染料（亚甲蓝等）定位不到比色皿 | 分割规则 `R − B > 40` 只认暖色 | 新增 `liquid_mode='saturated'`（按饱和度分割 + 按宽度剪掉底部辉光），界面「溶液颜色」可选（12.4） | `services/gradient.py`、`templates/detect.html` |
| 梯度弹窗改选项看不到效果 | 只有「生成」按钮，生成后才出图 | 新增 `POST /api/gradient/preview`（不落盘、返回 data URL）与 350ms 防抖 + token 防串的实时预览（12.5） | `routes/gradient.py`、`static/js/gradient-batch.js`、`templates/detect.html` |
| 「重新识别并裁剪」报没有可用图片 | `cv2.imread` 打不开含中文的路径（项目根 `G:\训练数据`） | `_read_bgr()` 改为 `open()` + `cv2.imdecode`（12.6） | `services/batch_gradient.py` |

### 10.1 验证情况
- 真实样本（13 段 1080×1920 竖屏视频）方向探测全部判定 `manual_rotation=0`，端到端落盘帧为 1080×1920 竖屏、比色皿竖直；请求 10 张在 stable 模式下足额交付。
- 内容方向兜底：把一段 600 帧无标签视频物理转 90° 后实测，`content_rotation=270`、落盘帧 1920×1080 竖直、裁剪图 433×230 竖直、警告正确，耗时 4.89s。
- 共识框：真实视频 20 帧裁剪几何从 20 种收敛为 1 种（803×315，整支比色皿、竖直、溶液在底部），耗时 +0.11s。
- 梯度图（真实批次 11 个视频）：补救后 11 张面板 aspect **0.27–0.30（跨度 0.033）**，补救耗时 0.38s、0 次推理；`POST /api/gradient/preview` 首次 2.02s、第二次 0.17s，`align=fit / none` 均 200。
- 整支比色皿对齐（同一真实批次，`align=cuvette` 默认）：11 张面板全部检出皿体（`body_aligned=11 / content_fallback=0`），单元格 133×400、画布 1651×505；`body_cropped=2`（顶部高出 4–6%，已裁齐）、`body_stretched=9`（纵向校正 ≤10%）、`body_padded=0`；渲染后 11 支比色皿**等宽、等高、底边同线**，皿口完整可见。自动选图把 11 张面板的皿体高宽比从 2.32–3.84 收敛到 **3.23–3.76**。
- 桌面端（C# / WPF）移植结果与网页端**逐图一致**：选中同一批 11 个裁剪图，`body_aligned=11 / cropped=2 / padded=0 / stretched=9`，画布 1651×505。
- 测试套件：`pytest tests/` **529 passed / 2 skipped**（含方向、选帧、TTA、裁剪集成、识别任务、路由回归）；`tests/test_gradient_body_alignment.py`（整支等宽等高、最高者裁顶不补空白、液柱模式保留、选图偏好完整皿体）、`tests/test_gradient_alignment.py`（面板级 fit / fill / none 与内容级对齐）、`tests/test_gradient_panel_rescue.py`（两步补救 + CJK 读图）、`tests/test_gradient_preview_ui.py`（实时预览 + 默认模式 + 溶液颜色下拉）。

---

## 11. 提速：解码代价探测 + 候选帧缓存（单遍解码）

> 对应实现：`VideoProcessor._worker`（探测与 `_cand` 缓存两个分支）、`services/ort_detector.py`。

### 11.1 旧流程的瓶颈
旧管线要解码两遍：Pass 1 用 `grab()` 扫全片给候选帧打分，Pass 2 再回到选中帧位置重新解码并编码落盘。实测真实负载（HEVC Main、2260 帧、240fps、1080×1920、约 43MB）：

| 操作 | 实测耗时 |
| --- | --- |
| 整段 `cap.grab()` 扫一遍 | 9.53s（4.22ms/帧） |
| 顺序 grab + retrieve 200 候选 | 17.44s |
| **按帧 seek 取 200 帧** | **121.59s**（HEVC seek 需从上一个关键帧重解，判定为死路） |
| JPEG q95 编码 / 解码 | 6ms / 8.8ms 每帧 |
| YOLO 单帧推理 | cv2.dnn 192ms；onnxruntime 4 线程 139ms；8 线程 249ms |

结论：**第二遍解码（尤其走 seek）才是主要耗时**，而缓存一帧 JPEG 只要 6ms。模型输入固定 `batch=1`，无法批处理，只能从解码与线程下手。

### 11.2 新流程
1. **探测解码代价**：新开 capture，对前 30 帧 `grab()` 计时得到单帧解码耗时，再重开 capture 复位；
2. **比较两种策略**：估算 Pass 2 代价（选中帧数 × 解码耗时 × seek 惩罚）与缓存代价（候选帧数 × 编码耗时）；
3. 若 `Pass 2 代价 > 缓存代价 × 1.3`，则在 Pass 1 顺带把每个候选帧按配置质量（默认 q95）写入 `frames/<task_id>/_cand/<idx>.jpg`；
4. 筛选完成后，选中帧用 `os.replace` 直接改名为最终文件名（**不再二次编码**），其余缓存删除，`_cand` 目录清空；
5. 裁剪图从提升后的 JPEG 解码得到（q95 → q95 往返，对训练数据可忽略），省掉一次全分辨率解码；
6. **回退**：探测判定 Pass 2 更便宜，或缓存文件缺失时，走原来的两遍解码路径，行为与旧版完全一致。

### 11.3 实测收益（真实视频，20 帧 + 裁剪）

| 场景 | 旧 | 新 |
| --- | --- | --- |
| 单视频 | 约 34s | **15.6s** |
| 2 并发 | 约 144s/视频 | **12.8s/视频**（整批 25.6s） |
| 3 并发 | 约 144s/视频 | 13.3s/视频（整批 39.9s） |
| 11 视频整批 | 约 26 分钟 | **约 2.4 分钟** |

并发默认保持 2：复测 4 个真实视频，2 并发 19.53s、3 并发 19.55s（≈4.9s/视频），两者已无差别——瓶颈是核显解码而不是线程数，所以不再靠降低并发换速度。

### 11.4 推理侧调优
- `ort_detector._ort_threads()`：默认 `max(1, min(4, cpu//2))`，可用环境变量 `VFE_ORT_THREADS` 覆盖；8 线程实测比 4 线程慢约 80%，故不按核数给满。
- 前处理改用 `cv2.dnn.blobFromImage`（一次完成缩放 / 归一化 / 通道重排），替代原来的 `cvtColor + astype + transpose`。
- `cuvette_detector.py` 增加 onnxruntime 后备后端，在没有 ORT 的环境退回 `cv2.dnn`。

### 11.5 GPU 推理（DirectML）：为什么之前「检测不到显卡」
代码本身一直支持 GPU（`services/accel.py` 会枚举显卡、跑基准并选择 `DmlExecutionProvider`），
真正的原因是**装的 onnxruntime 是纯 CPU 轮子**：`onnxruntime.get_available_providers()`
只返回 `Azure / CPU`，`accel.probe()` 因此判定「无 GPU」并落到 CPU 引擎。

- 修复：改用 `onnxruntime-directml`（Windows 10+ 走 DirectX 12，不需要 1.5GB 的 CUDA 运行库），
  装好后可用 provider 变为 `['DmlExecutionProvider', 'CPUExecutionProvider']`，启动探测自动选用 GPU；
- 实测（MX450，640×640 单帧）：CPU 约 198ms/帧，DirectML **约 21ms/帧（≈7.4 倍）**；
  整任务里 YOLO 阶段从 2.9s 降到 0.7s；
- 兜底：`accel.probe()` 只有在「DML 基准快于 CPU 基准」时才选 GPU，否则继续用 CPU（4 线程 / INT8），
  显卡不可用、驱动异常都不会让任务失败；`VFE_FORCE_CPU=1` 可强制 CPU；
- 说明：MX450 的 NVDEC（CUDA 硬解）在这台机器上不可用——`nvidia-smi` 显示 `CUDA Version: N/A`，
  ffmpeg 的 `hevc_cuvid` 直接报 `not supported`，所以**解码加速走 Intel QSV 而不是 NVDEC**（见 11.6）。

### 11.6 ffmpeg 单遍候选采样（当前主路径）
OpenCV 的 `grab()` 要把整段 HEVC 全部熵解码一遍，再对候选帧 `retrieve()` 转 BGR、自己写 JPEG；
ffmpeg 可以在一个进程里完成「解码 + 选帧 + 编码」，实测差距很大（同一段 2260 帧 HEVC）：

| 采样方式 | Pass 1 耗时 |
| --- | --- |
| OpenCV grab + retrieve + 写 JPEG | 约 20s |
| ffmpeg 软件解码 + select + JPEG | 约 11s |
| ffmpeg + Intel QSV 硬解（`hevc_qsv`） | **约 6.6s** |

实现（`services/ffmpeg_sampler.py` + `VideoProcessor._sample_with_ffmpeg`）：
1. 按 `step = round(total / k)` 生成 `select='not(mod(n\,step))'`，`-fps_mode passthrough` 顺序输出，
   第 i 个文件对应帧号 `i × step`，因此索引与时间戳完全可推；
2. 先试硬件解码器（`hevc_qsv` / `h264_qsv`），失败则记入「不可用」缓存并改用软件解码，
   两者都失败或输出数量不足（< 期望的 60%）时返回 `None`；
3. **方向守卫**：ffmpeg 会自己按容器旋转标签转正，所以第一帧必须与 OpenCV 解出来的同一帧
   逐像素一致（尺寸 + 160×160 灰度平均差 < 4），不一致就整批作废并回退 OpenCV 路径——
   这样绝不会因为两条解码路径的方向差异把比色皿写横；
4. 候选 JPEG 直接作为 `_cand` 缓存，Pass 2 只需 `os.replace` 改名，不再二次编码；
5. 进度按输出文件数轮询上报，取消时直接 kill 子进程；全程有超时保护。

实测整任务（20 帧 + 裁剪，真实视频）：**27.8s → 9.8s**（其中 GPU 贡献约 2s、ffmpeg 采样贡献约 4s，
OpenCV 路径自身约 13s）。配置项 `ffmpeg_sampling` / `ffmpeg_hwaccel` 可分别关闭快速路径与硬解。

### 11.7 双输出：评分只读 320px 缩略图
上一版 ffmpeg 只写全尺寸候选 JPEG，评分阶段又把这些 1080×1920 的图**整张读回来缩到 320px**——206 张 × 11.3ms = 2.34s 纯解码浪费。现在同一个 ffmpeg 进程用 `filter_complex` + `split` 同时写两套文件：

- 全尺寸候选（q95，最终交付用）；
- `small_dir` 下的 320px 缩略图（`scale=...:flags=area`，仅评分用）。

评分阶段只读缩略图，`select()` 结束后整个 `_small` 目录删除。多花约 0.07s 编码，**省掉约 2.2s 解码**；缩略图数量与候选不一致时自动忽略缩略图、退回全尺寸评分（不会算错）。`extract_candidates` 的返回契约不变（仍是 `[(idx, path)]`）。

### 11.8 自适应解码器顺序（短视频走软解）
QSV 有约 **1.9s 的一次性设备 / 会话初始化**，之后每像素帧约 0.58ns；软件解码没有初始化成本但每像素帧约 1.3ns。按「帧数 × 像素」估算两者总代价，只有软件明显更便宜（`sw < hw × 0.6`）才把软解排在前面：

| 场景 | auto | 强制硬解 | 强制软解 |
| --- | --- | --- | --- |
| 300 帧短片 | **1.65s** | 2.90s | — |
| 2260 帧长片 | **5.14s**（QSV） | — | 7.68s |

`prefer_software(total_frames, pixels)` 是单调的（帧数越多越倾向硬解），并留 0.6 的安全余量，机器不同也不会选到明显更慢的路。硬解失败或输出不足时统一「擦除输出 → 尝试下一个解码器」，不再直接放弃整条快速路径。

### 11.9 已验证的死路（不要重试）
| 尝试 | 结果 |
| --- | --- |
| 管道传 rawvideo（不落 JPEG） | 14.27s（管道阻塞 + 转换开销） |
| 按关键帧突发采样 | QSV 每进程 ~1.9s 初始化，10 次 seek 共 19.4s；软解串行 5.36s / 4 并行 4.56s，均不如 4.63s 基线 |
| QSV 按关键帧分块并行 | x2 6.50s、x4 10.24s（多进程抢同一核显） |
| 软解分块并行 | x2 11.12s、x4 17.98s |
| `-hwaccel qsv`（不加 `hevc_qsv` 解码器） | rc=1：`Device type qsv needed for codec hevc_qsv` |
| `-skip_frame nonref` / `bidir` / `nokey` | QSV 无收益（4.58–4.63s）；`nonref` 直接 rc=1 |
| `-frame_pts 1` 试图拿源帧号 | 输出名仍是 0..N，无法做索引映射 |
| ONNX 批处理 | 模型输入固定 `[1,3,640,640]`，不支持 batch |
| SSIM 缩到 160px | 与 320px 相关系数 0.997，但系统性偏低（均值 −0.024、最大 0.11）会改变阈值判定 |
| SSIM 批量向量化（堆叠后一次滤波） | boxFilter 缓存局部性变差，实测 0.8x 反而更慢（已撤回） |

### 11.10 当前实测速度（真实视频，20 帧 + 裁剪，含共识框）
| 阶段 | 耗时 |
| --- | --- |
| ffmpeg QSV 整段解码 + 双输出 | 约 4.6–5.0s（地板，HEVC 2260 帧） |
| 评分（读 320px 缩略图 + SSIM） | 约 0.9s |
| YOLO 20 帧（DirectML）+ 裁剪 | 约 0.7s |
| **整任务** | **8.1–8.5s**（上一轮 9.76s；最初 34s） |

共识框带来的 +0.11s 已在其中（见 7.3）。

---

## 12. 浓度梯度图：比色皿同宽、底边对齐 + 实时预览

### 12.1 问题：条带参差
用户实测 11 个视频的批次（`0/5/10/15/20/30/50/100/150/200/250.mp4`）：9 张代表图约 **215×760（aspect 0.28，整支比色皿）**，而 15.mp4 = 214×443、30.mp4 = 205×423（**aspect 0.48，只框到液面**）。根因不是渲染器，而是**这些任务是在共识框（7.3）上线之前提取的**：同一个任务的 60 张裁剪图里混着「整支比色皿」和「只框液面」两种几何（实测 0.mp4：`216x761 ×3`、`231x435 ×2`、`224x766 ×2`…），「取中间那张」等于抽奖。

### 12.2 已验证的死路（不要重试）
| 尝试 | 结果 |
| --- | --- |
| 在**紧裁剪面板内**再做 YOLO 检测来对齐 | 恒等视角 **0/11 命中**（模型训练域是整帧，紧裁剪是域外）；TTA 兜底返回垃圾宽框，cell 变成 320×400（aspect 0.8），总宽 1592 → 3708，耗时 **22.25s**（11 面板 × 10 视角 × ~0.2s CPU） |
| 重新检测后取「与中位框 IoU ≥ 0.35 的框的并集」 | aspect 跨度 **0.13–0.20**（3/5/9/15 帧采样都一样），比流水线自带的裁剪图还差 |
| 用检测框的**最高置信度** | 同一静态样品上时准时不准，aspect 0.30–0.66 |

### 12.3 两步补救（先免费，再推理）
`app/routes/gradient.py::_upgrade_wide_panels`：以各面板 aspect 的**中位数**为基准，aspect > 1.35 × 中位数的面板视为「被截断」，按代价从低到高补救：

1. **改用同一视频里几何匹配的已有裁剪图**（`batch_gradient.best_stored_crop`）：只读 JPEG 头（不解码、不推理），在 60 张裁剪图里挑 aspect 最接近基准的一张（并列时取离目标序号最近的）。实测 15.mp4 / 30.mp4 都命中，**0.38s 完成、0 次推理**；
2. **都没有才回到原帧重新检测**（`detect_and_crop_full`）：在 9 帧上各跑一次恒等视角检测，取**最高的那个框**——检测器「只框液面」的框更矮，最高框即整支比色皿。实测 11 个任务 aspect **0.27–0.30，跨度 0.03**，与流水线共识框裁剪结果一致（并集规则是 0.13–0.20，见 12.2）。

补救结果会写进响应的 `upgraded[]`（`task_id / video_filename / reason`），弹窗预览区直接显示「N 个已重新裁剪」。

### 12.4 整支比色皿对齐：等宽、等高、底边同线（`app/services/gradient_body.py` + `gradient.py`，`align='cuvette'`，默认）

**为什么液柱对齐不够。** 第一版内容级对齐以**液柱**为基准：统一液柱宽度、把液柱底边放到同一基线。用户放大后指出「比色皿大小还是不一样」——液柱占皿体的比例各不相同（弯月面、反光、检测框留白），液柱等宽时**玻璃皿体**的宽高自然不同。**对齐的对象必须是整支比色皿。**

**算法（只用 numpy，无推理）：** 一根比色皿的外轮廓由左壁、右壁、皿底三样决定，三者各自独立测量——不靠“内容密度”，也不只看液柱。

1. **背景**：2% 边框的中位亮度，每张图自适应。不能用盒子四角的亮度：液体填满盒子时四角也是液体，会把自己的液体当背景抠掉。
2. **横向 `measure_body`**：列亮度剖面 Otsu（64 bin）得到粗框 → 在竖直边缘强度剖面上取**一对**峰：分别落在最亮列左右两侧、间距在粗框的 0.55–1.10 倍内、两端边缘强度之和最大。液体很亮时液体自身的边界比玻璃壁更强，单边“最近强边缘吸附”会吸到液体边界上把皿体量窄 10–15%，成对约束把它排除在外；成对失败才退回 ±8px 单边吸附。
3. **纵向**：内容行（亮度 > 背景 + 16 ∪ 颜色掩膜）在框内的最长连续段（不足 25% 图高则取整图高）。
4. **皿底 `_floor_row`**：框内列均亮度剖面从皿体亮度落到底座亮度（`bg + 0.45 × (body − bg)`）的最后一行的下一行。裁图下方留多少底座都不影响它——这是所有皿底能落在同一条线上的原因。
5. **水平中心**：液柱列质心（液柱宽 ≥ 框宽 35%），一侧留白多也推不动皿体。
6. **公共比例**：同一支皿出现在整批每张图里，所以高宽比属于批次——取各面板 `(floor − top) / width` 的中位数作 `reference_ratio`。`plan_geometry` 由此定 `target_h = cell_h − 2% − 2.5%`、`target_w = target_h / reference_ratio`。
7. **`resolve_box`**：宽用测量宽（被裁边时按 `(floor − top) / reference_ratio` 反推），底 = 皿底，顶 = 测到的内容顶（**不往皿口上方凭空补背景**，否则会在皿体上方画出一条黑带），中心 = 液柱质心。
8. **`body_cell`**：只裁盒子本身，不贴整张裁剪图；缩放到**恰好 `target_w × target_h`**（两方向独立，`StretchMax = 0.60` 限幅），居中、底贴 `cell_h − pad_bottom`。因此每支皿体可见宽高一致、底边同线。
9. **液面对齐 `liquid_surface_row` + `_warp_vertical`**（默认开启，`surface=False` 可关）。每支装液量略有差别，液面是读者比较的第二条线。检测：盒内列均亮度剖面做滑动平均，在 8%–94% 高度范围内取**最大的正向阶跃**（暗空气 → 亮液体），阶跃幅度须 ≥ 0.18 倍剖面极差，否则视为没有可靠液面（空管、纯暗液、整盒都是液体）。对齐：把液面行映射到批次中位数比例 `reference_surface` 的位置，用分段线性重采样——液面以上（空气）和以下（液体）各自线性重映射，皿口和皿底的行**完全不动**；单面板移动量上限为皿体高度的 12%，避免个别面板把玻璃拉变形。这一步只改画面位置，**不改颜色、不改液柱粗细**。
10. **抠底 `_tube_mask`**：以整图 2% 边框亮度为基准，外圈 6% 按 `(亮度 − bg − 4) / max(14, 0.3 × (p92 − bg))` 淡出，内部强制不透明（暗玻璃内腔与皿口属于物体本身），再做 3×3 盒式模糊。裁边带进来的一两像素底座被抠掉，深色边框不会进成品，白底导出也干净。

**为什么不再按“最矮皿体 × 1.1”定高度。** 早先按「最矮 × 1.1」定 `target_h`，会让较矮的皿体补空白——那正是「看起来不一样大」。现在 `target_h` 由单元格高度直接给出，每个面板都缩放到同一尺寸：更高的皿体整体缩小（内部有 ≤12% 的纵向形变，肉眼不可见），矮的自然拉高。用户要的是「一眼就是同一个尺寸」，这才是唯一能同时满足「等宽、等高、底边同线」的做法。

**实测（真实 11 浓度批次，`check_strip.py`）**：`cell 225×800`、画布 2851×1010，11 格 silhouette 宽 201–205（极差 4）、底 784 全同、中心偏差 ≤1px；开启液面对齐后 11 格液面行 364–367（极差 3px，源图装液比例 0.378–0.494，最大移动 7.5%）。
**保留的模式。** `align='liquid'`（旧的液柱对齐，用于对比）、`'fit'`（contain）、`'fill'`（cover）、`'none'`（原始比例）仍可用，`cell_aspect` 仍可显式指定；`liquid_mode='saturated'` 继续适用于亚甲蓝等冷色染料。阈值常量 `BODY_BG_MARGIN / BODY_GRADIENT / BODY_MIN_WIDTH / BODY_MIN_HEIGHT / BODY_COL_COVERAGE / BODY_ROW_COVERAGE / BODY_STRETCH_TOL` 都在 `gradient_body.py` 顶部。
### 12.5 实时预览
`POST /api/gradient/preview`：与 `/api/gradient/from-tasks` 同一个 body，但**不落盘、不建历史记录**，返回 `data:image/png;base64,…` 并带 `Cache-Control: no-store`；`scale` 强制为 1（同样的版式、一半像素）。前端 `gradient-batch.js`：

- 勾选 / 取消、浓度输入、代图来源、标签位置 / 字号 / 间距 / 背景 / 缩放 / 「比色皿同宽、底边对齐」开关 / 溶液颜色**任何一项变化都会重绘**；
- **350ms 防抖** + **token 防串**（`++previewToken`，慢请求回来发现 token 变了就丢弃），避免快速连改时旧图盖新图；
- 预览区显示「N 个浓度 · W×H px · 比色皿同宽、底边对齐（有兜底时附「N 个未识别到液体，按整图对齐」）· M 个已重新裁剪 · 跳过 K 个」；关闭开关时显示「未统一尺寸」。

实测（真实批次，11 个视频）：首次 2.02s（含进程内首次读盘 / 扫描裁剪图头），第二次 0.17s（`best_stored_crop` 与检测框都有按 `frame_folder + task_id` 维度的缓存）。

### 12.6 CJK 路径读取
项目根目录是 `G:\训练数据\…`，而 `cv2.imread` / `cv2.imwrite` **打不开含中文的路径**（静默返回 `None`）。`batch_gradient._read_bgr()` 改为 `open(path,'rb')` + `cv2.imdecode`，「重新识别并裁剪」不再报「没有可用的图片」。

---

## 13. 可靠性：中断不再丢源视频，可一键重新处理

### 13.1 为什么会「请重新上传」
1. `TaskManager.recover_interrupted()` 调用的 `_scrub_task_files()` 把 `videos/<task_id>`、`uploads/<task_id>`、`frames/<task_id>` 一起删除；
2. `FileTransaction` 在失败 / 取消时把 `video_dir` 与 `upload_dir` 登记为回滚目录，源视频被彻底销毁；
3. `run.py` 非冻结模式下默认 `DEBUG=true`，werkzeug reloader 在代码热重载时重启进程，把在跑的任务打断。

### 13.2 修复
- 清理范围收敛到 `frames/<task_id>` 与归档临时文件 `.tmp`，**源视频一律保留**；事务只回滚 `frame_dir`；
- `recover_interrupted()` 额外置 `interrupted=True`，提示文案改为「服务重启导致任务中断，源视频已保留，点击『重新处理』即可继续，无需重新上传」；
- `run.py` 默认 `DEBUG=false`，不再启用 reloader（需要调试可显式设 `DEBUG=true`）。

### 13.3 一键重新处理
- 任务创建时记录 `params`（`frame_count` / `smart` / `crop_options`），`POST /api/upload` 写入；
- 新增 `POST /api/task/<id>/retry` 与 `POST /api/batch/<batch_id>/retry`：只重跑状态为 `failed / cancelled / interrupted` **且源视频仍在**的任务，其余跳过并返回原因；
- 重试走 `VideoProcessor.start_processing(..., source_is_stored=True)`：源视频已在 `videos/`，跳过 `shutil.move`，成功时也不再清空 `uploads/<task_id>`；
- 任务摘要新增 `interrupted / can_retry / retry_count`，批次摘要新增 `retryable`；前端任务卡出现「重新处理」按钮、批次卡出现「重新处理失败的 N 个」。

### 13.4 下次打开时的「继续 / 稍后」选择
服务重启后第一次打开任意页面，顶部会出现提示条（`app/static/js/interrupted.js`）：

- `GET /api/tasks/interrupted`：列出**上次被打断、源视频仍在、且用户还没点过「稍后」**的任务；
- 「继续处理全部」→ `POST /api/tasks/interrupted/retry`（可带 `ids` 只恢复部分），逐个走 13.3 的重试逻辑；
- 「查看明细」展开文件名 / 批次 / 浓度；「去历史记录」跳到列表页；「稍后」→ `POST /api/tasks/interrupted/dismiss`
  给任务打上 `interrupted_ack`，提示不再出现，但历史记录里的「重新处理」按钮依旧可用；
- 只有 `interrupted=True` 且源视频存在的任务会被提示，源视频已丢失的旧失败记录不会打扰用户。

---

## 13.5 一张图里并排多支：合并框切分

**现象**：一张已经拼好的浓度对比图（10~12 支比色皿并排、几乎贴在一起），识别结果只有 4 个框，其中 3 个横跨 2~6 支。

**原因不是代码 bug，而是模型的适用尺度**：检测网络输入固定 640×640，一张 2796 宽的图上每支比色皿只占约 50 px，网络看到的是"一整条亮带"，于是回归出一个大框；同一视图内的 NMS 又只按 IoU 去重，不会把大框拆开。默认的单视图快跑只在**完全没检出**时才触发多尺度补救，所以这张图走了默认路径，得到 4 个合并框。

**修复（`app/services/dense_split.py`，识别后处理，不重跑模型）**：

1. **合并框识别**：宽高比 w/h > 0.72，或宽度超过同图单支宽度的 1.45 倍，即判为"多支合并"；同一排里互相重叠的框先并成一个并集，避免重叠框各切一遍产生重复单元格。
2. **按皿缝切分**：在并集的中间高度带求逐列亮度剖面，强阈值（峰值−背景 28%）找到每支的亮体，再用弱阈值（10%）把单元格生长到自己的暗玻璃壁，生长到缝隙里的近黑背景即停——既不会把相邻的血连进来，也不会削掉自己的玻璃边。
3. **统一纵向**：每格单独求亮体上下边界，取整排的中位数作为公共 top/bottom，所以同一排切出的格子**高度完全相同、底边同线**；宽度偏离中位数超过 10% 时向中位数收拢（比色皿是同一批物件）。
4. **自校验**：只切出一个格子就原样返回，真正的单支图不会被切；缝隙强度不足（整条带亮度平坦）时退回"按间距均分"。

**实测**（`浓度梯度对比.png`，2796×1010，11 支）：

| 指标 | 结果 |
|---|---|
| 识别框 | 4 个 → **11 个** |
| 单格宽度 | 210–212 px（极差 2） |
| 顶边 / 底边 | 377 / 838，**全部相同** |
| 耗时 | 914 ms（含 1 次推理，未开增强） |

网页端识别页新增「并排多支自动切分」勾选（默认开启），结果卡片会显示「合并框切分 N」。桌面端由 `DenseSplit.cs` 实现同一套常量与两段阈值，像素结果一致。

## 14. 后续可扩展方向

- **选帧指标可视化**：把稳定段、一致性门剔除帧、回填来源画到时间轴上，方便人工复核为何某帧被选 / 被剔。
- **兜底 TTA 代价统计**：按任务汇总触发兜底的图片占比，用于判断是否需要补充对应朝向 / 近满幅的训练样本。
- **裁剪图尺寸归一**：导出前可选统一短边 / 长边尺寸，便于训练管线直接消费（共识框已保证同一任务内几何一致，跨任务仍可能不同）。
- **检测器会话池**：并发任务目前共用一个推理锁（同一 session 串行前向）；可按 `max_concurrent_tasks` 建 2–3 个 session 让推理重叠，需先实测 DirectML 多 session 的显存与收益。
- **方向内容兜底**（已完成，见 2.5）：无旋转标签时用亮区宽高比门控 + 三视角检测判定是否需要扶正。
- **旧任务的裁剪几何回填**：共识框上线前提取的任务，裁剪图仍是逐帧几何（见 12.1）；可提供「按共识框重新裁剪整个任务」的一键操作，把 60 张图统一成一套几何，而不只是梯度图按需补救。

---

## 15. CuvetteStudio 离线桌面版

C# / WPF 桌面实现位于 `desktop/`，复用本项目已经验证的竖直方向、真实数量选帧、统一裁剪框与**整支比色皿对齐**原则。桌面版没有账户和管理员安装流程，CPU 使用 ONNX Runtime CPU，GPU 使用 DirectML；模型、FFmpeg 和 .NET 运行时均随 exe 携带。

桌面端实际公式、ONNX blob 布局、YOLOv5/v8 解码、断点复用、中文路径、ZIP 目录防覆盖和失败兜底，详见 [`../desktop/docs/desktop-algorithm.md`](../desktop/docs/desktop-algorithm.md)。构建与自动化测试入口见 [`../desktop/README.md`](../desktop/README.md)。
