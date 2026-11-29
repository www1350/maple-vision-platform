# 有限位置变化输入合同

`project_canvas320_position_v1` 是显式的新训练输入合同。它检验一个具体假设：
在保持已审核 ROI、原像素比例、全部标签和训练预算的条件下，改变人物在灰色画布内
的位置，是否能改善另一段开发录像的检测稳定性。位置变化本身不证明这个假设，
也不等于增加真实背景、补充新姿态或完成持续身份跟踪。

旧 `project_canvas320_v1` 默认居中路径及历史实验保留。

## 1. 原像素和五个位置

对于完整已审 ROI，宽高各为 1…320 个原图像素，先按 1:1 放到 RGB `(114,114,114)`
的 320×320 画布，再仅一次 Pillow BILINEAR 缩放到 512×512。
不扩大 ROI，不读取其外像素，不翻转、裁掉玩家或调整颜色。

中心左上坐标为 `((320-w)//2, (320-h)//2)`。固定位置顺序为
`center, nw, ne, sw, se`，四角分别向中心的横向和纵向移动 ±32 个原像素，
各轴限制在完整 ROI 仍留在画布内的范围。奇数余数仍放在右侧和下侧。

每个原整数框的四个坐标均加上实际 padding，再乘 8/5；有效 padding 可含小数，
不能先取整。保留全部 `player`、`actor_caption`、object ID、来源、分组、原用途、
完整性声明和配对记录。空负例仍是训练样本，只有身体的样本不补文字，partial 配对
不变为 complete。被选择的 collection 视图仍须完成两类对象的范围审核。

留白较小的合法 ROI 可能有重复位置；保留五个调度 slot，并记录实际不同的几何和
RGB 数量。不能把重复位置声称为五份新增信息。非整数、bool 或超大尺寸在分配派生
目录、画布或加载模型之前拒绝。

## 2. 基础样本、变体和身份

派生 manifest 使用 schema 2，合同名和完整固定 spec 共同绑定新身份。

| 字段 | 作用 |
|---|---|
| `samples` | 保留旧居中样本 ID、文件名和全部样本字段，供原基础 loader 使用。 |
| `base_samples` | 保留原 annotation 与逐帧 review 哈希、完整 review、slot/variant 映射和实际不同位置数。 |
| `variants` | 训练每个 base 五个位置，验证仅 center；保存新 variant ID、变换、完整目标、PNG/RGB/canvas/label/tensor 哈希。 |
| `base_loader_order` | 按原图片文件名排列的 train/val 基础 ID；独立 SHA 防止变体文件名改变加载顺序。 |
| `variant_statistics` | 分别列基础样本、变体和实际存储图像数。 |

即使 center 的像素与旧模式相同，新 variant ID 仍绑定新合同、base ID、slot 和变换。
基础副本与变体分开存储；总像素预算计算两者，训练曝光只计算每轮实际选择的 base。

完整验证从原 collection 的裁片和整数标签重建所有变体，核对来源历史、分组、
遗漏记录及文件清单。修改目标后重算派生文件自己的哈希仍会失败。未知字段、额外
目录、软链接、跨 train/val 的同像素变体、缺失玩家或被修改的原始 review 都会拒绝。
合法缓存清理只处理已核对目录内的 `labels/train.cache` 与 `labels/val.cache`；
它先检查完整合法清单与所有文件字节，随后完整来源验证仍须通过。

## 3. 训练预算和实际调度

第 `e` 轮使用从 0 开始的 epoch，基础 ID 是原 collection 稳定的 64 位小写十六进制
SHA-256，位置由下式唯一确定：

```python
slot_index = (e + int(base_sample_id[:8], 16) % 5) % 5
```

调度与标签、模型成绩、批次排序和 Python 的进程随机 hash 无关。每个 base 在每个
epoch 恰好出现一次；200 轮时每个 slot 出现 40 次。

原生 loader 仍读取原居中 base 文件，先核对其 RGB、全部目标和顺序，再整体替换为
选定位置的原生 512 PNG 及完整 classes、boxes、batch indices。不移动已经缩放的
tensor，不把 110 个变体全部送进一轮训练。验证、最终 best 验证和部署始终使用 center。

| 预算项 | 22 train / 10 val、200 epochs、batch 4 时 |
|---|---:|
| 磁盘上的训练变体 | 110 |
| 每轮实际训练图像 | 22 |
| 全程训练曝光 | 4,400 |
| 每个 base 的每个 slot | 40 |
| 每轮实际批次 | 6 |
| 实际 optimizer/EMA 更新 | 1,200 |
| 每轮验证累计图像 | 2,000 |
| 最终验证图像 | 10 |

