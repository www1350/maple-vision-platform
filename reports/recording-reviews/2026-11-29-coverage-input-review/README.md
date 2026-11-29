# v4 独立输入与保存几何证据审查

本目录记录实际完成后的只读输入审计。主审计于 2026-11-29 10:15:21.625487 UTC 开始，10:15:34.960276 UTC 结束，仅执行一次，退出码 0。`input-audit.json` 的 `passed` 为 `true`，共有 **16,430 项检查通过**，没有失败后重试或修改输入。

## 实际核对范围

| 范围 | 独立核对结果 |
| --- | --- |
| 参考资料 | 27 份 metadata reference，25 份有选中视图；旧 19 份 metadata 原字节及声明保留 |
| 样本 | 32 个 ROI 视图，来自 31 个物理原视频帧；旧 24 个视图、原图与标签原字节保留 |
| train | 仅来源 I，22 个视图，27 个 `player`、25 个 `actor_caption` |
| development val | 仅来源 II，10 个视图，20 个 `player`、22 个 `actor_caption` |
| 新增批准资料 | 8 个视图来自 7 帧，6 份 v1 草案及 2 份 v2 草案与最终批准逐项一致；6 个身体、4 个文字实例 |
| 特殊视图 | 3 个两类均空的完整负例、2 个仅身体视图；3 份 canonical 空标签及对应原 ROI 标签严格为 0 字节 |
| omitted | 53 条旧 omitted 行不变；`forest_i_000480`、`forest_i_001200` 保留原 metadata、原字节、空 selections 和原因，未自动补全或选入训练 |
| 原视频 | I 顺序解码 1,981 帧，核对 130 个声明帧；II 顺序解码 2,191 帧，核对 211 个声明帧；每段视频仅解码一遍 |
| 像素与时间 | 全部声明帧的 RGB 哈希、原 PTS、time base 与源身份一致；其中 31 个选中物理帧另与完整保存 PNG 的 RGB 字节逐一比较 |
| canonical 像素 | 32 张 512×512 PNG 的像素及编码字节一致；共比较 8,388,608 个 RGB 像素、25,165,824 个颜色通道值 |
| 目标投影 | 94 个原始整数框以独立有理数运算重新投影，32 份标签与预期完全一致 |
| 可变性 | 所有读取资料的 SHA 在审计前后不变；原视频也分别核对前后 SHA |

独立像素路径从原视频 RGB 截取当前 ROI，将其按 1:1 源像素居中置入 320×320、RGB `(114, 114, 114)` 画布，再仅做一次 Pillow BILINEAR 放大到 512×512。审计没有导入生产几何模块作为 oracle；禁止导入 `maple_vision`、Torch、Ultralytics、ONNX 或 ONNX Runtime。

主审计输出中的 `model_pngs_compared` 等名称指**准备给模型的 canonical 输入文件**，不表示运行了模型。模型构造、训练、推理、导出、评分和生产 helper 调用均为 0。

## 配对覆盖边界

train 保持 14 个 complete 视图、21 个已知完整配对；新 8 个视图均为 partial，未新增任何身份/配对断言。来源 II 保持 **7 个 complete 视图、10 个完整参考配对，另有 3 个 partial 视图**。这 3 个 partial 视图内保存的 8 个已知局部配对仍原样保留，但不并入 complete 配对分母，也不能将其未知剩余部分算作成功或失败。

两段原视频按整片分组，I 仅 train、II 仅 development val。两段来源已经用于开发和人工审阅，不能称为独立留出。此次验证不会重新证明标注语义；它逐项绑定已完成的两人批准及实际生产 annotation，不把保存的人工批准当作模型准确率。

## 保存的 zero-input 架构证据附加核对

`saved-architecture-binding.json` 是另一次只读文件核对，**2,581 项通过**。它绑定实际 `architecture-audit.json` 与此次三个输入清单 SHA，并将保存架构记录中的 94 个目标逐一对上主审计独立推导的原框、画布框、类别和来源。

