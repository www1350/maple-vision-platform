# 全审空 ROI：一次原生工程验收

执行基线：`02be17fa1507d7cedaed0af35c82111dcf1a932b`。生产源码完全未改。仅新增一个 opt-in 原生测试，给已有自绘 fixture 增加默认关闭的 `empty_samples` 参数。

本次唯一一次训练验收已通过（pytest 1 passed；完整进程 8.038 秒）。输入为自行绘制的 2 个独立来源、共 4 张 PNG；每个 split 各有 1 张包含 player 与 actor_caption 的正例、1 张完整审过的两类均空 ROI。没有读取真实视频、生成真实标注或训练 v4 候选。原 `training.json` 的通用 `authorized_recordings` scope 字段保持原样；这里的实际数据范围以自绘 fixture 和源快照为准。

| 实际观察阶段 | 图片 | 两类均空图片 | 每类真实目标 |
| --- | ---: | ---: | ---: |
| train | 2 | 1 | 1 |
| epoch validation | 2 | 1 | 1 |
| final validation | 2 | 1 | 1 |

训练配置为 1 epoch、batch 1、nominal batch 1、512 × 512、CPU 2 threads、seed 19。实际执行 2 个 batch、2 次 optimizer step。其中 1 个 batch 的 `cls=(0,1)`、`bboxes=(0,4)`、`batch_idx=(0,)`；该 batch 的有限分类损失为 3.629218817，box/DFL loss 为 0。空样本真实参与 loss 与优化流程。

两次验证均实际看到 2 张图；`nt_per_class=[1,1]`、`nt_per_image=[1,1]`。空 ROI 添加图像计数，不添加 GT 对象/含目标图片计数。两次空样本实际预测均为 0；本次不声称已实际覆盖“空 GT 但有预测”的 FP 分支。模型指标全部为 0 是这次极小工程 fixture 的实际结果，不作质量验收结论。

独立像素 oracle 在 3 个阶段逐张比对真实网络输入，保留来源 SHA、原帧序号与 ROI；仅 ROI 进入固定画布，外部区域仍为未观察，灰色 padding 是合成常量。源 collection 与源图片字节在执行后保持不变。

两项受 fixture 参数改动影响的既有正例纯测试另行通过（2 passed、无 native training）；Ruff 检查、格式检查和 diff check 均通过。没有再次运行本原生测试。

`attempt-start.json`、`execution.json` 与 `pytest.log` 保留原执行记录；`pytest/` 保留自绘输入、空标签、训练报告、独立观察、权重与原生结果；`source-snapshot/` 是执行源码，`native-source-snapshot/` 是本次审查的 7 份未变第三方源码。`compatibility-*` 与对应临时目录属于后续两项纯测试。所有文件逐 SHA/长度列在 `artifact-inventory.json`；其中清楚列出未当作普通文件归档的 pytest current symlink 与临时 lock。清单只覆盖生成它之前的文件，不自引用。后续研发无需重开本次训练。
