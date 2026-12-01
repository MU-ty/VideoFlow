# VideoFlow Round 967 · 在线配对

在已有 H3 ComfyUI 和 Ollama 的 worker-0 上运行。使用 Python 3.10+、
FFmpeg 和 ffprobe。两个服务通常是 http://127.0.0.1:8188 和
http://127.0.0.1:11434。检查要求与 Round 941 相同的
qwen2.5vl:7b-ctx8k 模型摘要和 H3 首帧节点。

## 1. 检查服务并生成共同源镜头

在本目录（`research/round967`）运行：

```bash
export PATH="$HOME/apps/videoflow-ffmpeg/ffmpeg-7.0.2-amd64-static:$PATH"
python3 run_round967.py check &&
python3 -u run_round967.py source --output runs-967-source
```

六个预设种子是 96701、96702、96711、96712、96721、96722。三类故事沿用
Round 941。生成仅构建每个种子的共同 Rev.1。源生成失败保留在报告里。

## 2. 只看源镜头完成筛选

查看 runs-967-source/holdout-review.zip 中的拼图与 screening-rules.txt。
复制 CSV 后编辑副本：

```bash
cp runs-967-source/holdout-screen.csv screen-967.csv
```

每个种子都要写 yes 或 no，no 写明原因。入选行在 S1_xy、S2_xy、S3_xy
各填三组坐标，格式为 x:y|x:y|x:y，顺序为面板 1、2、4，原点为各单独
面板左上角，坐标范围 768×432。遮挡面板按同一设备上的预期贴纸位置标点。
可将 holdout-review.zip 发回协助做源筛选。筛选完成后锁定 CSV 再跑下一步。

## 3. 跑在线配对并打包

```bash
python3 -u run_round967.py edit --source-run runs-967-source --screen screen-967.csv --output runs-967-edit
python3 collect_round967.py --source runs-967-source --edit runs-967-edit --output VideoFlow_Round967_Results.zip
```

即使编辑步骤退出码非零，只要 `runs-967-edit/report.json` 已生成，也单独执行第二条命令归档结果与日志。两个命令之间
保留首次运行记录。若需重跑，使用新的输出目录保留失败尝试。结果 ZIP
含每臂首发清单、视觉调用日志、作业事件和 SQLite。原始视频留在运行目录。

## 比较约束与口径

- 同一配对复制同一 Rev.1 SQLite 和源素材，固定候选 S2、S3、面板 1、2、4，
  以及现有门控、H3 后端、VLM 摘要、同种子渲染设置与目标集合。
- Checklist 对每个配对视图重复整体判断。Split 将调用分为局部贴纸读取与
  全帧归属核验。两臂各 12 次调用。图像表征与提示是方法的一部分。
- 从编辑提交到第一个持久化清单的墙钟时间包含在线视觉调用。
  共享源生成、人工筛选和两臂共用的图像准备单列。VLM HTTP 时间另报。
- 报告必要镜头覆盖、精确集合、错误保留、provider acceptances 和逐对首发差值。
  覆盖失败的首发仍保留，解读延迟时单列两臂都完整的配对。合成源始终记为 H3。
- 以可执行的 Round 941 runner 为底本，提交 1d8bb9e7057ea228249a48fe3af9d61b265dd6a6。
  换入六个新种子并让入选配对交替先跑的臂。运行时、核验提示和渲染后端实现沿用冻结版本。

## 离线候选召回

`offline/` 含 DINOv2 候选提名脚本、CSV 示例和操作说明。使用各项目的原始 Rev.1 视频。
