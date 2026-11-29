# 来源分组候选：实际结果与失败记录

**本轮唯一候选已完成，开发质量门禁失败。** Ⅰ号录像的 30 张相关训练 ROI 拟合成功；Ⅱ号录像的 6 张已暴露开发验证 ROI 中，人物身体、文字组和完整配对的召回均为 0，精确率均无分母。旧窗口的主角持续匹配没有改善。模型保持研究归档，不启用到客户端或自动任务。

这份记录对应 [PR #95](https://github.com/www1350/maple-vision-platform/pull/95) 中预先冻结的 [单次协议](../../recording-collections/2026-11-29-source-groups-v1/candidate-protocol.json)。实际执行使用合并提交 `e4216fcf9dd732cdfd93a6db56d84cfcb11b211e`，源码 tree 为 `1b0d84cd19e1f5d569fc3e259e3f11c518ce2efb`；77 个实现文件在执行前后及独立审计中保持协议指定的哈希。之后的安装包和查看器变更没有参与这次模型训练。

## 1. 完成的实际工作

本轮实际起止为 2026-11-29 04:24:15.768584–04:45:06.497928 UTC（北京时间 12:24–12:45）。一次训练、一次导出、七个实际录像检测阶段均完成，没有追加训练、替换种子、阈值搜索或结果后修改参考。

| 项目 | 实际记录 |
|---|---|
| 用途分配 | Ⅰ的 30 张完整多人 ROI 用于 train；Ⅱ过去使用过的 6 张完整 ROI 用于开发 val |
| 独立性 | 同一完整原视频保持一个来源组；原 annotation 不改写；Ⅱ曾参与历史训练、验证或诊断，不是新留出集 |
| 训练 | 200 epochs、512、batch 4、nbs 4、seed 20261129、CPU 2 线程、AdamW 0.001、从头训练，无几何或颜色增强 |
| 实际更新 | 1,600 个微批次；optimizer、EMA、AdamW 计数均为 1,600，每轮 8 次 |
| 实际输入 | 6,000 次 train 图像观察；1,200 次逐 epoch val 图像观察；最终 best 验证 6 张各一次 |
| 输入合同 | `project_pil_v1`；36 张规范图像的 RGB、float32 CHW 与各阶段实际观察回执一致 |
| 时间 | CSV 累计 945.085 秒；训练 wrapper 墙钟 964.901959 秒；完整尝试 1,250.729344 秒，三者范围不同 |
| 检测调用 | 30 + 30 + 211 + 211 + 85 + 85 + 85 = **737** 次完成的 `RecordingRegionDetector.detect` 调用 |

737 是已登记七个阶段的 API 边界计数，不是全局原生 forward 数。训练、导出零输入探针及其他内部前向没有混入这一计数。原始 [完整结果](summary.json)、[训练回执](training-receipt.json)、[训练记录](training/training.json) 与 [200 轮 CSV](training/run/results.csv) 保留完整分母。

## 2. 固定阈值下的质量结果

候选置信度固定为 0.25、NMS IoU 为 0.45、参考匹配 IoU 为 0.50，几何配对使用已登记配置。独立审计仅读取保存的预测和冻结参考，独立计算 IoU 匹配及互为唯一的身体／文字组配对，没有调用模型或原评分函数。

| 参考范围 | 类别或关系 | TP／正确 | FP／错误 | FN／漏掉 | Precision | Recall |
|---|---|---:|---:|---:|---:|---:|
| Ⅰ，30 张 train | 人物身体 | 60 | 0 | 0 | 1.0 | 1.0 |
| Ⅰ，30 张 train | 文字组 | 60 | 0 | 0 | 1.0 | 1.0 |
| Ⅰ，30 张 train | 完整配对 | 60 | 0 | 0 | 1.0 | 1.0 |
| Ⅱ，6 张开发 val | 人物身体 | 0 | 0 | 6 | null | 0.0 |
| Ⅱ，6 张开发 val | 文字组 | 0 | 0 | 6 | null | 0.0 |
| Ⅱ，6 张开发 val | 完整配对 | 0 | 0 | 6 | null | 0.0 |

这 6 张验证帧没有预测，因此精确率无分母，不能改成 0 或 1。六项 0.90 开发筛选均失败；该筛选原本就不等于 v8 发布准入。[训练诊断](evaluation/train-benchmark.json)与[开发验证](evaluation/val-benchmark.json)分别保留。

训练帧都有两个身体和两个文字组，共 120 个检测框，但这段没有启用 actor-selection，`frames_with_tracks=0`。它证明本次候选拟合了这组训练参考，不是主角身份成绩；30 个相邻源帧也不是 30 个独立场景。

### 整窗检出与评分分母

Ⅱ的开发回放覆盖源帧 1980–2190，共 211 帧。2030、2031、2041、2042、2134、2139、2141 各产生一个身体框，整个窗口共 7 个身体框、0 个文字组框。这些都不属于本次 6 张完整评分参考，不能追加为 TP 或 FP，也不能把完整 211 帧说成全部零检测。

旧 85 帧回放覆盖 2220–2304，其中 2246 产生两个身体框，文字组仍为 0。报告的 15 帧 retained tracks 是保留假设，不能说成 15 帧有新的模型检测。旧 partial 候选参考按原范围保留，完整类精确率和召回仍没有分母。[旧候选评分](evaluation/legacy-candidates.json)

## 3. 旧主角参考：两个范围分别报告

| 范围 | 源帧 | 总帧数 | 明确可见目标 | 不确定 | 正确匹配 |
|---|---|---:|---:|---:|---:|
| Viewer 完整窗口 | 2220–2304 | 85 | 60 | 25 | **0/60** |
| 冻结实验锚点之后 | 2232–2304 | 73 | 48 | 25 | **0/48** |
| 锚点及之前 | 2220–2231 | 12 | 12 | 0 | 11 帧等待，另 1 帧锚点 |

两套分母对应同一份结果的不同时间范围。锚点 2231 因 `unusable_current_belief` 直接失效，此后持续 invalidated；2246 的检测没有恢复目标选择。完整报告有 60 帧 `missed_visible_target`、25 帧 `reference_uncertain`，最长正确连续区间为 0，明确身份匹配的相邻帧对也为 0。因此身份变化次数为 0 不构成稳定跟踪证据。

此处继续使用旧临时可见范围参考，不升级为新的跨遮挡身份真值。[完整身份报告](evaluation/legacy-actor.json)

## 4. 原生验证与 checkpoint

原生 CSV 的四个检测指标在全部 200 轮都为 0，最终原生 best 验证的 fitness 也为 0。原生验证与固定平台阈值下的评分分别记录。

登记的选择方式是 `best_validation_fitness_within_fixed_epoch_budget`，实际导出绑定了 `best.pt`。现有回执没有记录 best epoch，CSV 也没有 best 标记或 fitness 列，四个检测指标最高值在 200 轮并列。因此 **best checkpoint epoch 保持 null**，不猜成第 1 或第 200 轮；best/last 文件哈希不同也不能证明参数不同。

| 产物 | SHA-256 |
|---|---|
| best.pt | `b322e2780d07c9d669b77557b4634c60ad4f16b9e146bde874521be3f9111558` |
| ONNX | `beead635313bf4853ad69d79278689bcda44230dfccfa19715122edb106245d1` |
| 原始 summary.json | `a1ea5fb8cc9eb813e035f4ba7b7b4d81ebe9fcffc06419362488752cdd7860bf` |
| 冻结协议 | `25493d21a403e67547b5a9389d968cd1efbbbc963edd453dc0c5945ef03a170b` |

权重、原始像素和 GIF 保留在私有结果包；公开仓库保存原始数值报告、轨迹记录和文件哈希。公开数值文件与原实验字节相同，清单见 [public-archive.json](public-archive.json)。后加的独立审计文件单独注明来源和源码。

## 5. 独立数值审计

[完整独立审计](audit/independent-audit-final.json)完成主审计 12,407 项核对及补充 44 项核对，均无失败；审计末尾再次核对 636 个已读文件。它检查冻结源码、输入、每轮预算、737 次检测调用、保存预测、完整评分分母、原生验证及 checkpoint 绑定，不运行模型或训练。

公开的[主脚本](audit/audit_collection_candidate_result.py)和[补充脚本](audit/audit_collection_candidate_supplement.py)接受显式 root/run/output，要求完成通知标记并拒绝覆盖输出。公开副本经过必要格式检查后对同一保存结果完成一次数值审计；与原独立审计相比，仅时间、脚本哈希及初始审计哈希发生预期变化，所有结果数值一致。[副本一致性记录](audit/copy-verification.json)

复核时，`--root` 必须指向冻结的 `e4216fc` 实现 checkout，`--run` 指向私有完整尝试目录或其完整副本；不要用后来新增查看器的源码目录冒充原训练实现。输出指定尚不存在的文件：

```bash
python audit/audit_collection_candidate_result.py --root /path/to/frozen-checkout --run /path/to/private-attempt --output /path/to/new-audit.json --completed-result-notification-received
python audit/audit_collection_candidate_supplement.py --root /path/to/frozen-checkout --run /path/to/private-attempt --initial-audit /path/to/new-audit.json --output /path/to/new-audit-final.json --completed-result-notification-received
```

审计通过表示保存结果的数值和来源一致；本候选的开发质量门禁仍是失败。

## 6. 在安装版查看真实结果

[已有录像结果查看器](../../../docs/RECORDING_RESULT_VIEWER.md)使用固定工作目录中的显式清单，正常安装入口即可打开三段回放：Ⅰ训练参考 30 帧、Ⅱ开发验证回放 211 帧、Ⅱ旧对照 85 帧，共 326 帧，附四份原评分报告。

显示图层区分保存的检测框、轨迹假设、选定目标和独立参考。页面保留验证集的 0 召回和 null 精确率、全窗 0/60 及未知状态；该入口检查来源、文件与完整投影绑定，不重新运行模型、修改参考或启用本候选。安装版也不需要 Torch 或 ONNX Runtime 才能查看这些结果。

## 7. 尚未关闭的门禁与后续工作

可以据此说：本候选在Ⅰ的这些相关训练 ROI 上拟合成功，向Ⅱ这 6 张已暴露开发验证 ROI 迁移失败。不能把结果扩展成未见会话、所有地图或全屏识别的总体泛化估计。

本轮来源分配、规范预处理与 reg_max 同时改变，样本组成和有效更新数也不同于历史试验，不能独立归因于某一个因素或认定某个追加方案一定有效。结构审查的 132/132 可表达，只是结构容量，不是识别精度。

本轮执行和审计已经结束，失败结果保留。后续继续复核既有原片更分散的时间段、姿态和局部区域；可明确的完整参考与 partial/uncertain 分开保存。任何后续模型研究另有明确理由、用途分配和新登记，不沿用本轮协议追加训练或修改门槛。真实人物持续定位、跨遮挡身份、地形、动作效果和客户端任务仍需各自验收。
