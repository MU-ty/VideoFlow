## 第二步 · 离线候选召回

用 6–8 个有完整 Rev.1 视频及原始图的项目。优先选择可找回媒体的 Round 941/967 和其他已有在线项目。注明开发用、复验用和故事类别。冻结项目名单、真值和 Top-K，之后再看分数。每项目用一条真实编辑任务的锚点和属性键，录入锚点及全部下游镜头。CSV 的示例路径需要替换成实际文件，路径相对于 CSV 所在目录。可以直接引用服务器上的绝对路径。记录原始图和编辑键，供复查 `reads_key`。

| CSV 列 | 填法 |
| --- | --- |
| project、shot、file | 项目唯一 ID、镜头 ID、共同 Rev.1 视频 |
| role | anchor 为编辑锚点。direct 为从源片可独立确认同一目标和属性，且在作者图里缺少相应直接依赖。indirect 只因已知生成引用边而需要重做。unrelated 与修改无关 |
| reads_key | 原始元数据明确读取编辑属性填 1，否则填 0。从原始清单读值，保持标签独立 |

如果某项目含已明确声明的同属性直接依赖，则这个小表只评估新增漏边。把已知直接依赖在所有臂的候选全集中统一剔除，并在标注表旁记录。完全无法从源片裁定的案例，先按统一规则记录不确定和处理决定再锁定。主报告为项目和漏边总数及逐项目结果。

### 可直接运行的三类提名策略

- **Metadata**。将全部下游镜头中 `reads_key=1` 的镜头送验证。
- **DINOv2 Top-2**。固定每镜头 10%、35%、60%、85% 抽帧。取 DINOv2-S 帧 CLS 向量，逐帧归一化、求均值再归一化，与锚点做余弦排序。每项目另输出 **DINOv2 matched-K**，K 取该项目元数据法实际提名数，用于同候选量对比。
- **All downstream**。把全部下游镜头送验证的召回上限。它在完整数据上的高召回来自枚举全部镜头。请避免当作自动视觉方法的性能数据。

DINOv2 这行就是可运行的自动视觉提名基线。它对整个下游池排序。如果另有独立自动扫描方法，可在同一池和预算下作为下一条实验臂。v5.0 在线运行时要求候选有属性绑定，因此提名中无绑定的命中应单列，后续需增加属性绑定才能接进现有运行时。

在有 FFmpeg、ffprobe、PyTorch、Pillow、Transformers 的 Python 环境执行。已有 PyTorch 时可安装缺的依赖。学校服务器无法连 Hugging Face 时，事先下载并固定完整模型快照，传到服务器后走本地目录。

```bash
python3 -m pip install "transformers>=4.40,<5" pillow
sha256sum candidates.csv > candidates.sha256
python3 candidate_recall.py candidates.csv --metadata-only --output metadata-preflight.json
python3 candidate_recall.py candidates.csv --model /path/to/dinov2-small/snapshots/COMMIT \
  --device cpu --top-k 2 --output candidate-recall-results.json
```

也可用 `--model facebook/dinov2-small --revision 实际提交SHA`。在学校服务器用 CPU 完成此小实验即可，若改用 GPU，所有视觉特征计时统一设备。

统计用 `命中直接漏边数 / 直接漏边数`、额外候选总数、进入核验的候选总数、提名耗时。脚本实际测量提名阶段。三个预筛臂的实际 VLM 调用均为 0。若要报告实际下游 VLM 调用，在锁定名单上统一运行同一个核验器，单列实测调用和耗时。若换算预算，明确写“计划调用”。DINO 耗时含解码、抽帧、编码和排序，模型加载在外。全候选无需打分，脚本标记为未计时。

主稿可以先用 3 行小表（Metadata、DINOv2 matched-K、All downstream）。Top-2、逐项目结果与真值规则放补充。Round 967 在线结果在 Table IV 展示，离线候选结果在 §V-C 另设短表，主稿重新编译后再决定压缩现有表还是把明细转入补充。

- [DINOv2-S 检查点](https://huggingface.co/facebook/dinov2-small)
