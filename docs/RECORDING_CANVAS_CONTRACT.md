# 固定原图像素尺度的录像输入合同

`project_canvas320_v1` 是显式选择的 collection 输入路线：把审核 ROI 的原 RGB 按
1:1 放进 320×320 灰色画布，再用一次 Pillow BILINEAR 变为 512×512。
所有合法 ROI 的原像素到模型像素比例都是 **8/5**。这是可独立检查的输入工程合同，
不代表人物检测、文字组检测或目标身份的真实录像质量改善。

旧单录像 `native`、集合默认 `project_pil_v1`、七字段 `ModelManifest`、既有
ONNX 预处理与旧派生 manifest 继续使用原路径。此增量没有修改已关闭的 spread-v2
协议、标签、候选权重或评分；该实验的训练来源仍是冻结提交 `61f629e`。
任何真实候选必须另行确定代码、输入合同、用途、预算和评分门槛。

## 1. 固定像素与观察范围

本合同只支持整数半开 ROI `[L,T,R,B)`，其宽高必须分别在 1…320。
320 是**已解码原图像素**单位，不是游戏世界单位或 DPI 无关单位。
任何一维超过 320、越界或非整数边界都会失败；不缩小、切块、截断、跳过样本，
也不把未审核的真实周边像素补入画布。

对于宽 `w`、高 `h`：

```text
pL = (320 - w) // 2          pR = 320 - w - pL
pT = (320 - h) // 2          pB = 320 - h - pT

model_x = (source_x - L + pL) * 8/5
model_y = (source_y - T + pT) * 8/5

source_x = model_x * 5/8 - pL + L
source_y = model_y * 5/8 - pT + T
```

四周填充 RGB `(114,114,114)`；左上取 floor，奇数余数放右下。185×235 ROI
的补边为左 67、上 42、右 68、下 43；有效模型左补边为 **107.2**，不能取整为 107。
原裁片不预先缩放。320 画布只 resize 一次，随后 RGB uint8 转连续 NCHW float32，
除以 `np.float32(255)`。不再执行 letterbox、rect、颜色随机交换或几何增强。

`outside_region_observed=false` 始终保留。灰边是合成常量，不是新增观察；
BILINEAR 会在有效内容边缘混合灰值。partial 参考不会因补边变为 complete，
omitted 视图不会因尺寸可容纳而进入训练。

## 2. Collection 材料化与完整重验

```python
from pathlib import Path
from maple_vision.recording_canvas_inputs import (
    materialize_collection_canvas_inputs,
    validate_collection_canvas_inputs,
)

receipt = materialize_collection_canvas_inputs(
    Path("research/reviewed-collection"),
    Path("research/canvas-inputs"),
    image_size=512,
)
verified = validate_collection_canvas_inputs(
    Path("research/reviewed-collection"), Path("research/canvas-inputs")
)
assert verified == receipt
```

对应 CLI：

```bash
maple-vision recording materialize-canvas-inputs research/reviewed-collection \
  --output research/canvas-inputs
maple-vision recording check-canvas-inputs research/reviewed-collection \
  research/canvas-inputs
```

新 manifest 为 `recording_collection_canvas_inputs` schema 1，合同名为
`project_canvas320_v1`。它保留 collection、assignment、reference、source group、
source sequence、ROI、sample ID、原始 split 和本次 split；额外记录固定 `input_spec`、
320 画布 RGB SHA、512 PNG/RGB SHA、完整变换和直接从原整数 annotation 得到的目标。
YOLO normalized xywh 使用 `.17g`，不从旧 YOLO 文本或旧 canonical 图反推。

创建前检查**全部已选择视图**的尺寸和总像素预算，再建立派生目录。校验器重新验证
整个 collection，从源裁片与原标签重建每个 PNG、标签和 manifest；修改框后重算自身
哈希仍然不通过。输入输出不能重叠；拒绝软链接、Windows junction、额外文件/目录、
跨 train/val 的相同派生 RGB，以及验证过程中的来源变动。
上限保持 256,000,000 派生像素、1 GiB 派生字节和原 annotation 元数据上限。

纯函数位于 `recording_source_canvas.py`：

| API | 返回值 |
|---|---|
| `canvas_input_spec()` | 不含可调参数的独立合同字典 |
| `canvas_geometry(width, height)` | 冻结 `CanvasGeometry`，严格检查尺寸 |
| `source_canvas_rgb(frame)` | 320×320 uint8 RGB |
| `canvas_model_rgb(frame)` | 512×512 uint8 RGB |
| `canvas_tensor(frame)` | 连续 NCHW float32 与 geometry |

这些函数接受的 `ImageFrame` 是已裁出的 ROI。推理入口则只接受完整、源绑定的录像帧，
内部按合同裁剪，调用者不能用已缩放图冒充原图。

