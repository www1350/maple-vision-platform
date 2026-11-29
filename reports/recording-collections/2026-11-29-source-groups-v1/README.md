# 死亡之林多来源集合、统一输入与新候选结构审查

**本工程归档时的结论：已有Ⅰ、Ⅱ资料已实际组成 30 train / 6 val 的来源分组集合，规范图像
输入及显式评分投影均完成校验；所选新检测头对全部 132 个标注框具备四侧完整表达容量。**
本目录记录下一次候选训练之前的数据与工程前置结果，不把它当作已经学得的准确率。
旧候选的失败结果、原始标注和权重保持不变。

## 1. 实际使用的资料

[assignment.json](assignment.json) 保存独立于原始 annotation 的实验用途，SHA-256 为
`c6ee253c184e8cf5dd3dbf210b7c77c4bec12919c53df29acd9e88bc968ed9a3`。

| 本次分组 | 原始参考 | 视图 | 身体 | 文字组 | 原用途 |
|---|---|---:|---:|---:|---|
| train | Ⅰ 705–734，ROI `[330,100,450,240]` | 30 | 60 | 60 | 全部 excluded；此前仅参考复核 |
| val | Ⅱ 1995、2000、2010、2015、2100、2130，ROI `[350,105,535,340]` | 6 | 6 | 6 | 历史 5 train / 1 val，已参加旧模型实验和诊断 |

两个完整原视频各自留在一个 source group 中。这里的 36 个 ROI 视图来自 36 个物理帧，
保存 36 份原始 PNG；Ⅰ的相邻 30 帧仍只有一个相关来源组。新实验的 val 不是未观察过的
留出资料，`independent_session_evaluation` 固定为 false。

资料从已归档的私有补充包恢复；143 个载荷文件逐个核对字节数及 SHA-256，另外核对原多人
参考归档的 11 个文件。[输入完整性记录](input-integrity.json)只包含文件身份，不包含私人
资料地址或图像。Ⅱ另外 8 张身体完整、caption partial 的参考没有进入本集合。

实际集合及回执：

- [collection-manifest.json](collection-manifest.json)：自包含集合的清单副本；该公开目录不含原始像素，因此它本身不是完整 dataset。
- [collection-validation.json](collection-validation.json)：从原 manifest、原 annotation 和实际源 PNG 再推导的验证结果。
- 集合 manifest SHA：`f5bd7936458d8c5a6e3fb723e0f5a3187595eda1ea31af251ecc68921ea83c78`。

## 2. 已接通的实际路径

新 `recording_detection_collection` 保留原始参考字节，用独立 assignment 指定新用途。
样本 ID 同时绑定原视频 SHA、源序号与 ROI；不同来源相同序号不会覆盖，同源不同窗口或
ROI 不能逃逸到另一 split。源帧、裁剪和规范缩放结果都检查跨 split 重复。

选中的两类标注必须完整。没有选中的参考保留 omission 原因；如果 omitted 视图和已选视图
共享完整源帧，回执明确列出这种情况，不声称那些像素没有随完整源帧保存。
原始标注的 train/val/evaluation/excluded 均不被覆盖。

本次实际生成了 36 张 512 方图，规范输入 manifest SHA 为
`0e9118bbf056e0a666fcad885405676ec75c2b7fef98cb89104829136c30ecc2`。
[规范清单](canonical-input-manifest.json)与[独立验证回执](canonical-input-validation.json)
绑定每个 source/reference/session/ROI、原始整数框、实际横纵缩放、padding 和对象目标。
训练、每轮验证与最终 best 验证使用同一 `project_pil_v1` 像素合同。

两份评分投影已创建并独立校验：

| 投影 | 用途 | 选中帧 | 原始 annotation 行 | sidecar SHA-256 |
|---|---|---:|---|---|
| [train](train-projection.json) | development_diagnostic | 30 | 原 excluded 保留；仅派生副本改为 evaluation | `d903628bf3874e9ae37ddc0e6ee57809ba322645ff4870c7d456b0c8947ab49e` |
| [val](val-projection.json) | development_validation | 6 | 原 5 train / 1 val 保留；仅派生副本改为 evaluation | `ac0babe36e99f123d9b3ee04055fae839331a30a4e49035ff0017f0b449ab07d` |

