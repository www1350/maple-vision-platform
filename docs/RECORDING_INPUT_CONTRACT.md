# 录像训练与实际识别的图像输入合同

`model train-recording` 新增显式选项 `--input-contract project_pil_v1`，用于让训练、每轮验证和最终 best checkpoint 验证使用与平台 ONNX 入口一致的 RGB 图像和 float32 数值。默认 `native` 保留既有训练路径。该选项仅作用于真实录像数据训练入口，不更改合成训练入口或既有模型 manifest。

后续多来源入口 `model train-recording-collection` 默认使用同一像素合同，另以 `recording_collection_project_inputs` 记录每个来源、ROI 和独立 assignment。原本 excluded 的完整参考只有经过明确分配才进入集合；原始 split 保留。[集合与用途合同](RECORDING_COLLECTIONS.md)

集合入口另外支持显式 [`project_canvas320_v1`](RECORDING_CANVAS_CONTRACT.md)：原 ROI 按 1:1 放入 320 画布，再一次 resize 到 512。它使用独立的材料化、原生输入见证和模型 envelope，默认仍是本文的 `project_pil_v1`。旧派生格式及其参与哈希的源码未改，新的工程合同也不追改旧实验结果。

这项工程来自 [PR #93 的固定诊断](../reports/recording-reviews/2026-11-29-candidate-fit/README.md)：185×235 的原 ROI 在平台入口中缩放到 403×512，原训练库 loader 缩放到 404×512，验证还使用了不同的矩形补边。在原六张图上，训练图输出明显受输入路径影响；验证图在所有已登记路径下仍漏检。输入一致性消除的是一个已知差异，不能独立证明真实检测精度达标。

## 1. 显式选择，保留原始数据

```python
from pathlib import Path
from maple_vision.recording_training import train_recording_yolo

result = train_recording_yolo(
    Path("artifacts/new-reviewed-dataset"),
    Path("artifacts/new-registered-attempt"),
    Path("local-model/actor-candidates.yaml"),
    epochs=40,
    image_size=512,
    batch=4,
    nominal_batch_size=4,
    seed=17,
    input_contract="project_pil_v1",
)
```

CLI 对应 `maple-vision model train-recording ... --input-contract project_pil_v1`。例子说明接口，不是对已关闭实验的重跑指令；真实候选须先登记数据用途、拓扑、预算和评测方式。

程序仍先严格验证源数据集并复制为 `input_snapshot`。新模式在其旁边创建 `project_inputs`，从快照中的原始整数框与固定 ROI 生成派生 PNG、YOLO 标签及 manifest。原始快照和派生输入各自验证，不能用重写原始图像或标签来隐藏两条路径的差别。evaluation/excluded 图像仍不进入训练；原 annotation 的完整性要求与单录像开发划分不变。

派生输入绑定源数据集与 annotation 哈希、源帧身份、分组、实际缩放与补边、图像文件及 RGB 哈希、标签和对象数量。创建前检查派生像素预算，生成过程中限制文件总字节与 manifest 大小；拒绝输入输出重叠、软链接、额外文件以及跨 train/val 重复的派生 RGB。缓存清理只允许约定的原生 label cache，不能通过删除未知文件使校验通过。

## 2. 像素与坐标

平台的输入步骤为 RGB → Pillow BILINEAR → 按实际取整尺寸居中补 114 → NCHW float32 → 除以 float32 的 255。新模式复用同一图像步骤，既有 `onnx_detector.preprocess` 输出保持兼容。

变换必须分别记录实际 `scale_x` 和 `scale_y`。例如 185×235 到 512×512，实际尺寸为 403×512，左右补边分别为 54 和 55。完整 ROI 的模型坐标是 `[54, 0, 457, 512]`；不能用一个未取整的名义缩放系数代替两轴实际比例。

标签直接从源 annotation 的整数框计算，先减 ROI 原点，再乘对应实际比例、加补边，最后归一化到输入边长。不从已经格式化的旧 YOLO 文本反推原框，也不额外取整。运行时预测框的逆变换和 ROI 裁剪继续沿用平台既有规则。

## 3. 实际训练与验证管线

派生 PNG 已经是指定边长的方图，但这本身还不够：原生检测训练器会强制验证集走 rect 模式，`pad=0.5` 可把 512 方图再变成 544 方图；把增强参数设为零也不等于不构造增强算子。

因此新模式使用局部的 dataset、trainer 和 validator，明确关闭增强与矩形扩展，固定图像尺寸和通道顺序。图像格式转换不依赖随机数决定是否交换 BGR/RGB。训练、epoch 验证与最终 best 验证均检查像素、float32 数值、标签、对象数量和类别。原生 batch loader、shuffle、collate 与优化器仍被使用，不通过全局替换训练库行为来实现新合同。

本次适配的原生版本为固定依赖中的 Ultralytics 8.4.218；新模式遇到不支持的版本会明确失败。默认 native 模式不受这个新增限制。重依赖仍延迟加载，纯导入模块或使用无训练功能不需要安装 PyTorch / Ultralytics。

成功报告增加 `derived_inputs` 和 `input_pipeline`。后者的测量边界明确为 `native_preprocess_output`，记录实际经过各阶段的图像；它不是全局 model forward 计数。独立原生测试另外在模型入口捕获 tensor，验证训练和两种验证路径在预处理之后没有再次改变输入。失败保留原始快照、派生文件、部分 checkpoint 和失败收据；观察记录不足不能标记完整成功。

## 4. 验证范围与质量边界

独立检查使用自行构造的像素和整数几何，包括不同纵横比、奇数补边、上下采样、颜色通道、边界与小框。预期像素由独立 Pillow 计算生成，实际 native dataset/format/collate/model-entry 输出与其对照；不能只让两个调用同一个 helper 的函数互相证明正确。

首次输入合同增量（PR #94）没有新增死亡之林模型训练或旧模型推理，也没有改变已冻结数据、权重、阈值或结果。新模式通过只能证明输入合同成立，不能改写 [85 帧零检出的结果](../reports/recording-reviews/2026-11-29-candidate-fit/README.md)。后续候选另行登记和保存结果。

即使输入 tensor 一致，原生 validation 与实际 ONNX 评测仍可能不同：置信度/NMS、最佳 F1 曲线汇总、灰色补边上的预测，以及逆变换后裁剪的坐标空间，都影响指标。候选是否可用继续由实际平台入口的独立参考评测决定。

## 5. 下一步实验的前置条件

1. 建立显式的多来源数据与用途分配，引用冻结的 source/annotation，避免源帧编号、ROI 和同名文件碰撞。按来源及相邻内容分组；不能把连续近静态帧随机分开后声称独立验证。
2. 对新增多人参考确定新的 train/val/评测用途。Ⅰ的 30 帧具备两类及配对完整复核；Ⅱ的 8 帧只有身体类别完整，不能直接作为普通双类训练的完整负例。冻结的 `excluded` 原文件保留，另建分配记录。
3. 在训练前按实际输入尺寸审查检测头的 stride、DFL 支持及所有参考框四侧距离。结构能否完整表示框与能否达到某个 IoU 阈值是不同问题，不能把容量审查当成准确率结果。
4. 冻结新的配置与单次候选预算，随后运行实际 ONNX 入口、多人候选、身份和失败回放评测。原两轮失败实验继续保留。

对新Ⅰ参考已经完成一次[纯几何预览](../reports/recording-input-contract/2026-11-29-project-pil-v1/reference-capacity-preview.json)，没有读取图像、构造模型、训练或推理。120×140 的 ROI 变到 512 方图后宽 439 像素；60 个文字组的宽度约 172–176 像素，原 stride 4/8、reg_max 8 的逐边训练支持无法完整覆盖这些框。逐框检查还表明只比较总宽上限不够，网格锚点位置也会影响四侧是否同时有支持。报告中 320 输入或 reg_max 16 只是未选择的数学对照，不是已登记模型。下一次真实训练需先对最终分组和实际 native 标签/loss 再做容量审查。

工程检查与最终提交的跨平台 CI 收据由本增量 PR 记录；不追加只为保存自身提交号而触发新一轮归档的提交。

上述多来源前置工程现已在 [36 帧来源分组集合](../reports/recording-collections/2026-11-29-source-groups-v1/README.md) 实际运行。已选择的新 512/reg_max 16 配置完成一次原生 float32 标签、候选掩码及 DFL 四侧支持审查，132/132 个对象具备完整表达锚点。该结果与先前未选择的纯数学对照分别保存，不追改历史报告。实际准确率仍以新候选的登记实验为准。
