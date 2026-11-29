# 多来源录像集合与显式实验分配

多来源开发数据使用独立的 `recording_detection_collection` schema 1。原来的单录像
`recording_detection_dataset` schema 1 和 `model train-recording` 默认行为继续保留。
集合把原始参考、它过去的用途和本次实验分配一起保存；不会改写原始标注里的 split。

这条管线解决同一实验需要多段录像、不同 ROI 和相同源序号的问题。它提供数据完整性、
输入一致性和可复核评分，不证明人物检测准确率、角色身份、跨会话泛化或客户端任务成功。

## 1. 三份记录各负责什么

| 记录 | 内容 | 可否包含本机路径 |
|---|---|---|
| 原始参考 | 源录像 manifest、原始 annotation；导入旧 dataset 时另保留原始 dataset manifest | 原始元数据按字节归档 |
| assignment | 来源身份、已知用途、来源分组、明确选择的源序号和本次 train/val 用途 | 不包含本机输入路径 |
| bindings | reference ID 对应的本机录像或 dataset 目录、原 annotation 路径 | 仅供本次创建集合使用，不进入集合身份 |

`recording_collection_assignment` schema 1 固定 `scope=development`、
`split_unit=source_groups_development`、两类 `player / actor_caption`，以及
`independent_session_evaluation=false`。顶层字段严格校验，不接受隐含 test 分割。

每个 reference 保存 `reference_id`、kind、原视频 SHA、session ID、源 manifest 的规范和
原始字节 SHA、annotation SHA、可选旧 dataset manifest SHA，以及 `previous_use`。
`previous_use` 是复核者声明的历史，不能充当来源独立性的证明。

支持两种 reference：

- `recording_reference`：完整的已导入录像目录，以及对应的原始 annotation 文件。
- `recording_dataset_v1`：已有单录像 dataset。只能选择其中实际保存了源像素的原 train/val
  帧；原 annotation 中提到但没有保存像素的 evaluation/excluded 帧不能凭元数据加入集合。

原 annotation 为 `excluded` 的完整参考，可以在新 assignment 中明确选作 train 或 val。
原 annotation 保留原字节，样本另记 `original_split` 和本次 `split`。
每个已选择帧必须完整复核两类；partial 不能通过漏掉未知框变成普通背景训练。

## 2. 来源分组和重复检查

同一个原视频 SHA 只能属于一个 source group，整个 group 只能使用一个 train/val split。
已知相关或重复拍摄来源可以放进同一 group。不同导入窗口、session、ROI、引用别名不能
把同一源视频拆到训练和验证两边。每个 group 记录原因与复核者。

样本身份由以下完整元组的规范 JSON SHA-256 决定：

```text
{source_sha256, source_sequence, region}
```

路径使用完整 sample ID，因此不同来源相同序号不会覆盖。相同元组出现第二次即拒绝，
包括换了 annotation 版本或把一个别名列作 omitted 的情况。完整源 PNG 以编码字节 SHA
保存一次；同一物理帧的不同 ROI 可以复用它。统计分别列来源、来源组、物理帧、ROI 视图
和实际保存的源 PNG 数，不把 30 张相邻帧解释成 30 个独立场景。

完整源 RGB 和 ROI RGB 的跨 split 重复会被拒绝。规范输入生成时还会检查缩放后的 RGB：
两张原图不完全相同，但缩放后变成同一张输入，也不能跨 split。
这些检查能发现像素重复，不能自动证明不存在近重复或同一会话的相关来源。
PNG 目录导入的 source SHA 只覆盖其选择的 PNG 清单，不等于完整原视频身份。

## 3. 创建和独立校验

```bash
maple-vision recording collection assignment.json \
  --bindings local-bindings.json --output research/collection

maple-vision recording check-collection research/collection
```

bindings 的格式为：

```json
{
  "schema_version": 1,
  "kind": "recording_collection_bindings",
  "references": [
    {"reference_id": "forest_i", "path": "/local/recording-i", "annotations": "/local/i.json"},
    {"reference_id": "forest_ii", "path": "/local/old-dataset-ii", "annotations": null}
  ]
}
```

集合保存原 assignment 字节、每个 reference 的原 manifest/annotation、选中的完整源 PNG、
ROI PNG、YOLO labels 和 `data.yaml`。创建完成后可以搬走，校验不再依赖原 bindings 或原目录。
校验器从原 annotation 和完整源 PNG 重新推导每个选中的样本，核对来源、序号、PTS 所在
源 manifest、ROI、框、类、计数、分配、文件清单及哈希。

旧 dataset 的已选 crop RGB 还必须与其原 manifest 中的 crop RGB 一致。
原 dataset 的裁剪 PNG 编码字节没有被当作可重建证据；相同 RGB 可以采用不同合法 PNG 编码。
集合保存实际编码的 SHA，并校验解码像素及尺寸。内部一致性不等于外部签名或来源真实性。

