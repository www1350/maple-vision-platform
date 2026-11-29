# 固定原图画布合同：工程实现与独立验收

**状态：工程链路已实现并通过本地独立验收；真实Ⅰ／Ⅱ录像尚未用此合同训练或评分。**
准确提交的全部 CI 与合并状态由对应 PR 记录。本页不把工程测试、结构容量或合成样本
成绩当作真实多人检测、连续身份或客户端任务完成。

## 为什么增加这个合同

[已关闭的分散参考候选](../../recording-reviews/2026-11-29-spread-candidate/README.md)
在14个训练视图上身体、文字组、配对均为21/21，在10个开发验证视图上却为0/20、
0/22、0/10，未启用。当前裁剪尺寸不同，同一原像素进入模型时的放大比例也不同。
这些证据支持做一个明确的尺度对照，不能单独证明尺度导致全部漏检。

新 `project_canvas320_v1` 将审核 ROI 原像素按1:1放入320灰色画布，再一次变成512。
源像素比例固定8/5，保留107.2等小数补边，在NMS前裁回真实观察ROI；超过320的
区域在模型加载前拒绝。数据、native训练与验证、独立模型包、ONNX区域推理、
tracking/reinfer及CLI均显式接通。[完整接口与边界](../../../docs/RECORDING_CANVAS_CONTRACT.md)

## 实际执行

[engineering-summary.json](engineering-summary.json)是对私有原始回执的公开摘要，
包含原始回执SHA、15份执行源文件SHA、逐项结束重核和实际产物SHA；它没有冒充
原始回执字节。源码执行时位于e548基线上未提交的独立工作树；0.11.0版本元数据和
新的候选脚本随后加入，15份已验执行源文件仍逐字相同。

唯一原生尝试于北京时间2026-11-29 16:03:48.421760开始，日志于16:04:02.760074
完成；原始JSON保留UTC时间。pytest结果为1 passed，13.25秒。无生产修复、无第二次训练。

| 检查 | 实际数量与范围 |
|---|---|
| 来源 | 两个自绘来源，每个3帧 |
| 训练 | 1次、1 epoch、1 optimizer step |
| uint8像素与网络tensor | train 2张、每轮验证1张、最终验证1张 |
| 目标batch | train实际forward字典；两种验证实际native metric batch |
| 导出 | 1次真实ONNX导出，1次导出smoke Runtime调用 |
| 跟踪与完整重新推理 | tracking 6帧、reinfer 6帧，各6次Runtime调用 |
| 模型包负例 | 9种修改内容并重算自身hash的包均拒绝 |

期望像素与坐标来自独立手工Pillow／数值公式，没有把生产helper输出当预期值。
样本包括185像素宽ROI、107.2模型补边偏移和接触边缘的框。验证网络forward只接收
图像；验证标签在metric batch检查，不能写成网络消费了验证标签。

初版新增95项测试：94项非native在针对性运行中逐项通过，唯一native节点首次
完整通过。12项CLI路由测试包含在95项中，不能额外相加。测试编写期间修正过
create-only异常类型、旧decoder丢弃NaN/Inf行的既有语义及CLI局部导入的mock位置；
这些原始失败与修正均保留，生产行为未因此更改。

## 默认路径与证据边界

旧 `recording_input_contract.py`、`recording_input_runtime.py`、`onnx_detector.py`
保持原文件字节，旧七字段ModelManifest没有增加默认字段，collection默认入口
仍为project_pil_v1。新合同有自己的spec、implementation SHA、模型envelope和
tracking identity。运行时整体源码身份如实反映新增代码，不能把新的checkout
冒充旧冻结实验环境。

固定画布会同时改变一些ROI中的对象尺度、补边占比、位置及插值相位；它不证明
文字语义、遮挡或外观差异已解决，也不证明旧锚点的置信度或身份连续性会改善。
当前两个真实视频均已暴露，仍是整Ⅰtrain／整Ⅱdevelopment val，不能称独立留出。

## 下一候选工具

- `scripts/audit_recording_canvas_architecture.py`：同一reg_max16、stride4/8拓扑的
  原生结构/候选锚点审查；原图只做完整性读取，模型只接收零张量，不计算准确率。
- `scripts/verify_recording_canvas_case.py`：独立的新协议与一次性输出命名空间；
  固定相同参考、来源分组、拓扑、200 epochs/800次更新、阈值和895次登记检测，
  对比因素为固定源画布及其明确的输入证据。

新脚本的存在不是预注册或运行记录。它需要冻结的新协议、派生输入、结构证据、
原生源码SHA和完整预算证明；`--check`不创建尝试目录、不构造模型。原v2的
训练、评分、协议和源码记录继续关闭，不续训、不覆写、不降门槛。

## 候选工具的独立复核

[runner-review-summary.json](runner-review-summary.json)保留独立审查的公开摘要、
原始回执SHA、修复内容和精确代码绑定。61项纯合同测试首次通过；实际保存的
1 epoch合成训练报告另经只读正例和10种负例检查，原文件未改，native导入和模型
调用均为0。这61项使用模拟协议验证接线，不代替真实Ⅰ／Ⅱ候选的冻结及preflight。

审查关闭了原生源码仅比版本号、布尔值混同整数、训练证据只看汇总计数，以及
读取API便利字段而非严格保存报告四项缺口。现在会核对固定九份原生源码、每个
样本的三个阶段见证、metric targets及逐epoch更新，并读取实际training.json。

根工作树随后通过全仓Ruff（312文件格式）和mypy（82模块）；受影响旧入口的
兼容回归为108 passed、7 skipped。跳过项没有计作通过，没有再次运行原生训练。
这些分组有重叠，不合并成所谓完整测试覆盖率；完整仓库和跨平台验收见对应CI。

真实素材的输入和一次性候选登记另见
[固定源画布v3](../../recording-collections/2026-11-29-fixed-source-canvas-v3/README.md)。
