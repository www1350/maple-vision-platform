# 真实录像中的人物与文字组候选

这一入口把真实录像中人工复核的**人物可见身体**和**人物下方文字组**分开建模。模型输出多个候选，供现有多人跟踪、明确目标选择及独立评测使用；身体与文字组的几何关系另行记录。候选检测、文字组配对和人物身份保持是三项不同的结果。

实现由 [recording_dataset.py](../src/maple_vision/recording_dataset.py)、[recording_training.py](../src/maple_vision/recording_training.py)、[recording_candidates.py](../src/maple_vision/recording_candidates.py) 和 [recording_candidate_evaluation.py](../src/maple_vision/recording_candidate_evaluation.py) 提供。旧合成数据 schema、训练入口和历史失败候选保持各自原合同。

## 类别和复核范围

| 类别 | 标注及输出的含义 | 不从这个框推断的内容 |
|---|---|---|
| `player` | 当前画面中可辨认的人物身体可见部分，用原图整数框标注；遮挡部分不凭空补全。 | 角色所有权、职业、隐藏姿态及持续身份。 |
| `actor_caption` | 人物下方可见的文字组。可包含多行显示内容；应按复核约定框定实际可见部分。 | 这不等于已识别的姓名，也不表示完成 OCR 或确认文字属于某个人。 |

每份标注明确一个固定的原图 `region=[x1,y1,x2,y2]`，使用整数、右下边界不包含的坐标。完整复核的范围是该区域；区域以外的玩家、文字、背景和 UI 没有被这一候选观察。当前开发工作采用的区域是 `[350,105,535,340]`，它是原录像中的局部范围，不能称为全屏多人检测。

区域必须在原图内，所有对象框必须完整落在区域内。训练按同一区域从原始 RGB 图像裁剪；推理采用相同的固定区域，最后将检测框还原到原图坐标。区域变化会改变输入内容及身份，应另行登记，不能静默移动区域来改善已报告的成绩。

## 独立标注格式

标注 JSON 的 `schema_version` 为 1，`kind` 为 `recording_detection_annotations`，`domain` 为 `authorized_recordings`。它绑定 `session_id`、源文件 `source_sha256`、完整 source manifest 的规范化 `manifest_sha256`、复核人 `reviewer` 和 `region`。

`frames` 是实际复核的、有序且不重复的源帧子集。未列出的帧没有变成负例；不要求把未审帧伪装成完整复核。

| 每帧字段 | 合同 |
|---|---|
| `source_sequence` | 原片零基帧号，必须落在导入窗口内；与窗口内局部序号区别保存。 |
| `frame_rgb_sha256` | 对应原始解码 RGB 的 SHA-256，必须匹配录像 manifest。 |
| `split` | `train`、`val`、`evaluation` 或 `excluded`。 |
| `complete_classes` | 已在整个区域内完整复核的类别子集；列入某类表示该类所有可辨认对象都已审核。 |
| `objects` | `object_id`、`class_id`、原图整数 `bbox`；对象 ID 在一帧内唯一。 |
| `associations` | 仅明确复核的 `{player_id, caption_id}` 配对；两个 ID 必须分别指向人物和文字组，配对不能重复使用任一对象。 |
| `association_coverage` | `complete` 或 `partial`，说明配对复核的覆盖范围。它不等同于两个检测类别的完整性。 |
| `note` | 记录画面边界、遮挡或其他复核说明。 |

`complete_classes` 和 `association_coverage` 各自声明自己的复核范围。即使两类框都完整，某些身体与文字组的归属也可能无法确定；这些对象可以保留而不建立配对。框的存在也不证明跨帧是同一人物。

完整 source manifest 会先通过原有录像完整性验证。源帧像素、时间、序号及 PNG 哈希均必须一致，标注文件使用严格 JSON 解析，拒绝重复键、非有限数、未知字段及越界框。

## 创建和独立校验数据集

当前公开 API：

```python
from pathlib import Path

from maple_vision.recording_dataset import (
    create_recording_dataset,
    validate_recording_annotations,
    validate_recording_dataset,
)

recording = Path("artifacts/reviewed-recording")
annotations = Path("reviews/detection-annotations.json")
dataset = Path("artifacts/recording-detection-data")

validate_recording_annotations(recording, annotations)
create_recording_dataset(recording, annotations, dataset)
validate_recording_dataset(dataset)
```

对应 CLI 为：

```sh
maple-vision recording dataset artifacts/reviewed-recording \
  --labels reviews/detection-annotations.json \
  --output artifacts/recording-detection-data
maple-vision recording check-dataset artifacts/recording-detection-data
```

