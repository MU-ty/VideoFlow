# VideoFlow 按证据缺口复核

对每个源种子的 S2 和 S3，比较通用复核与按证据缺口复核。两组每个候选各调用两次，使用相同的模型摘要、两组相邻帧对、输出格式和裁决函数。每组重复两轮，反转两组的执行顺序。两组在同一个种子内使用相同的帧对顺序。最初的证据采集是两组共享的前置步骤。

按缺口复核组每次根据归档观察和本组已经获得的新观察选择提示：

1. 初始已确认，或出现相互冲突的身份观察时，对照两种标记的轮廓。
2. 规定是条带而观察为同色矩形时，区分细长条带和紧凑矩形。
3. 看见标记和部件但归属不明时，沿同一物体追踪两者。
4. 其余情况先找物体，再核对标记与部件。

通用复核组始终使用同一通用提示。两组都检查所有 S2/S3，包括先前被确认或排除的候选。归档观察只用于选择动作，判定用本轮的新观察。反证仍需覆盖四个面板。证据未决时沿用归档的选择。请求或解析失败计入预算。

主指标是新种子上的额外选择、遗漏目标，以及相对初始决定修正和新增的错误。两轮是同一源种子的重复查询。按种子配对汇总，并核对源视频中的目标与干扰标记是否满足故事定义。保留全部预设种子，单独报告源素材检查结果。此流程只测视觉依赖复核，之后可用实际渲染实验核对重生成与发布影响。

## 学校节点

把本文件所在的整个 ZIP 解压到当前目录。旧的 runs(4).zip 可用于诊断，给下面 replay_gaps.py 的归档参数传旧 ZIP 即可。正式比较使用 923 开头的八个新种子。

~~~bash
export PATH="$HOME/apps/videoflow-ffmpeg/ffmpeg-7.0.2-amd64-static:$PATH"
tag="$(date +%Y%m%d-%H%M%S)"
src="runs/egdr-gap-source-$tag"
out="runs/egdr-gap-replay-$tag"

python3 -u VideoFlow_Evidence_Gap/run_online.py --source-probes-only --output "$src" &&
python3 -m zipfile -c "$src.zip" "$src" &&
python3 -u VideoFlow_Evidence_Gap/replay_gaps.py "$src.zip" --output "$out"
~~~

run_online.py 只生成 Rev.1 并采集共享初始证据。replay_gaps.py 只调用 Ollama。
保留源 ZIP，以及复核输出的 report.json 和 protocol.json。已有源归档时可直接跑 replay_gaps.py。
~~~bash
python3 -u VideoFlow_Evidence_Gap/replay_gaps.py 'runs(4).zip' \
  --output "runs/egdr-gap-diagnostic-$(date +%Y%m%d-%H%M%S)"
~~~