## 3. 一次训练与实际输入见证

```bash
maple-vision model train-recording-collection research/reviewed-collection \
  --config research/reviewed-two-class-model.yaml \
  --output research/new-canvas-attempt \
  --input-contract project_canvas320_v1 --image-size 512 \
  --epochs 1 --batch 2 --nominal-batch-size 2 --seed 17 --threads 2
```

这是接口示例，不是对已关闭真实实验的重跑指令；`epochs=1` 也不是质量门槛。
Python API 为 `train_recording_collection_yolo(...,
input_contract="project_canvas320_v1", image_size=512)`。
不显式选择时仍使用 `project_pil_v1`；单录像入口不接受 canvas 合同。

训练前校验全部 ROI，然后复制并重验 `input_snapshot`，旁边生成 `project_inputs`。
独立的 `recording_canvas_runtime.py` 使用固定支持的 Ultralytics 8.4.218 局部
dataset、trainer、validator，保留原 CPU、epoch、optimizer/EMA/AdamW 实测预算。
没有修改全局训练库，也没有把新 receipt 改名后交给旧工厂。

三阶段分别是 `train`、`epoch_validation`、`final_validation`。每个阶段都检查
实际 native 预处理的 RGB、float32 tensor、原样本身份和目标；一次性局部 forward
pre-hook 继续核对网络实际收到的 tensor。hook 在 forward 正文前移除，不能进入
checkpoint 或 EMA 副本，warmup 不算已审样本观察。

训练网络 forward 接收 batch 字典，所以训练目标在真实 forward 参数处检查。
验证网络 forward **只接收图像**；验证目标在实际 native `update_metrics` 调用点
检查，不宣称验证网络消费了标签。receipt 分开记录：

| 字段 | 实际测量边界 |
|---|---|
| `measurement=native_preprocess_and_model_entry` | 预处理输出与网络输入 |
| `stages` | 三阶段预处理的 batch、image、逐样本次数和 tensor SHA |
| `model_entry_stages` | 三阶段真实网络输入；成功时必须逐项等于 `stages` |
| `train_target_measurement=native_forward_batch_dictionary` | 训练 forward 的实际目标 |
| `validation_target_measurement=native_metric_batch` | 验证指标入口的实际目标 batch |
| `validation_target_stages` | epoch/final validation 的逐样本目标覆盖 |

成功需要每个训练样本每 epoch 恰好一次、每个验证样本每 epoch 恰好一次，且最终
best 验证完整一次。漏阶段、重复样本、模型入口未发生、tensor 或目标发生改变都会
失败。失败保存私有快照、已产生的部分训练产物和未完成见证；不把已观测前缀当完整。
这些计数不是全局 forward 次数，也不能与模型导出或后续评分调用混在一起。

独立原生验收应从手绘源裁片用另一份明确的 Pillow paste/resize 和 numpy 公式
计算预期，捕获三个阶段实际网络输入及验证指标 batch；只比较预生成 PNG 尺寸不够。

## 4. 导出与严格模型合同

```bash
maple-vision model export-recording-canvas research/new-canvas-attempt \
  --output research/canvas-model
```

Python API 为 `recording_canvas_model.export_canvas_yolo(training, output)`。
导出前完整重验训练快照、派生输入、训练和输入见证、模型配置及 best checkpoint
哈希；复用一次 generic raw ONNX 导出。新模型包固定五个文件：

| 文件 | 内容 |
|---|---|
| `model.onnx` | 512 静态 raw_xywh ONNX |
| `onnx-manifest.json` | 原七字段核心 manifest 原字节 |
| `training.json` | 已完成训练报告原字节 |
| `export.json` | generic 导出报告原字节 |
| `recording-model.json` | 严格 canvas 模型 envelope |

envelope 绑定所有文件 SHA、合同与固定 spec、权重、collection/assignment、派生
manifest 和输入见证。`export.json` 中 `manifest.json` 是原 generic 导出阶段的
名称；新 envelope 明确指定该原字节现保存为 `onnx-manifest.json`。

`load_canvas_model(model, manifest)` 只做有界文件读取和保存证据的一致性检查，
不会加载原生模型，也不会重新训练、重新推理或声称重新计算质量指标。
保存的 `training.json` 含训练与开发验证目标，加载器读取它们是为核对输入合同和
阶段覆盖；这些目标不进入 `detect(frame)` 的模型输入、解码、配对或身份判断。
固定路径、字段集合、版本和数值类型都严格校验；bool 不能冒充版本/计数。
错误 hash、未知参数、路径逃逸、链接、错误类别/尺寸、旧 receipt 或不完整输入见证
会被拒绝。内部一致性不是外部签名或来源真实性证明。

