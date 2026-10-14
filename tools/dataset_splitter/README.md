# 数据集划分工具（labelImg → YOLO）

把批量导出的帧、用 labelImg 标注完之后，一键划分成**可直接训练**的 YOLO 项目。

## 快速开始

```bash
cd video-frame-extractor

# 1. 先预览（不会移动任何文件）
.venv/Scripts/python.exe tools/dataset_splitter/split_cli.py ^
    --input  D:/frames_annotated ^
    --output D:/yolo_cuvette ^
    --val-ratio 0.2 ^
    --classes cuvette solution

# 2. 确认无误后真正执行（移动文件 + 生成项目）
.venv/Scripts/python.exe tools/dataset_splitter/split_cli.py ^
    --input  D:/frames_annotated ^
    --output D:/yolo_cuvette ^
    --val-ratio 0.2 ^
    --classes cuvette solution ^
    --apply

# 3. 训练
cd /d D:/yolo_cuvette
pip install -r requirements.txt
python train.py
python val.py
python predict.py D:/some_video.mp4 --save-crops
```

## 划分规则

| 情况 | 去向 |
|---|---|
| 有非空 `.txt` 标注 | train + val（**按视频分组**，同一视频不跨集合） |
| 没有标注 / 标注为空 | test（最终测试集，训练时完全不用） |

**为什么按组划分**：同一视频的相邻帧几乎是重复图。逐图随机划分会让训练内容泄漏到验证集，mAP 虚高。工具以「组」为单位切分，保证同一视频的帧要么全在 train、要么全在 val。

**组的识别优先级**：

1. 批量导出 ZIP 里的 `batch_summary.json` / `metadata.json`（最准，能追到源视频名）
2. 父文件夹名
3. 文件名去掉尾部帧号（`clip7_000123.jpg` → `clip7`）

**没标注的图当测试集**：labelImg 打开一张图直接保存会生成空 `.txt`，脚本按「空文件 = 未标注」处理，所以这些图自然落入 test，天然构成独立的留出集。

## 输出结构

```
D:/yolo_cuvette/
├── dataset.yaml          # 类别名 + 路径（类别顺序必须与 labelImg 一致）
├── train.py              # 200 epochs / imgsz 960 / degrees=180
├── val.py                # 分别在 val 和 test 上评估
├── predict.py            # 支持多角度 TTA，输出回原图方向
├── requirements.txt
├── README.md
├── splits.json           # 划分审计记录：哪个组/文件去了哪
├── images/{train,val,test}
└── labels/{train,val}    # labels/test 有意留空
```

## 常用参数

| 参数 | 说明 |
|---|---|
| `--val-ratio` | 验证集占已标注帧的比例，默认 0.2 |
| `--seed` | 分组随机种子，默认 0；换个种子会换一批验证视频 |
| `--classes` | 类别名，**顺序必须和 labelImg 里的类一致** |
| `--labels-dir` | 标注单独放一个目录时指定（默认标注与图片同目录） |
| `--no-project` | 只移动文件，不生成 YOLO 项目 |
| `--no-recursive` | 不递归子目录 |
| `--apply` | 真正执行；不加就是 dry run |

## 已验证场景

35 个单元/集成测试 + 一次端到端演练（中文目录名、分组导出 metadata、散图、空标注、同名冲突）全部通过，仓库测试总数 219 → 254。
