# 独立源视频的下游候选自动召回

VideoFlow 论文表 5 在 7 个既有项目上做离线候选提名。本实验把同一评测扩展到**新来源的连续多镜头视频**。每条编辑给定锚点和属性键，脚本从该源视频完整的有序镜头清单构建锚点之后的候选全集。所有排序共用同一池。真值单独保管，仅评分命令读取。实验仅评估离线提名，无渲染或模型核验调用。

## 数据准备

1. 目标规模建议为 **5 个开发源视频 + 30 个评估源视频**，评估集争取覆盖至少两类独立来源、约 200 个下游镜头实例。可选独立实拍、获准用于研究的公开视频，以及有明确来源记录的独立制作视频。按原始作品划分 dev/eval。避免同一原片的不同剪辑、开发场景重渲染、论文表 5 源片和 round 967 holdout 的复用。记录原始作品 ID、来源链接和使用许可。盘点尝试与排除项，保留零正例编辑。
2. 用 `scan` 草拟切点，人工复核漏切和误切并补全镜头清单。对有原始镜头边界的数据可直接导入。扫描阈值、边界处理和 Top-K 在开发集确定后冻结。每个编辑的评测范围覆盖锚点后的全部镜头，录入时保留相似物体、同款不同实例和遮挡干扰。
3. 复制 `inventory.example.json`，填入源视频、镜头区间和编辑。媒体路径相对于清单，也可使用绝对路径。建议先选锚点和可判定的局部属性，保留逐例标注依据。若有独立于真值的项目属性清单，在该 split 的每个 shot 增加 `"reads": ["knob.color"]`，无属性填 `[]`。缺少源元数据的 split 可整体省略 `reads`。不要由依赖标注反推元数据。
4. 复制 `truth.example.json`，填入冻结清单 SHA-256。逐个编辑独立复核完整下游池，`direct` 填需跟随该编辑的同一实例、同一属性且可见的镜头 ID。无直接依赖填空数组。间接传播和只共享类别的镜头不计直接正例。建议两人各自标注并仲裁，保留逐镜头记录。若某编辑下存在无法可靠裁定的镜头，在看排名前按统一规则记录并排除整条编辑。若要评估论文定义的漏边，选没有预先声明直接依赖的编辑场景，或另行声明该外部结果只评估直接依赖提名。

## 服务器命令

Python 3.10+、FFmpeg 和 ffprobe。视觉步骤还需 PyTorch、Pillow、Transformers 及 DINOv2-S 完整快照。使用服务器已有且与设备匹配的 PyTorch。没有 Hugging Face 网络时，提前把完整快照传至服务器。媒体、清单和结果可放在仓库外。

```bash
python -m pip install 'transformers>=4.40,<5' pillow

python research/external_recall/run.py scan /path/to/first.mp4 \
  --output /path/to/first-shots.json
# 将复核后的镜头复制到 inventory.json 的 shots，再冻结协议与标注。
sha256sum /path/to/inventory.json

python research/external_recall/run.py nominate /path/to/inventory.json \
  --split dev --metadata-only --output runs/external/dev-preflight.json

python -u research/external_recall/run.py nominate /path/to/inventory.json \
  --split eval --model /path/to/dinov2-small/snapshots/COMMIT_SHA \
  --device cuda --top-k 1 2 4 --output runs/external/eval-nominations.json

python research/external_recall/run.py score runs/external/eval-nominations.json \
  /path/to/eval-truth.json --output runs/external/eval-results.json
```

开发预跑把视觉命令的 `--split` 改为 `dev` 并使用单独输出目录。无 CUDA 时用 `--device cpu`。远程模型指定 `--model facebook/dinov2-small --revision 实际提交SHA`。输出使用新文件名。预检无需模型依赖，仍会核验媒体、镜头区间和清单格式。

## 对照与输出

- `temporal_topK` 取最近 K 个下游镜头，`dino_topK` 用复用自 Round 967 的每镜头四帧 CLS 均值和锚点余弦相似度排名。并列按时间顺序。池不足 K 时返回实际数量。
- 提供完整的 `reads` 时输出属性过滤和相同每编辑候选数的 DINOv2 对照。全下游枚举给出候选覆盖上限。
- 提名文件记录清单哈希、媒体哈希、每条编辑候选全集、DINO 排名、模型标识和耗时。评分文件按方法和来源组统计召回分子与分母、额外候选、总候选和完全命中的编辑数，同时保留漏召镜头。池大小按编辑计数，同一视频的多个编辑共享特征。计时分开报告每视频解码与编码、每编辑排序和元数据过滤。导入、媒体哈希及模型载入不计入。
- 请回传 `eval-results.json` 用于整理表格。开发与评估分开报告。结果支持比较独立视频上的离线召回与候选预算，在线发布安全和渲染质量需另行实测。