创建入口要求 train 和 val 均非空，而且每一个使用帧的 `complete_classes` 必须同时包含 `player` 与 `actor_caption`。没有完整标注的其他玩家或文字组不能当背景负例。若只有部分复核，可先保留在 annotation 中，待补足或排除；此入口没有隐式忽略区域或自动补标。

数据目录保存以下内容：

| 路径 | 内容 |
|---|---|
| `manifest.json` | 数据 scope、类别、区域、来源、分组及逐样本哈希。 |
| `source-manifest.json` | 原始录像 manifest 的精确字节。 |
| `annotations.json` | 原始人工标注的精确字节，包括 evaluation/excluded 的复核记录。 |
| `data.yaml` | 两类及 train/val 目录的固定声明。 |
| `sources/{源帧号:08d}.png` | 实际用于 train/val 的原始 PNG。 |
| `images/{train或val}/{源帧号:08d}.png` | 由固定 region 产生的裁剪 RGB 图像。 |
| `labels/{train或val}/{源帧号:08d}.txt` | 从独立原图框确定性转换的双类 YOLO 标签。 |

evaluation/excluded 的图像不复制进这个数据集，也不生成它们的 YOLO 训练标签；排除清单明确列出这些源帧。完整 annotation 存档用于来源和复核说明，模型训练只消费 train/val 的图像列表及 YOLO 标签。

独立校验不仅比较声明哈希，还重新打开存档源 PNG、按 region 重建裁剪像素，并从 annotation 的原图框重新计算 YOLO 标签。只修改标签再更新其哈希，仍会因几何不符而失败。校验还拒绝额外文件、软链接、输出与输入重叠、跨分组相同原始 RGB，以及 train/val 中相同的裁剪 RGB；运行期间文件变化也会失败。

数据集可以在原始导入目录不再存在时复验已经存档的 train/val 来源、裁剪及标签。未复制图像的 evaluation/excluded 仅有其身份及复核记录，不能声称在这里重新解码了那些画面。内部哈希一致性不认证外部来源或人工标注的语义正确性。

数据 scope 为 `authorized_recordings`，`split_unit` 固定为 `temporal_windows_development`。同一录像中的训练/验证窗口属于开发划分；它们不是独立会话，时间分开也不自动建立泛化成绩。

## 一次固定预算的真实录像训练

```python
from pathlib import Path

from maple_vision.recording_training import train_recording_yolo
from maple_vision.training import export_yolo

training = train_recording_yolo(
    Path("artifacts/recording-detection-data"),
    Path("artifacts/recording-candidate-training"),
    Path("local-model/actor-candidates.yaml"),
    epochs=40,
    image_size=640,
    batch=8,
    nominal_batch_size=64,
    seed=17,
    threads=2,
)
export_yolo(
    Path(str(training["weights"])),
    Path("artifacts/recording-candidate-model"),
    image_size=640,
    scope="authorized_recordings",
)
```

上述路径和预算仅说明 API，实际实验须在训练前登记自己的配置、数据、轮数、分组和评测规则。模型 YAML 必须是经过既有安全配置检查的本地检测拓扑，声明 `nc: 2`；程序不按模型名下载权重。

同一入口的 CLI 如下；`--config` 必须明确给出本地文件：

```sh
maple-vision model train-recording artifacts/recording-detection-data \
  --config local-model/actor-candidates.yaml \
  --output artifacts/recording-candidate-training \
  --epochs 40 --image-size 640 --batch 8 --nominal-batch-size 64 --seed 17 --threads 2
maple-vision model export artifacts/recording-candidate-training/run/weights/best.pt \
  --output artifacts/recording-candidate-model \
  --image-size 640 --scope authorized_recordings
```

训练从随机初始化开始，使用 CPU、`workers=0`、`pretrained=False`、固定种子和私有数据快照。几何及颜色增强参数固定为零，使用 AdamW、学习率 0.001；默认 native 路径仍可能构造训练库的变换与框过滤算子，这些参数及历史报告的 augmentation 字段不表示不存在该管线。训练期间依据 val 选择 best checkpoint，同时保留 last checkpoint。验证成绩用于这一次训练内部的 checkpoint 选择，不能再称为留出成绩。

预算范围为 1–200 epochs、64–1280 且为 32 倍数的输入边长、1–64 batch 和 1–8 个 PyTorch 线程，另有 batch×输入面积上限。`nominal_batch_size` / `--nominal-batch-size` 为 1–1024 的整数且不得小于 batch，默认 64 与既有训练行为一致。它显式传给训练库的 `nbs`，影响梯度累积；取值等于 batch 时，每个完成的训练批次都可更新参数。轮数本身不能说明实际发生了多少次参数更新。