该附加核对还检查了全部 94 个目标现存的 stride 4/8 几何见证及分组汇总。所有目标均有至少一个可表达的已保存 anchor 见证；native float32 目标角点相对独立规范坐标的最大差为 `0.000024414062522737368` 像素。它没有重新构建模型、执行 native forward、重建全部 mask 或重新运行原架构审查。原文件报告的 1 次模型构造、2 次全零结构 forward、0 次真实图像 forward、0 次训练均明确属于此前根代理的结构审查。

这些检查证明输入绑定和必要几何容量，不证明学习效果、实际 task-aligned 正样本分配或识别准确率。尚未发生的本轮训练结果不在本目录结论中。

## 关键绑定

| 文件 | SHA-256 |
| --- | --- |
| collection manifest | `fe53cfa710bb51d7c363b89b422ad323a16ac90e45a16ae5469599fb5f871d4f` |
| collection assignment | `32f4bfde22035221f0f33ee4cea52260c51de930ed23d73b9922c25993e4a9a6` |
| canonical manifest | `39fd6d6b794869fe2e4e42f4b832de5421214e177594db6d660b92697e78b773` |
| 最终人工批准 | `f99872544c7ba08b23c3c890f21da44e10b53a858b12dbdc59d3483eb48b3189` |
| 生产参考回执 | `771882be5bc932c09c846540c78eb1e6809e608db8f0dd1fa12c033f148dd45c` |
| 主审计结果 | `44279854ecfed382e196d8087ae7ed94bae34a1811203045a46e257f5a76f21a` |
| 主审计源码 | `5d3bf9aed1aa78baa46031096dd0660022b8e7a20838896fa223cd72c9f7ca46` |
| 已保存架构证据 | `a6f3f8eed1fe2b8addec124a48f797231725dbaff56ce38c0bcc30fc555e4b17` |
| 附加绑定结果 | `fb97cd8a1fc2a28deecb038c0e625939b71ddbbccf417875db5e487ac22a3107` |

两个脚本在实际执行前均按本仓库 Ruff 配置完成格式与 lint 检查。`SHA256SUMS` 绑定本目录所有其他文件；不包含原图、视频、权重或私有绝对路径。

## 可复核命令

以下变量应明确指向所需的现存资料，不会由脚本下载或生成。`V4` 指本轮 preparation 根；`REPOSITORY` 指含旧 v3 冻结协议和旧参考 metadata 的仓库；`CLOSED_COLLECTION` 指冻结 v2 collection；`CLOSED_CANVAS` 指冻结 v3 project-inputs；`SOURCE_I_VIDEO`、`SOURCE_II_VIDEO` 指 SHA 已绑定的原 MP4。运行环境需要 PyAV、NumPy 和 Pillow。单有此数值目录不能重新取得原像素，也不构成可训练数据包。

脚本拒绝覆盖输出；复核者应使用新的 `NEW_RESULT` 文件名。完成通知门闩只应在原资料已经完成冻结后提供。

```bash
python audit_inputs.py \
  --repository "$REPOSITORY" \
  --preparation "$V4" \
  --collection "$V4/collection" \
  --canvas-inputs "$V4/project-inputs" \
  --base-collection "$CLOSED_COLLECTION" \
  --base-canvas-inputs "$CLOSED_CANVAS" \
  --source-i-video "$SOURCE_I_VIDEO" \
  --source-ii-video "$SOURCE_II_VIDEO" \
  --expected-collection-sha256 fe53cfa710bb51d7c363b89b422ad323a16ac90e45a16ae5469599fb5f871d4f \
  --expected-assignment-sha256 32f4bfde22035221f0f33ee4cea52260c51de930ed23d73b9922c25993e4a9a6 \
  --expected-canvas-sha256 39fd6d6b794869fe2e4e42f4b832de5421214e177594db6d660b92697e78b773 \
  --output "$NEW_RESULT" \
  --materialization-notification-received

python check_saved_architecture_binding.py \
  --preparation "$V4" \
  --input-audit "$V4/independent-input-review/input-audit.json" \
  --output "$NEW_BINDING_RESULT"
```

附加绑定脚本针对本次已保存主审计的精确 SHA；它不会把重新执行产生的新时间戳回执误认为原先冻结的审计文件。
