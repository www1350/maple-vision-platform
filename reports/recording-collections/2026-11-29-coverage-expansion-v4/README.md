# 来源 I 覆盖扩充 v4：训练前冻结登记

本次在已有两段实录上补充人物姿态、遮挡和非人物负例，保留全部旧参考及验证分母。本文记录训练前的输入和预算，不提前声明新模型质量；实际执行、最终指标、准确交付 head 与 CI 结果在本轮交付 PR 中补充。旧 v3 候选及失败结果保持原字节。

## 实际数据与语义复核

| 项目 | 冻结值 |
|---|---:|
| 元数据参考 / 实际评分参考 | 27 / 25 |
| ROI视图 / 不同源帧 | 32 / 31 |
| 来源 I 训练视图 | 22 |
| 来源 II 验证视图 | 10 |
| 训练身体 / 文字 | 27 / 25 |
| 验证身体 / 文字 | 20 / 22 |
| 全部目标框 | 94 |
| 新增ROI / 新增物理帧 | 8 / 7 |
| 新增完整负ROI / body-only ROI | 3 / 2 |

新增8ROI来自来源I的420、660、840、960、1080、1320、1980帧。420有两个不同ROI，不当作两个独立源帧。两名审阅者实际看过完整ROI原像素；最终6份首版加2份修订版与生产注释逐项绑定。840的首版ROI夹入另一玩家文字末端，已收紧为[410,225,505,315]；960的身体框包含经复核的红色头侧组件。首版仍保留为历史草案，不参与最终训练。1260的交叠语义无法可靠划分，继续排除。

三个负ROI仅确认各自区域内没有可辨player/actor_caption；不推断具体物种、名称或所有权。1080与1980只标当前可见身体，ROI不含下方不确定文字，不重建隐藏像素。所有新增associations为空且coverage为partial；两类完整只针对明确ROI，不等于完整配对、OCR、持续身份或全屏检测。

旧19条元数据、24个原视图及其canonical图像/标签、53条omitted annotation rows保持。480/1200两条旧partial参考保留原SHA、空selection和排除原因，不被补成负例。来源II的5参考/10视图、7完整配对帧/10对参考及3个partial帧保持。两段原片都已用于开发，不是独立留出。

## 实际输入与结构检查

原生annotation、collection和canvas validators通过。独立输入审计重新核32幅派生图、94个目标、原视频RGB/PTS、8个批准ROI、3个0字节空label和旧数据保留性，16,430项检查通过。它只证明输入对应关系，不能证明标注绝对无误或模型质量。[独立输入回执](../../recording-reviews/2026-11-29-coverage-input-review/input-audit.json)。

结构审查实际构造1个同配置模型，观察构造期与512零张量共2次零输入forward；32份目标格式化及loss预处理均与独立float32计算一致，94个目标均有至少一个未截断的训练候选anchor。没有真实图像模型forward、优化或权重保存。实际集合和canonical manifest前后SHA不变。[结构审查](architecture-audit.json)。

register入口已实际执行，显式阻止torch/ultralytics/onnx/onnxruntime导入，未加载native模型，未生成候选输出目录。85份生产/执行源码、25条评分参考、真实人工复核、独立输入审计源码/报告及架构审查已绑定。[登记执行回执](registration-execution.json)。

## 唯一候选预算

- 200 epochs，batch=nominal batch=4，CPU2线程，seed20261129，无增强。
- 同一tiny reg_max16、stride4/8模型及固定原像素320画布→一次512双线性输入合同。
- 22训练视图意味着每轮6个batch，共预计1200 optimizer/EMA/AdamW updates；v3为800。训练样本暴露和更新数一起变化，不声称单因素因果效果。
- 原生输入观察预算为训练4400、epoch validation2000、final validation10。
- 25条参考各track/benchmark两阶段，加legacy三阶段，共53阶段、911次登记detect调用。
- confidence0.25、NMS IoU0.45、匹配IoU0.5及0.90开发门槛保持；训练诊断不混入验证准入，空指标为null。
- 旧85帧窗口及2231锚点后的48可见/25不确定身份分母不变。
- 仅一次训练与一次导出；失败保留，禁止恢复重跑、加轮次、改阈值、评分test或推广模型。

协议SHA-256：`2b68acf4d05965291084e086091c81e6ba9b1c7377c3253729805a018fef330c`。正式输出为workspace的`collection-work/coverage-candidate-v4-run`，`run`必须提供该真实SHA。私有bindings只绑定已选中25参考和原legacy窗口，不公开原视频/像素。

```text
python scripts/verify_recording_coverage_case.py run COLLECTION CANVAS PRIVATE_BINDINGS OUTPUT --protocol-sha256 2b68acf4d05965291084e086091c81e6ba9b1c7377c3253729805a018fef330c
```

这是研究候选登记，完整产品仍处于真实多人感知阶段。Windows0.11.0工程包、合成自有窗口验收和训练输入通过均不代表正式客户端连续任务已完成。