新生成的成功和失败报告均包含 `training_progress`。程序在真实优化器上安装 step post-hook，记录实际 `optimizer.step` 调用数，再核对 live EMA updates 与 AdamW state 的 step 计数；同时记录实际 loader batch、梯度累积、已开始／已完成批次、完整 epoch 和每轮更新明细。计数缺失或不一致、运行中重启／替换优化器／改变批次设置、零次更新或未完成固定预算，都会保留失败报告，不能标记训练完成。hook 与本次注册的 callback 在退出时清理。历史报告没有这些实测字段，不补写推算值作为历史实测。

例如 5 张训练图、batch 4、8 epochs 共 16 个训练批次，在当前固定训练库下，nbs 64 累积到 16 个批次才更新，实测为 1 次；nbs 4 则实测 16 次。原 2 张图、batch 2、1 epoch 的原生 smoke 也确实更新 1 次，因为训练库会把累积上限缩到可用总批次数。独立测试检查真实 AdamW 调用、内部 step 和可训练权重变化，不把导出成功视作训练已发生的唯一证据。

程序另记录实际线程数、依赖版本、数据/annotation/配置哈希及 best/last 权重哈希；结束时重新验证源数据、私有快照和配置。临时的库运行设置由既有 offline guard 恢复。

一旦开始了一个输出目录，中途失败会保留输入快照、部分训练 run 和 `training-failure.json`。已存在的路径不能覆盖重跑；修复后的新尝试需使用新目录并保留前次记录。训练完成和 ONNX 导出通过只说明工程步骤完成，实际候选质量由独立参考评测。

训练入口另有显式 `input_contract="project_pil_v1"` / `--input-contract project_pil_v1`，将训练、每轮验证和最终 best 验证的实际图像输入对齐到平台 PIL 路径，保留原始快照并生成单独的派生图像和标签。默认 `native` 保留已有行为。该模式、坐标合同、实际输入观察与质量边界见[录像输入合同](RECORDING_INPUT_CONTRACT.md)；本项工程未重跑已冻结的真实候选。

## 固定区域推理与原图坐标

`RecordingRegionDetector(recording, model, manifest, *, region, confidence_threshold=0.25, iou_threshold=0.45)` 要求模型 manifest 的 scope 为 `authorized_recordings`，类别顺序恰为 `("player", "actor_caption")`。

每次 `detect(ImageFrame)` 都核对完整帧的尺寸、窗口内序号、时间和 RGB 哈希，随后裁剪固定 region。ONNX 的 letterbox 逆变换先给出裁剪图坐标，wrapper 再加一次 region 的左、上偏移，返回原图坐标。每帧最多允许 128 个候选，超过预算会明确拒绝，不静默截取一部分并宣称完整观察。

源、region、模型 manifest、实际加载模型哈希、解码/NMS 门槛和运行设置进入身份。调用前后及读取身份时核对模型状态；修改阈值或运行身份后，不能沿用原来的证据。`identity_metadata` 返回分离快照，改动该字典不改变定位器本身。

这个检测器逐帧只使用当前输入像素，不像光流追踪器那样消耗前帧状态。它的检测框可以供原有明确目标选择使用；名字、角色归属和遮挡期间身份没有因此得到确认。

`recording track`、`verify-tracking`、`benchmark-actor`、`benchmark-movement` 和 `benchmark-candidates` 均接受 `--detector-region x1 y1 x2 y2`。区域推理同时要求 `--model` 和 `--manifest`，与 `--actor-flow`、`--actor-cue` 互斥。例如，针对同一个导入窗口生成及复算 replay：

```sh
maple-vision recording track artifacts/reviewed-recording \
  --model artifacts/recording-candidate-model/model.onnx \
  --manifest artifacts/recording-candidate-model/manifest.json \
  --detector-region 350 105 535 340 \
  --output artifacts/recording-candidate-replay
maple-vision recording verify-tracking artifacts/reviewed-recording \
  artifacts/recording-candidate-replay \
  --model artifacts/recording-candidate-model/model.onnx \
  --manifest artifacts/recording-candidate-model/manifest.json \
  --detector-region 350 105 535 340
```

这些命令绑定导入窗口及模型；明确选定某个人时，`recording track` 还需要既有的 `--actor-selection` 记录。没有该记录的候选 replay 不代表已经选定用户角色。

## 身体与文字组的相互唯一几何

`pair_actor_candidates(detections, *, config=None)` 接受原图候选，返回身体、文字组索引及对应关系。默认配置为：

| 字段 | 默认值 |
|---|---:|
| `min_confidence` | 0.25 |
| `min_vertical_gap` | −2 像素 |
| `max_vertical_gap` | 32 像素 |
| `max_horizontal_center_offset_ratio` | 人物框宽度的 0.75 |

文字组上边缘与身体下边缘的距离需落在允许区间；文字组的水平范围要包含身体中心，两个中心的横向距离也不能超过约定比例。−2 像素下限允许少量框重叠，水平范围比较含边界；这些是显式几何容差。