新模式要求 `nominal_batch_size == batch`，运行时检查 `accumulate=1`、无 warmup、
workers 0，保留原学习率、种子及原生 loader 的批次机制。只声明相同随机种子不够：
还需核对基础顺序、实际 batch 边界、每轮 base 完整性和真实更新计数。

`training_schedule` 与 `model_entry_training_schedule` 分别记录预处理和真正进入
训练 forward 的 epoch、批次、base、slot、variant、图像/tensor SHA 与完整目标数组
SHA。目标统一以 little-endian float32、C 顺序编码；空目标仍有明确定义的空数组摘要。
实际 optimizer hook、EMA 和 AdamW 状态继续交叉核对，不能仅按公式声称已更新。

验证网络只接收图像；验证目标在真正的 metric batch 边界检查，不说成网络消费标签。
漏 base、重复 base、回退/跳过 epoch、错误 slot、未发生 forward、修改目标或遗漏验证
都会保留失败回执，不能恢复为成功前缀。

## 4. 入口、导出和部署

材料化默认仍是旧模式。新模式必须显式指定：

```bash
maple-vision recording materialize-canvas-inputs reviewed-collection \
  --output position-inputs --input-contract project_canvas320_position_v1
maple-vision recording check-canvas-inputs reviewed-collection position-inputs
```

训练仅通过 collection 入口选择新合同；使用 512 输入并将 nominal batch 设为 batch。
真实候选须先冻结代码、来源、结构容量、预算与评分协议，不能用示例命令重新执行已
关闭的候选。`model export-recording-canvas` 自动按实际训练合同生成 schema 2 模型包。
包内仍是五个固定文件；加载检查完整派生来源、阶段覆盖、实际位置调度、训练更新及
文件哈希，不执行模型或重新计算成绩。

源绑定检测使用 `RecordingPositionCanvasDetector`，对应 CLI 的
`--input-contract project_canvas320_position_v1`，同时必须提供模型 envelope 和明确
的原图 `--detector-region`。旧 adapter 拒绝新 envelope，新 adapter 拒绝旧合同。

部署始终只生成一次 center tensor，调用一次 raw ONNX。使用独立的
`PositionCanvasGeometry` / `decode_position_canvas`，先减去浮点 padding、逆缩放、
裁到已审 ROI、删零面积框，再按类 NMS，最后加回原图 ROI 原点。原 `decode_canvas`
仍严格要求原几何类型；没有多位置推理、投票或读取评分标签的路径。

## 5. 工程验证与真实研究分开

独立自绘 oracle 从原 RGB 和有理数坐标重建预期，检查奇数 padding、1 像素边界、
320 满幅、重复 slot、多人、只有身体和空负例。原始 28e00 主线与新默认入口在独立
进程的 PNG、label、YAML 和基础样本字段保持一致；实际实现文件哈希如实变化，
不能声称完整旧 manifest 的 SHA 不变。

`scripts/verify_recording_canvas_position_fixture.py` 用两个自绘来源的 3 train / 2 val
视图检查实际 native 网络、loss 和 metric 边界。每次固定 5 epochs、batch/nbs 2，
10 次更新、15 张训练曝光、10 张 epoch-val 和 2 张 final-val。
首个尝试在完成训练后因旧缓存清理不接受变体目录而失败；原失败与权重保留，独立
保存结果复核没有翻转失败标记。严格清理修复后，一次新的同样有界自绘尝试完成了
整个训练入口。两次本地工程训练合计 20 次实际更新，不冒称只训练过一次。

新进程首次导出因临时配置目录进入模型包而失败，原包清单检查保持严格。修复把导出
运行时配置放在独立临时目录，随后逐字节复用已完成的权重，在新目录成功导出并完成
两张居中自绘图的实际 ONNX 检查。两次导出合计 2 次全零 ONNX、2 次自绘图 ONNX，
没有第三次本地工程训练。前后 83 个生产文件分别留证，AST 核对只允许 `export_yolo`
和新临时目录导入变化；训练与导出绑定各自实际源码。[原始工程验收及失败记录](../reports/recording-inputs/2026-11-29-position-contract/README.md)
保留完整口径。自绘训练 loss、工程测试数量或结构容量都不代表真实录像准确率。

真实候选 v5 已使用既有来源Ⅰ训练、来源Ⅱ开发验证完成唯一登记预算。两段原片均
已曝光，不能称为独立留出。旧 v4 模型在新观察段策略下的保存基线为严格锚后 1/48，
本轮为 14/48；25 帧 uncertain、0.7 门槛和永久失败锁存保持。原 v4 旧策略的 0/48
保留为历史结果，不能混作仅改变位置的对照。六项开发门槛只有配对 precision 通过，
候选未启用，完整人物持续身份仍未验收。[实际结果及失败诊断](../reports/recording-reviews/2026-11-29-position-candidate/README.md)
另行保留，不重写本输入合同或训练前协议来适配结果。
