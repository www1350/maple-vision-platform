# 从指定人物帧开始新的观察段

这是显式选择人物时的可选初始化模式。它让已明确选定的起始帧建立新的轨迹段，用于不需要承接之前人物轨迹的录像分析。默认选人格式和行为保持不变。

**验收范围：本增量处理录像中的初始化与证据绑定。真实多人连续身份、跨遮挡恢复和游戏任务成功率需要独立验证。** 原 v4 候选和它的失败结果保持冻结，不能把新模式的结果写回旧实验。

## 何时使用

用户在当前源帧明确框选要观察的人物，希望从这一帧开始判断后续运动。此前轨迹可能已经丢失、重获或带有旧速度；新模式放弃这些历史关系，不声称当前人物与此前的轨迹是同一个人。

在「真实录像复核」页面框选人物后，明确勾选从该帧开始新观察段，再确认并导出选择文件。修改此模式会撤销已确认的选择。默认不勾选时继续导出原 schema 1。

CLI 使用同一显式选项；帧号和坐标必须来自实际导入录像：

```sh
python -m maple_vision recording select-actor artifacts/example-recording --source-frame 17 --bbox 100 120 124 152 --reviewer local-reviewer --subject "reviewed visible actor" --initialization fresh_current_observation --output artifacts/fresh-actor-selection.json
python -m maple_vision recording track artifacts/example-recording --model artifacts/my-model/model.onnx --manifest artifacts/my-model/manifest.json --actor-selection artifacts/fresh-actor-selection.json --movement --output artifacts/fresh-selected-replay
python -m maple_vision recording verify-tracking artifacts/example-recording artifacts/fresh-selected-replay --model artifacts/my-model/model.onnx --manifest artifacts/my-model/manifest.json
```

`--source-frame` 是原片的零基帧号。完整原片来源、窗口、RGB、时间和人工框仍由程序绑定。已有 schema 1 文件不会被静默升级。

## 本模式做了什么

当前帧先通过原状态流程的来源和时间检查，再复用同一次感知得到的完整 observation，建立实际更大的 epoch。所有旧人物、其他对象、地形、速度、缓存字段和运动历史均在这个边界结束。当前帧满足原门槛的对象重新建轨，原始检测中的其他玩家及低置信度竞争框保留。

严格选择器随后比较当前模型人物框与人工框。只有唯一、合格且没有当前竞争的目标才能选中；人工框不会成为检测框。新段的起始运动保持未知，后续运动需重新积累连续测量和地形依据。

这是一段明确的新观察，无法证明此前的身份连续性。初始化只尝试一次。开始之后的丢失、重获、竞争、来源、epoch 或时间中断仍会终止本次选择，不自动重选或再次清空历史。

## 格式与证据

新选择文件使用 `recording_actor_selection` schema 2，保留原 source、anchor、config，并增加严格的初始化对象：

```json
{
  "mode": "fresh_current_observation",
  "algorithm_version": "manual-anchor-fresh-state-v1"
}
```

该对象进入窗口和选择身份。未知版本、模式或额外字段会被拒绝。锚点之前的等待帧仍完整保留；新的初始化事件区分请求、是否重建以及最终选择结果，不能将这些状态合并成一个“成功”。

完整 `verify-tracking` 会从原始像素重新运行同一流程，对照全部轨迹、事件、运动、报告与预览。结果查看器只检查保存文件的身份和内部绑定后展示，不运行模型或重新计算成绩。查看器会说明「从本帧开始新观察段；不承接此前人物轨迹」。

本模式需要支持 schema 2 的新版本。历史 0.11 安装包的既有结果查看能力不代表它支持新格式。

## 与旧结果及独立评测的关系

未指定本模式时，旧选择、窗口身份和回放行为保持兼容。原 `_track_issue` 和下游选择验证器的严格测量检查保持；本模式没有增加重获轨迹的放行例外。

人物参考的评分分母、等待、失效和不确定帧处理保持不变。任何真实录像新策略诊断必须在运行前登记实现、输入、模式、预算和参考，单独保留输出。人工锚点是校准输入，不能拿起始帧选中充当持续跟踪成功。

设计背景及验收场景见 [显式人物锚点设计](EXPLICIT_ACTOR_ANCHOR_PLAN.md)；原选择规则见 [多人目标选择](ACTOR_SELECTION.md)，总体未完成项见 [产品与验收方案](LIVE_PRODUCT_PLAN.md)。

## 已完成的保存观测诊断（2026-11-29）

在已暴露的原 85 帧多人窗口上，固定实现及原始检测后登记执行一次：2231 锚点成功，2232 保持正确，2233 因低于原置信度门槛而永久失效。全窗 2/60，严格锚后 1/48；25 帧不确定参考保持原口径。初始化有效，持续跟踪仍未通过。

此次没有新的模型推理或模型启用。默认格式兼容、独立工程样例、保存观测的独立数值复核、实际安装包读取、真实客户端任务分别记录。[完整实录诊断与冻结来源](../reports/recording-reviews/2026-11-29-fresh-actor-anchor/README.md)。