旧 `ModelManifest.load` 会拒绝新的 envelope；新入口会拒绝不声明新合同的旧
manifest。`onnx-manifest.json` 是 bundle 内部 session 元数据，不能单独拿它通过
旧 crop-fit 入口后宣称满足新合同。

## 5. 源绑定推理、跟踪与重新推理

```bash
maple-vision recording track research/source-window \
  --output research/canvas-tracking \
  --model research/canvas-model/model.onnx \
  --manifest research/canvas-model/recording-model.json \
  --input-contract project_canvas320_v1 --detector-region 350 105 535 340

maple-vision recording verify-tracking research/source-window \
  research/canvas-tracking \
  --model research/canvas-model/model.onnx \
  --manifest research/canvas-model/recording-model.json \
  --input-contract project_canvas320_v1 --detector-region 350 105 535 340
```

这些是接口示例；真实推理需使用新登记的候选及其范围，不能把本页命令作为运行
已关闭真实候选的授权。候选、assigned candidate、actor 和 movement 评测命令
同样接受该显式选项，并继续完整重新推理与原评分合同。

Python 使用 `RecordingCanvasDetector(recording, model, manifest, region=...)`。
构造顺序为源 manifest/ROI → 320 尺寸检查 → envelope/core 校验 → 一次 ONNX
session。超大 ROI 在原生模型构造之前失败。检测时只接受原绑定窗口的完整尺寸、
局部帧序号、时间和 RGB；原 source offset/PTS 身份由录像 manifest 保留。

仅支持 `raw_xywh`。先在 float64 raw center 坐标减去有效浮点 padding，再复用
旧 decoder，以实际 ROI 宽高进行逆变换、裁剪和零面积丢弃，**然后** NMS 和候选
数量限制，最后加回原 ROI 原点。不能对整个灰色画布先 NMS 再裁 ROI；二者的 IoU
和保留结果可以不同。`end2end_xyxy` 可能已在图内 NMS，故新合同明确拒绝。

适配器是 `RecordingRegionDetector` 的新子类型，沿用实际 tracking/reinfer 的
模型身份绑定路径；新增 algorithm、完整 envelope/raw hash、spec 和 canvas
geometry 参与 detector identity 与 tracking window ID。换合同、模型、ROI 或
来源不能复用旧 replay 的验证身份。候选输出不读取 annotation，不进行姓名 OCR，
地图/资源/动作授权仍未知；人物文字空间关系也不会升级为目标身份。

## 6. 兼容与证据边界

旧 `recording_input_contract.py`、`recording_input_runtime.py`、`onnx_detector.py`
保持原文件字节。新派生输入与运行时记录自己的真实 implementation SHA，
不能把新源文件冒充成历史实现；新增入口也不会修改历史报告或权重。

固定尺度同时改变了一些 ROI 的对象大小、padding 占比、位置和插值相位。
工程验收不证明它修复了既有漏检或 2231 的身份锚点；native validation 的指标、
checkpoint 选择与原图 ROI 裁剪后的项目固定阈值评分仍须分别报告。
后续真实实验必须在本增量验收后另立协议，并保留失败、null、partial 和 uncertain。

## 7. 实际工程验收与下一候选入口

2026-11-29 的独立验收使用两个自绘来源：1 次训练、1 epoch、1 次 optimizer 更新，
实际训练输入 2 张、每轮与最终验证各 1 张。随后一次真实 ONNX 导出及两来源各 3 帧
tracking/reinfer，共 13 次 ONNX Runtime 调用（导出 smoke 1、tracking 6、reinfer 6）。
独立 oracle 核对实际 uint8、网络 tensor 与目标 batch；9 种修改内容并重算自身哈希的
模型包负例被拒绝。初版新增 95 项测试中，94 项非 native 在针对性运行逐项通过，
唯一 native 节点首次完整通过；没有把这些不同运行相加成一次完整回归。
完整来源、哈希及边界见[工程记录](../reports/recording-inputs/2026-11-29-canvas-contract/README.md)。

`scripts/audit_recording_canvas_architecture.py` 只检查固定同一拓扑的几何容量，
原图只供完整性检查，模型只接收零张量。`scripts/verify_recording_canvas_case.py`
是另一个固定候选入口，使用新的协议命名空间、唯一输出目录、相同已暴露来源分组与
参考、200 epochs/800 更新和 895 次登记检测预算。它要求新合同、原 baseline 字节、
全部输入、实际 native 源码、结构证明、训练与推理预算相符；`--check` 不创建尝试目录，
不构造模型。脚本存在不等于协议已登记或实验已运行。原 spread-v2 脚本和协议保持
原字节，不能用这条入口续训或覆盖旧失败候选。
