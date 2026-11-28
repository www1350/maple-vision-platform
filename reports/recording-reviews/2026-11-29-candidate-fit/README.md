# 人物候选：固定诊断与实际更新预算对照

**结论：训练图拟合改善，原连续开发片段仍零检出。** 本轮实现了真实优化器更新计数，完成原模型数值／输入路径诊断，再按独立冻结协议执行一次 `nbs=4` 对照。未把该候选用于部署、身份恢复或真实动作。历史 PR #92 的模型、标注及失败报告保持原字节。

## 1. 先定位原模型的失败边界

[诊断协议](diagnostic-protocol.json)在执行前冻结，只允许原 5 train + 1 val 图上的 24 次 forward；不重新运行历史 85 帧，不训练新模型，不搜索阈值或 checkpoint。实际恰好执行 18 次 PyTorch 与 6 次 ONNX forward，317 个保护文件前后哈希一致。数值报告、输入重建及原始脚本身份见 [diagnostic-report.json](diagnostic-report.json)、[derived-pixel-reconstruction.json](derived-pixel-reconstruction.json) 和 [DIAGNOSTIC_NOTES.md](DIAGNOSTIC_NOTES.md)。

| 原模型的固定输入路径 | 训练图匹配 / 参考框 | 验证图匹配 / 参考框 | 六图误检框 |
|---|---:|---:|---:|
| 项目 PIL 输入 → PyTorch | 3 / 10 | 0 / 2 | 2 |
| 同一输入 tensor → ONNX | 3 / 10 | 0 / 2 | 2 |
| Ultralytics direct square LetterBox → PyTorch | 3 / 10 | 0 / 2 | 2 |
| 原 split loader → PyTorch | 10 / 10 | 0 / 2 | 0 |

同 tensor 的六图 PyTorch／ONNX boxes 与 scores 全部通过预定 `rtol=atol=1e-4`。最大 box 绝对差约 `9.16e-5`，最大 score 差约 `1.21e-6`；这些图上没有发现导出数值错误。

原 ROI 为 185×235。实际入口与 direct LetterBox 放大至 403×512；原训练 loader 先向上取整到 404×512。独立、不运行模型的像素重建逐元素重现了六份原 loader tensor，原验证 loader 的矩形 padding 也单独记录。这证明原训练图的输出对这条输入几何／插值路径高度敏感；验证图仍全部漏检，不能把预处理差异认定为所有失败的唯一原因。

实际检测头为双类、stride 4/8、`reg_max=8`。两个宽 caption 没有可完整表示四侧距离的 anchor，但它们在原 train loader 下仍能达到 IoU 0.5。这个结构限制同样不能单独解释零检出。

## 2. 实现真实更新计数

`train_recording_yolo(..., nominal_batch_size=64)` 与 CLI `--nominal-batch-size` 显式控制训练库的 nbs。默认 64 保留既有行为；取值必须为 1–1024 的整数且不小于 batch。

新增 `training_progress` 在 live optimizer 上通过 step post-hook 计数，并与 EMA updates、AdamW state.step 对照；报告实际 loader、梯度累积、开始／完成批次、完整 epoch 和每轮更新。缺失、计数不一致、零更新或预算未完成都保留失败报告，不能写出训练成功。退出时清理本次 hook 与 callback。详情见 [训练入口说明](../../../docs/RECORDING_CANDIDATES.md)。

原模型的 checkpoint 记录 nbs 64、batch 4、200 epochs。固定版本训练源码对应 16 批次累积，400 个批次**推算为 25 次更新**；历史 checkpoint 已清除 optimizer 状态，因此该数不属于历史实测。训练库还会将累积上限缩到可用总批次数，原单批次 smoke 确实更新了一次，不能说它“没有训练”。

独立人工图像测试直接观察真实 AdamW 方法、state.step 与可训练参数变化：5 张图、batch 4、8 epochs 下，nbs 64 实测 1 次更新，nbs 4 实测 16 次。整序 native 检查曾发现测试观察 wrapper 丢失 PyTorch 的已包装元数据，造成 post-hook 重复派发；生产计数核验正确拒绝了它。测试改用 `functools.wraps` 保留元数据后整序通过，所有精确更新与权重变化断言保留，首次失败日志也保留。

## 3. 单次 nbs 对照的真实结果

[新协议](update-budget-protocol.json) SHA-256：
`46ee13e1b436c506bca4816b3023c387b8ccf54d92c94848f32ac487da262611`。

本次仍是同一原片、ROI、5 train + 1 val、双类拓扑、200 epochs、512 输入、batch 4、seed 20261129、CPU 2 线程，以及原来的 `.25 / .45 / .5` 检出／NMS／参考匹配阈值。训练数据 manifest 与历史字节精确一致。唯一训练参数变化是 nbs 64 → 4，预处理没有切换。协议绑定 73 个实现文件、原输入、实际依赖版本及唯一 create-only 输出目录；新多人标注不参与本次试验。