创建只允许新目录，拒绝输入/输出重叠和软链接。文件与目录清单都检查，额外空目录也不接受。
上限包括 64 个 reference、64 个 source、5,000 个选中视图、64 MiB 原始元数据、1 GiB 集合
字节及 10 亿源帧加裁剪像素；单帧继续受原录像上限约束。失败不会留下可误认作成功的集合。

omitted 行保留来源和原因。若 omitted ROI 与另一个已选 ROI 共享同一完整源帧，回执会列出
这种情况；只承诺没有单独保存 omitted 的裁剪视图，不声称整个原帧中不存在其像素。

## 4. 规范图像输入和一次有界训练

```bash
maple-vision model train-recording-collection research/collection \
  --config reviewed-two-class-model.yaml --output research/new-attempt \
  --epochs 3 --image-size 320 --batch 4 --nominal-batch-size 4 \
  --seed 17 --threads 2
```

这是入口示例；真实候选的配置、数据分组、预算和指标应先登记，每个输出目录对应一次新尝试。
不使用此命令覆盖、续训或重跑已关闭实验。

集合训练默认采用 [project_pil_v1](RECORDING_INPUT_CONTRACT.md)。源集合先完整复制并再次
校验到私有 `input_snapshot`，派生的 `project_inputs` 与它并列。
`recording_collection_project_inputs` 明确绑定 collection manifest、assignment、references、
source groups，以及每个样本完整的 source/reference/session/ROI/sample ID。

像素仍由共享 PIL BILINEAR、取整和居中 114 padding 生成；目标从原始整数 bbox 推导，
不从有损舍入的旧 YOLO 文本倒算。单次派生总像素受 256 Mi 上限约束。
原生适配检查实际训练、每轮验证和最终 best 验证的图像与目标，回执保留多来源身份。
同一 source sequence 出现在不同来源时可以分别复核。

新训练入口复用原有 CPU 训练循环和 optimizer post-hook，继续保存真实更新数、EMA 与 AdamW
计数、固定 epoch 预算、最终 checkpoint 哈希、成功或失败记录。失败时保留私有快照和已经
产生的产物。成功前再次检查输入、配置、规范像素、完整观察回执及最终验证。
旧 `train-recording` 的 native 默认值及原 schema 保持兼容。

需要固定原图像素尺度时，显式选择 `--input-contract project_canvas320_v1 --image-size 512`。
该新路线仅接受宽高均不超过 320 的审核 ROI，使用独立 manifest、三个实际原生输入阶段
见证和严格模型合同；旧默认及历史实验保持原样。完整 API、导出、源绑定跟踪和边界见
[固定原图画布合同](RECORDING_CANVAS_CONTRACT.md)。

## 5. 明确投影后再评分

旧候选评分器只评分 annotation 中的 `evaluation` 行。把原始 excluded 文件直接送进去，
不能据此获得这些帧的检测成绩。新入口先产生一份可验证的 split 投影：

```bash
maple-vision recording project-reference research/collection \
  --reference-id forest_ii --purpose development_validation \
  --output research/val-projection

maple-vision recording check-projection research/collection research/val-projection

maple-vision recording benchmark-assigned-candidates recording-ii tracking-ii \
  --labels original-ii-annotations.json --collection research/collection \
  --projection research/val-projection --model candidate/model.onnx \
  --manifest candidate/manifest.json --detector-region 350 105 535 340 \
  --output research/val-score.json
```

验证组只能用 `development_validation`；训练组只能用 `development_diagnostic`。
一个投影必须包含该 reference 全部已选择的样本，不能事后排除难帧或添加未分配帧。
投影只把已选择行的 split 改为 evaluation，其余改为 excluded，其他原字段完全保留。
sidecar 同时绑定原始与投影 annotation SHA、源 manifest、collection、assignment、原用途、
实验用途和目的。重新计算投影自身的哈希不能掩盖与原始标注的矛盾。

评分 wrapper 校验来源后调用既有评分器完整重推理一次，再重查所有绑定才发布最终报告。
报告同时记录原始和投影哈希。每个 ROI 单独生成 tracking、projection 和评分报告；不同 ROI
不能共用错误的坐标空间，partial 与完整检测指标也不能混成一个没有清楚分母的成绩。

## 6. 现有Ⅰ、Ⅱ资料的首个集合

[本轮分配与校验记录](../reports/recording-collections/2026-11-29-source-groups-v1/README.md)
使用已归档材料，原始标注均保留：

| 本次用途 | 参考 | 视图 / 物理帧 | player | actor_caption | 历史说明 |
|---|---|---:|---:|---:|---|
| train | Ⅰ，705–734，ROI `[330,100,450,240]` | 30 / 30 | 60 | 60 | 原标注全部 excluded；本次明确分配 |
| val | Ⅱ，1995、2000、2010、2015、2100、2130，ROI `[350,105,535,340]` | 6 / 6 | 6 | 6 | 历史 5 train / 1 val，已经用于旧实验；本次全部作开发验证 |

两组分别来自两个原视频。它们支持当前多来源工程与开发候选验证，不能证明独立新会话泛化。
Ⅱ另有的 8 张身体完整、文字组 partial 参考没有进入这套普通双类训练集合。
