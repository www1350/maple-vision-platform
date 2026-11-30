# 保留行结构的本地文字证据

这项增量把保存的原始 `actor_caption` 检测框接到真实本地 OCR，并保留每一行的结构、原文、源坐标和来源身份。它解决的是文字证据采集与复核接口；输出仍不能确定哪一行是昵称、哪个人物是本人，也不能证明持续身份或遮挡恢复。

旧 `ocr.py`、人物选择器、两项已经关闭的连续性实验及原阈值保持原样。新的 `actor_text_evidence` 和 `recording_actor_text` 是显式只读入口，不进入输入派发链。

## 输入与处理

`ActorTextEvidenceExtractor` 在构造时绑定本地 Tesseract 可执行文件、每个语言的 traineddata、配置和 Pillow 版本；构造不执行 OCR，也不下载文件。运行前后均检查文件和配置是否变化。记录包括实际版本查询输出的摘要，但不声称已验证全部动态库或机器环境。

提取器接收原始 RGB `ImageFrame`、完整 `VisualObservation` 和 `ActorTextFrameContext`。源 ID、源视频 SHA、**原始 manifest 字节 SHA**、源帧号、时间、尺寸、RGB SHA 和完整 observation SHA 一同进入结果。帧和 observation 的序号、时间或身份不一致时，在调用 OCR 前拒绝。

单个框向外取整但必须完全位于原图内，然后固定进行 4 倍 nearest 放大、RGB 逐通道反色、10 像素白边；参数为 `--oem 1 --psm 6` 和 `OMP_THREAD_LIMIT=1`。这些是本次候选的预先固定方法，不是经过精度准入的最佳参数。Tesseract 的 TSV 层级用于区分 page、block、paragraph、line 和 word；[官方命令行文档](https://tesseract-ocr.github.io/tessdoc/Command-Line-Usage.html)说明该输出格式，[图像质量文档](https://tesseract-ocr.github.io/tessdoc/ImproveQuality.html)说明缩放、边框及分区模式的适用背景。

每个词保留原始文本和原生分数。每行保留真实 line 框、层级键、词引用及文本片段；供显示的词间空格连接有显式派生标记，不当作原图精确转写。跨行不合并，称号、公会名和昵称不自动定类；没有名字白名单、模糊纠正、Unicode 折叠或跨帧文字缓存。原生置信分数不是正确率。

词框与行框回投到原图坐标。任何与处理白边重叠的框均保留原始处理坐标，但其源坐标及文字证据记为不可用，不静默裁剪成有效测量。原始 TSV、预处理像素、裁片和源 observation 的摘要均保留，便于发现错帧、错框或被替换的运行结果。

## 候选与资源边界

纯几何配对保留所有 raw player/caption 以及低置信度竞争者，不借助 OCR 结果选择人物。候选关系只是空间假设。

| 项目 | 本次固定上限或行为 |
|---|---|
| 原始 observation 检测数量 | 最多 128 个，计入全部类别。 |
| 每帧文字裁片 | 最多 16 个。 |
| 每帧处理像素 | 最多 4,194,304。 |
| 每个原生命令 | 最多 5 秒；不自动重试。 |
| 超过任意整帧预算 | 保留原候选，整帧 `budget_unknown`，不按分数截取 top-k，不调用原生命令。 |
| 没有文字、空输出、命令失败或非法 TSV | 保持未知或相应错误，不能写成文字识别成功。 |

`ocr_calls` 单独计算识别命令；`metadata_calls` 单独计算版本查询。版本查询不当作 OCR，实际 OCR 也不能被归入“没有新模型调用”。所有输出始终包含 `owner_identity_verified=false`、`read_only=true`、`actionable=false` 和 `action_execution=none`。

## 保存录像入口

`recording actor-text` 使用已有 tracking 报告中的**原始检测 observation**。它先完整验证 manifest、全部原图和所有保存行，然后只对显式选择的帧进行新 OCR；未选中的坏帧不能被子集选择隐藏。它不重新调用 YOLO、历史状态估计或人物选择器。

`recording verify-actor-text` 是显式的完整 OCR 重算，会再次执行原生命令；它不是被动查看器。运行前核对报告、来源、输入字节及当前 runtime，运行后比较整个重新生成的结果，并再次检查输入和报告有无变化。实验需要 fresh instance 时，由调用方每次新建提取器；CLI 每次调用会这样做。

开发命令形式如下，普通玩家现在无需执行：

```text
maple-vision recording actor-text RECORDING TRACKING --source-frames N ... --ocr-binary BINARY --tessdata-dir MODELS --ocr-language chi_sim+eng --output NEW_REPORT
maple-vision recording verify-actor-text RECORDING TRACKING REPORT --ocr-binary BINARY --tessdata-dir MODELS --ocr-language chi_sim+eng
```

新报告以不覆盖方式发布，不能写入原录像或旧 tracking 目录。报告中实际文字可能包含人物昵称或聊天片段，应保留在本地证据中；公开研发报告只保存汇总、方法和摘要。

## 本次有界开发诊断

原始登记是 [actor-text-evidence-v1](../engineering/actor-text-evidence-v1.json)，原始字节保持不变；[执行前补充](../engineering/actor-text-evidence-v1-amendment.json)显式登记已有几何器的 128 项预算。仅一个候选、固定 8 帧、一次提取和一次新实例重算。所有帧来自已经用于开发的两段原片，不是独立会话留出集。

主结果只使用模型原始文字框。全部主提取和重算完成后，才读取独立人工参考并另外执行一次人工行框诊断；人工行框结果与模型框结果分别计数，不能合并成端到端成绩。人工参考允许不可读、遮挡和缺少转写，未复核区域不是负例。协调者在算法与主协议固定后得知参考的整体可读性，因此本次不声称组织层面的盲测。

候选已按固定预算执行并封存：[完整结果](../reports/recording-reviews/2026-11-30-actor-text-evidence/README.md)。8 帧的 10 个模型文字框中，5 个通过解析、5 个被当前行／词几何检查拒绝；完整重算相同。人工行框对照共 46 个，41 个通过解析、5 个同类拒绝；参考没有可靠转写，不能计算姓名准确率。66 次实际 OCR 与 22 次版本查询分别留证，旧检测／状态／选择器调用为 0。原生命令都正常返回，几何拒绝是本项目当前合同的结论，不能直接说成引擎崩溃或姓名识别错误。

本候选已结束，不再通过重跑、放宽检查或换分母修改它的结果。它没有升级旧模型、改写历史失败或解锁用户验收；后续方法和工程变化须另行登记并保留本次原始证据。