| 指标 | 原 PR #92 候选 | 本次 nbs 4 候选 |
|---|---:|---:|
| optimizer 更新 | 25，源码推算 | **400，post-hook 实测** |
| EMA / AdamW 计数 | 历史未保留 | 400 / 每个已建 state 均 400 |
| 完成 epoch / 训练批次 | 200 / 400，批次数由 loader 推算 | 200 / 400，实际观察闭合 |
| 实际 ONNX 入口，训练图参考命中 | 3 / 10 | **10 / 10** |
| 同一入口，验证图参考命中 | 0 / 2 | **0 / 2** |
| 85 帧中有候选的帧数 | 0 / 85 | **0 / 85** |
| 已提供身体参考命中 | 0 / 3 | **0 / 3** |
| 已提供文字参考命中 | 0 / 7 | **0 / 7** |
| 旧选人参考匹配（锚点后） | 0 / 48 | **0 / 48** |
| 锚点后身份 uncertain | 25 帧 | 25 帧，保持原样 |

新训练入口墙钟为 142.445423 秒。原生训练库内部的 checkpoint-selection val 指标为 precision `.25`、recall `.5`、mAP50 `.24875`、mAP50–95 `.14925`。其验证 confidence 预筛为 `.001`、NMS IoU 为 `.7`，P/R 来自置信度曲线的最大平滑平均 F1 对应点，并使用矩形验证输入。这些汇总**不是实际 ONNX 入口在固定 confidence `.25`、NMS `.45` 下的成绩**；后者单张 val 图仍为 0/2。最高 CSV fitness 出现在第 188/189 轮，末轮为 0，导出仍严格采用协议规定的 best。

新 ONNX SHA-256：`faeec064aa98a9d8f58b560a5c32e024de302ed4a7b3ce66c8ef8b6276e1e773`。

新模型仅对协议列出的六张既用图做一次 ONNX 拟合诊断，并在原 85 帧开发窗口分别完成跟踪、候选评测与旧选人评测三遍新实例推理。选择仍在源帧 2231 因 `unusable_current_belief` 失效，多人候选帧和配对提议均为 0。训练、导出与评测记录分别为：

- [训练报告及逐轮实测更新](update-budget-training.json)、[训练收据](update-budget-training-receipt.json)、[训练曲线](update-budget-training-curve.csv)。
- [六图固定入口诊断](update-budget-fit-diagnostics.json)、[候选评测](update-budget-candidate-benchmark.json)、[旧选人兼容评测](update-budget-legacy-actor-benchmark.json)。
- [完整结果汇总](update-budget-summary.json)、[跟踪复验报告](update-budget-tracking-report.json)、[模型 manifest](update-budget-model-manifest.json)、[导出报告](update-budget-model-export.json)。

[独立最终审计](independent-audit.json)逐字节比较了旧数据、新数据与训练快照的 22 个文件，重新计算了保存框的 IoU，核对 200 轮 CSV、逐轮实测更新、best 导出及三遍完整评测。审计没有训练或推理。261 次真实图 forward 的预算由完成收据和冻结执行路径核算，本次没有另装全局 forward hook；不要把它与前述 24 次诊断的独立 hook 计数混为一谈。

## 4. 当前证据能证明什么

增加实际更新次数改善了原训练图的拟合，本次仍未解决开发片段漏检。六图已参与训练或 checkpoint 选择，85 帧的先前结果也早已观察；本次不是留出试验。参考只有 3 个身体与 7 个文字正例，完整类别、误检和配对评分没有完整分母，仍为 `null`。旧临时视觉范围参考没有升级为纯身体分割或跨遮挡身份真值。

下一步优先明确训练、验证与 ONNX 的输入处理合同，再使用[新多人参考](../2026-11-29-multiplayer-references/README.md)扩展姿态和同屏人物覆盖，同时复核宽文字组的检测头几何支持。新参考需在另一个冻结方案中指定用途；连续近静态帧不能当作独立会话，未知或遮挡对象不能当背景。当前证据不支持仅靠继续增加原五张图的更新次数来宣称问题已解决。

## 5. 工程验证与私有资料

[本地验证记录](local-verification.json)保留整库 2384 passed / 12 skipped、整序 native 227 passed / 0 skipped、Ruff、mypy 与隔离 wheel smoke。跳过项没有算通过，不同检查的数量有重叠。最终提交的 Ubuntu、Windows、native CI 及合并回执由本次 PR 保存，避免另建记录自身提交号的归档提交。

原始录像、PNG、输入 tensor、原始模型输出、权重和叠框回放继续私有保存。公开报告只包含数值、框坐标、协议与文件身份。冻结诊断脚本及原始 tensor bundle 身份在 [diagnostic-artifacts.json](diagnostic-artifacts.json)；脚本保留实际执行时的路径和字节，没有在修改后伪称重现了原执行。

[私有补充包收据](private-artifact-receipt.json)记录新 best/last、ONNX、实际回放与两套完整新参考窗口共 60 张原帧的归档身份；143 个成员均核对大小和 SHA256。其余可再生成的放大图、叠框联系表和原视频副本没有重复打包。