精确 sidecar 字节另存为 `train-projection-manifest.json` 和 `val-projection-manifest.json`；
两个 `*-annotations.json` 是派生评分副本。投影必须包含对应 reference 全部已分配帧，
不能在看过预测后缩小分母。原始字段除 split 外必须完全一致。

## 3. 所选模型的实际原生结构审查

旧静态预览提示 reg_max 8 对新Ⅰ宽文字组存在完整四侧表达限制。本次明确选定
[model.yaml](model.yaml)：原 tiny 拓扑、2 类、512 输入、reg_max 16，配置 SHA 为
`2b8c45852f44104669ad0ccc8a163f64a6787b787f51f30d960bee2710759819`。
只构造和审查了这个配置，没有根据新准确率选择多个结构。

[审查脚本](audit_candidate_architecture.py)执行原生 `Instances → LetterBox → Format →
loss.preprocess`、候选掩码和 DFL target clamp，并与独立 NumPy float32 算法及一维网格
乘积逐框核对。[完整结果](candidate-architecture.json)包含每个框的锚点计数和见证坐标。

| 分组 | 标注框 | 有完整表达锚点 | 每框完整锚点数 |
|---|---:|---:|---:|
| train/player | 60 | 60 | 174–193 |
| train/actor_caption | 60 | 60 | 48–63 |
| val/player | 6 | 6 | 144–178 |
| val/actor_caption | 6 | 6 | 110–159 |
| 合计 | 132 | 132 | 48–193 |

实际头为普通 Detect，stride 4/8，20,480 个锚点，输出 `[1,6,20480]`，254,884 个参数。
实际 float32 DFL 上限为 `14.989999771118164`；原生框角点与 float64 理想 canonical 值的
最大差为 `0.000026751579` 像素，所有独立掩码与计数比较通过。

观察到一次模型构造，构造内部有一次 256 零输入探针，另有一次显式 512 零输入探针。
**真实图像模型 forward 为 0，训练和 optimizer update 为 0，没有保存权重。**
真实像素只由集合与规范输入校验器读取。可表达不表示实际 task-aligned 正样本一定被分配，
也不表示模型已经学会检测；后两项必须由新的训练与实际平台入口报告回答。

## 4. 工程验证与审查

新增独立测试覆盖不同来源同序号、不同 ROI、同源窗口分组、原始用途不变、删去原目录后的
自包含校验、完整与 partial 标注、原帧/裁剪/缩放后的重复、重算上层哈希后的矛盾、文件与
空目录清单、路径、预算及中途失败。原生测试在真实模型入口核对独立 PIL 图像和实际目标，
覆盖训练、epoch val、final val，以及最终验证中断后的真实部分回执。

独立代码审查实际复现并修复了两处问题：

1. 旧 dataset manifest 的已选 crop RGB 声明必须与实际完整源 PNG 推导结果一致，不能只检查
   哈希字符串格式。
2. 同一原视频的两个 source manifest 在重叠序号上必须一致，即使其中一个 reference 没有
   标注那一帧；比较所有已归档 metadata 的尺寸、RGB、PTS 和可比时钟，不声称解码未选像素。

本地最终验证及代码绑定见 `local-verification.json`。原始日志与 JUnit 一并保存。
各组测试范围有重叠，数量不可相加。最终提交的三个远端作业及合并收据保存在本次 PR，
不为记录自身提交号再创建归档提交。

## 5. 下一次候选

[candidate-protocol.json](candidate-protocol.json)在真实训练之前固定本次分组、规范输入、
模型、更新预算、版本和实际评测分母。执行入口为 `scripts/verify_recording_collection_case.py`。
它只允许一个新输出，保存部分失败，不续训、不自动换种子、不按结果改变阈值或参考。
原始Ⅰ、Ⅱ像素、训练快照、权重及可看回放仍私有保存。

这套工程让已有资料能进入下一轮有依据的研发；持续身份、真实地形、逐次技能效果、获准
客户端路线及玩家最终交付仍需各自的实测结果。使用合同和命令见
[RECORDING_COLLECTIONS.md](../../../docs/RECORDING_COLLECTIONS.md)。