只有“这个身体仅连接一个文字组，并且这个文字组也仅连接这个身体”时，状态才是 `spatial_hypothesis`。没有候选、多个文字组或竞争身体均返回 `unknown`，不会用最近者强行消除歧义。报告始终包含 `identity_verified=false` 和 `ocr_performed=false`。

这里的唯一性只覆盖 region 内、超过当前门槛且由模型实际输出的候选。漏检的其他玩家不会出现在竞争图中，所以相互唯一也不能证明文字真正属于该人物，更不能作为自动换人或遮挡后恢复的授权。

## 候选、状态和选人的分层评测

默认门槛有三个层次：ONNX 候选解码为 **0.25**，时序状态接纳检测为 **0.5**，既有目标选择为 **0.7**。低于后两者的候选仍可能有诊断价值，但“产生框”不等于“选中了目标”。这些分数是模型输出，不能解释为经过标定的人物身份概率。

独立评测应分别报告：

- **原目标候选召回。** 在明确可辨认的原目标参考中，是否存在一个达到 IoU 门槛的 raw `player` 候选；与既有选择器的结果分开。
- **区域内完整检测质量。** 仅在对应类别完整复核的帧中计算一对一 TP/FP/FN、精确率和召回率；部分其他玩家参考不能支持全体人物 precision。
- **配对质量及覆盖率。** 对明确复核的对应关系报告错误跨人配对、正确配对及弃权；partial 配对参考不能支持完整配对 precision。
- **原有身份评测。** 仍保留错人、定位不匹配、等待和永久失效；独立参考中的 uncertain 继续切断身份连续性。

候选评测入口为：

```python
from maple_vision.recording_candidate_evaluation import benchmark_recording_candidates

benchmark_recording_candidates(
    recording,
    replay,
    labels,
    output,
    detector,
    iou_threshold=0.5,
    pairing_config=None,
)
```

对应命令在评分前完整重新推理并验证 replay，独立参考只能包含 `evaluation` 和 `excluded` 分组，且其 region 必须与检测器绑定的 region 相同：

```sh
maple-vision recording benchmark-candidates artifacts/reviewed-recording \
  artifacts/recording-candidate-replay \
  --labels reviews/candidate-evaluation.json \
  --model artifacts/recording-candidate-model/model.onnx \
  --manifest artifacts/recording-candidate-model/manifest.json \
  --detector-region 350 105 535 340 \
  --iou-threshold 0.5 \
  --output artifacts/recording-candidate-evaluation.json
```

`class_metrics_on_complete_frames` 按类别保存完整复核帧中的既有检测评测结构，包括帧数、TP/FP/FN、precision/recall 及 AP。`pair_metrics_on_complete_frames` 只使用两类均完整且 `association_coverage=complete` 的帧，报告 `reference_pairs`、`proposed_pairs`、`correct`、`incorrect`、precision 和 recall。没有匹配到参考对象的提议配对也算错误；空分母返回 `null`。partial 帧保留诊断记录，但不加入不受其复核覆盖的分母。诊断覆盖全部源帧，并保留原始候选索引；几何配对报告的 `identity_verified` 仍为 false。

对于只提供了部分明确对象的 evaluation 帧，`known_reference_coverage` 单独报告每类的已提供参考数、同类一对一 IoU 匹配数和 `recall_of_provided_objects`。它只衡量这些正参考的覆盖；未匹配的预测不算 FP，`precision` 固定为 `null`，`unmatched_predictions_graded=false`。已提供参考为空时覆盖率同样为 `null`。这个分母不包含未标出的对象，因此不能称为区域内全体对象的 recall，也不能替代上面的完整复核检测成绩。

模型预测不得反向生成自己的参考标签。实际协议、来源、候选预算及成绩属于对应实验记录；本合同本身不提供质量达标结论，也不替代全屏、独立会话、真实地形或动作效果验收。

## 多来源训练与原始参考的评分投影

多段录像采用独立的 [recording collection](RECORDING_COLLECTIONS.md)，不把旧单来源 schema 冒充多来源。`model train-recording-collection` 在完整来源分组上训练，固定使用 `project_pil_v1`，报告保留 assignment 与各来源身份。原始 annotation 不因新实验用途被改写。

`recording project-reference` 从集合的全部已选择帧生成明确评分投影：val 使用 `development_validation`，train 使用 `development_diagnostic`。`recording benchmark-assigned-candidates` 同时核对原始标签、投影、集合和源录像，再调用本节的既有评分器完整重推理。它不能事后挑选容易帧，也不能将未分配的 excluded 或 partial 参考自动纳入完整评测。不同 ROI 仍需独立 replay 与报告，所有当前集合分数均明确不属于独立会话验收。
