# 从原始特征点连续跟踪人物位置

`ActorFlowDetector` 是实验性的、绑定一个已复核源帧的离线定位器。它在起始人物框内选取原始特征点，在后续连续帧中跟踪这些点，并输出人物框的平移假设，供已有[目标选择](ACTOR_SELECTION.md)和[独立身份评测](ACTOR_EVALUATION.md)使用。实际录像的成绩及失败区间由[限定实录案例](../reports/recording-reviews/2026-11-28-dead-forest-ii-flow/)保存；本页描述接口、算法和复验合同。

**本次限定实录未通过：校准后正确选中目标为 0/48。** 仅校准帧产生检测，第一张后续帧因原始特征保留率不足而永久停止。该接口目前用于复现实验与失败分析。

每帧最多输出一个 `player` 检测框。该方法不检测其他玩家、怪物或地形，不训练通用人物检测模型，也不确认角色所有权或启动游戏输入。连续位置估计是否改进，必须通过独立参考判断。

## 方法与固定参数

算法版本为 `frozen-origin-lk-v1`，实现见 [actor_flow.py](../src/maple_vision/actor_flow.py)。

1. 在人工复核的锚点帧中，将 RGB 转为灰度，用人物框限制 Shi–Tomasi 特征点的中心位置。种子按 `y`、再按 `x` 排序，形成固定的原始编号；后续不会增加新编号。
2. 对相邻帧运行正向和反向金字塔 Lucas–Kanade 光流。每个方向都检查 `status`、有限坐标、画面边界和图像块误差，再检查返回上一帧的误差。
3. 计算每个存活点相对于其原始种子的累计位移，对 `x`、`y` 分别取中位数。剔除与该平移量偏差过大的点；剔除后不重新拟合平移量，也不插值补点。
4. 检查剩余点数、占原始种子的比例、空间分布和相邻帧平移增量。人物框只按平移量移动，保留原始宽高；投影越界时停止输出。

OpenCV 调用固定使用 `flags=0`，图像块误差是窗口内平均 L1 差异。仅对 `status=1` 的点读取这项误差；未找到光流时，该误差未定义。参数含义见 [OpenCV `calcOpticalFlowPyrLK` 文档](https://docs.opencv.org/4.x/dc/d6b/group__video__track.html)。

`ActorFlowConfig().to_dict()` 的完整默认配置如下。这组参数在本次实录推理前冻结；没有依据成绩搜索阈值或人物框。

```json
{
  "schema_version": 1,
  "max_features": 64,
  "quality_level": 0.01,
  "min_distance": 2.0,
  "block_size": 3,
  "window_size": 15,
  "pyramid_levels": 2,
  "max_iterations": 30,
  "epsilon": 0.01,
  "min_eigenvalue": 0.0001,
  "min_points": 6,
  "min_retained_fraction": 0.5,
  "max_forward_backward_error": 1.0,
  "max_patch_error": 25.0,
  "max_translation_residual": 1.5,
  "min_spread_fraction": 0.2,
  "max_step_pixels": 32.0,
  "max_frame_gap_ms": 100
}
```

| 参数组 | 当前含义 |
|---|---|
| `max_features`、`quality_level`、`min_distance`、`block_size` | 最多提取 64 个原始 Shi–Tomasi 点；质量比例 0.01，点距至少 2 像素，角点计算块为 3×3。 |
| `window_size`、`pyramid_levels` | 各层 LK 窗口为 15×15；最大金字塔层号为 2，即允许层 0、1、2。 |
| `max_iterations`、`epsilon`、`min_eigenvalue` | LK 最多迭代 30 次，收敛位移门槛 0.01，最小特征值门槛 0.0001。 |
| `max_forward_backward_error`、`max_patch_error` | 往返误差最多 1 像素；正、反两个方向的图像块误差均最多 25。 |
| `max_translation_residual` | 每个点的累计位移与分量中位数之间的欧氏距离最多 1.5 像素。 |
| `min_points`、`min_retained_fraction` | 至少存活 6 个原始点，且至少保留全部原始种子的 50%；两个条件同时成立。 |
| `min_spread_fraction` | 当前存活点的横向、纵向跨度，分别至少达到原始人物框宽、高的 20%；锚点也接受同一检查。 |
| `max_step_pixels`、`max_frame_gap_ms` | 相邻帧累计平移量之差最多 32 像素；时间必须增加，间隔最多 100 毫秒。 |

可用 `--flow-config` 指定完整配置 JSON。配置解析拒绝缺失或多余字段、错误类型、非有限数和越界值；`block_size` 与 `window_size` 必须是奇数。输入画面上限为 200 万像素，配置允许的特征点上限为 128。更改配置会改变规格身份，应生成新的规格和回放，并按新的实验单独登记。

## CLI 使用

先按[录像导入说明](RECORDINGS.md)导入完整、有界的连续窗口。光流依赖可选的 OpenCV；在仓库环境中可以安装：

```sh
python -m pip install -e ".[video]"
```

下面帧号和坐标仅说明命令格式，应替换为实际复核信息。`--source-frame` 是原片的零基帧号，不是窗口内序号。`--actor-bbox` 使用原图整数坐标 `x1 y1 x2 y2`，右、下边界不包含在框内。

```sh
python -m maple_vision recording actor-flow artifacts/recording \
  --source-frame 300 --actor-bbox 100 100 124 132 \
  --reviewer reviewer --subject target-A \
  --output artifacts/actor-flow.json

python -m maple_vision recording select-actor artifacts/recording \
  --source-frame 300 --bbox 100 100 124 132 \
  --reviewer reviewer --subject target-A \
  --output artifacts/actor-selection.json

python -m maple_vision recording track artifacts/recording \
  --actor-flow artifacts/actor-flow.json \
  --actor-selection artifacts/actor-selection.json \
  --output artifacts/flow-tracking

python -m maple_vision recording verify-tracking artifacts/recording \
  artifacts/flow-tracking --actor-flow artifacts/actor-flow.json

python -m maple_vision recording benchmark-actor artifacts/recording \
  artifacts/flow-tracking --actor-flow artifacts/actor-flow.json \
  --labels artifacts/independent-actor-labels.json \
  --output artifacts/flow-identity-score.json
```

光流规格和目标选择分别保存定位方法与人工选定对象；首次创建时应采用同一复核锚点。已有冻结选择的实验应直接复用原文件。独立标签需要另外复核，不能从预测生成参考答案。

`--actor-flow` 支持 `recording track`、`verify-tracking`、`benchmark-actor`、`benchmark-movement`。它与 `--actor-cue`、`--model`、`--manifest` 互斥；加载失败会报错。生成规格和回放的目标路径必须是新路径；光流规格应保存在录像目录之外。

如需评测运动，在 `track` 时加 `--movement`，再对该回放运行 `benchmark-movement` 并提供独立运动标签。当前光流只输出人物位置，缺少地形、镜头补偿或绳索关系时，运动候选仍可能未知。图形选人页继续导出 `actor-selection.json`，光流规格通过本节 CLI 创建。

## 每一遍都必须创建新的检测器

光流检测器有运行状态。构造时读取并校验锚点；`detect()` 从等待锚点开始，锚点之前返回空结果，到达锚点时才开始输出。进入跟踪状态后，局部帧号必须严格连续，时间间隔必须满足配置。

| 状态 | 行为 |
|---|---|
| `waiting` | 只等待指定锚点，不为更早画面生成位置。跳过锚点直接进入后续帧会永久失效。 |
| `tracking` | 传播仍然存活的原始点，通过全部质量条件后输出一个平移人物框。 |
| `invalidated` | 保存第一次失败的序号、时间及原因，后续有效输入返回空结果。再次传入锚点不会重启。 |

点数、保留率、分布、往返一致性、平移幅度或画面边界检查失败都会停止本次跟踪。帧类型、尺寸、锚点像素／时间、OpenCV 运行环境不符等问题会报错并使检测器失效。点从活跃集合中删除后不会补回；人物再次出现也不会恢复这次跟踪。

`is_fresh` 在首次 `detect()` 调用后即为 `False`，包括只处理了一张锚点前画面的情况。读取 `identity_metadata` 或 `diagnostic_state` 不消费实例。`track_recording` 和 `verify_recording_tracking` 在入口拒绝已消费的 `ActorFlowDetector`；`benchmark_actor_recording` 内部会完整调用一次 `verify_recording_tracking`，因此同样需要新的实例。

Python API 的主要入口如下，规格参数 `specification` 是文件路径：

| API | 用途 |
|---|---|
| `build_recording_actor_flow(recording, *, source_sequence, actor_bbox, reviewer, subject, config=None)` | 校验源与种子，返回规格字典。 |
| `create_recording_actor_flow(recording, output, *, source_sequence, actor_bbox, reviewer, subject, config=None)` | 创建新的规格文件，并返回同一规格。 |
| `ActorFlowDetector(recording, specification)` | 为一次连续遍历创建检测器。 |
| `detect(ImageFrame)` | 按窗口内局部帧序处理，返回空元组或一个 `Detection("player", bbox, confidence)`。 |
| `identity_metadata`、`diagnostic_state`、`is_fresh` | 分别提供静态身份、当前诊断快照及实例是否尚未消费。 |

每次调用传入一个新实例即可：

```python
from pathlib import Path

from maple_vision.actor_flow import ActorFlowDetector
from maple_vision.recording_actor_evaluation import benchmark_actor_recording
from maple_vision.recording_tracking import verify_recording_tracking

recording = Path("artifacts/recording")
specification = Path("artifacts/actor-flow.json")
replay = Path("artifacts/flow-tracking")

verify_recording_tracking(recording, replay, detector=ActorFlowDetector(recording, specification))
benchmark_actor_recording(
    recording,
    replay,
    Path("artifacts/independent-actor-labels.json"),
    Path("artifacts/flow-identity-score.json"),
    detector=ActorFlowDetector(recording, specification),
)
```

不能先消费同一实例做预览、暖机或抽帧检查，再把它交给完整遍历。GIF 抽样仅影响显示哪些帧；录像处理仍按顺序检测全部帧。通用 `vision benchmark` 的抽样／暖机流程没有接入这个有状态检测器。

## 保留率与目标选择的关系

输出的 `confidence` 等于“本帧通过全部过滤的原始点数 ÷ 锚点的全部原始种子数”。锚点通过初始化检查时为 1.0；后续丢点只会降低这个比例。它是特征保留率，不能解释为经过标定的身份正确概率。

光流默认要求保留率至少 0.5，已有 `ActorSelectionConfig.min_confidence` 默认值仍是 **0.7**。例如起初有 10 个点，后来剩 6 个，光流在其他条件通过时可以输出置信度 0.6 的定位框；目标选择器会按原有低置信度规则永久失效。即使光流继续输出位置，这次人物选择也不会重新激活。

因此需要分别检查检测器首次失效和选择器首次失效，不能把“有检测框”全部记成“正确选中人物”。本增量没有放宽选择阈值或抬高输出分数。独立身份评测保留等待、失效、错人和定位不匹配在可见目标分母中。

## 来源、种子与运行身份

规格绑定完整录像 manifest 的规范化哈希、源视频 SHA、会话、尺寸、帧数、窗口起点、时基与视频时钟。锚点另绑定局部序号、原片帧号、时间、原始 PTS、RGB 哈希、人物框和复核说明，同时记录完整配置、种子数量与种子坐标哈希。

种子身份使用按 `y`、`x` 排序的小端 `float32` 坐标编码。规格不保存原图像素或后续位置表；每次构造从已校验的原始锚点重新提取种子，并核对数量及哈希。锚点纹理不足可以形成规格，实际到达锚点后会明确记录质量失败。

静态 `identity_metadata` 还记录算法、灰度光流方法、固定框平移、误差语义、OpenCV 版本与构建信息哈希、线程数、优化及 OpenCL 状态、NumPy 版本和数值类型。当前点集和第一次失败保存在独立的 `diagnostic_state` 中；返回给调用者的两类字典均为分离快照，修改快照不会改变检测器状态。

报告标记 `flow_identity_bound=true`、`requires_fresh_instance_for_each_pass=true` 和 `score_is_calibrated_probability=false`，仍保持 `model_identity_bound=false`。光流延迟加载 OpenCV，不修改进程全局线程、优化或 OpenCL 设置，并在构造及活跃处理时检查运行身份。复验需要对应的来源、规格和运行环境；哈希一致性本身不认证人物身份。

## 多人、背景和遮挡边界

人物框限制的是**角点中心**。LK 的窗口和金字塔仍读取周围像素；人物框内部也可能含有背景、衣物效果或重叠的其他人物。这个实现没有前景分割，不能声称所有点都属于目标身体。亮度变化、动画形变、遮挡和邻近物体的不同运动均可能使点失效或偏向其他纹理。相关光流假设见 [OpenCV 光流教程](https://docs.opencv.org/4.x/d4/dee/tutorial_optical_flow.html)。

该检测器每帧只有一个候选，无法向既有选择器提供其他玩家的竞争框。选择器保留原有竞争检查，但它不能检查检测器没有输出的人物。平滑位移、低往返误差和同一轨迹编号，都不能单独证明多人重叠时仍保持目标身份。

人工 `uncertain` 是独立评测参考状态，不参与光流推理，也不会被用来触发停止。如果光流穿过一段身份不确定的画面并在后段产生位置，后段框与独立可见参考的吻合只说明后段定位情况；中间的身份连续性仍然未知。当前没有原始特征补点、全图重新搜索、外观更新或自动重识别机制。

原人物框宽高固定，姿态、朝向和可见身体范围变化时，框与实际身体可能不一致；应由独立 IoU 评测记为定位误差。人物运动、镜头运动和世界坐标运动也不能仅靠这个框区分。

## 冻结案例的复现和解读

[verify_recording_flow_case.py](../scripts/verify_recording_flow_case.py) 对一个登记的完整窗口执行以下流程：核验源视频及冻结输入，导入原片，创建光流规格，用新实例生成回放，再用新实例复验并评分，最后用第三个新实例收集动态诊断。第三遍的逐帧检测必须与已验证轨迹完全相同。

```sh
python scripts/verify_recording_flow_case.py \
  --source "/private/Desktop 2026.11.27 - 00.29.27.02.mp4" \
  --output artifacts/dead-forest-ii-flow-reproduction
```

默认案例目录为 `reports/recording-reviews/2026-11-28-dead-forest-ii-flow`，可用 `--case` 指定另一个目录。输出路径必须不存在。脚本核验 `reference-freeze.json` 中绑定的标签、source manifest、selection 和协议，以及协议绑定的历史对照文件；前三项必须与历史对照逐字节相同。历史 RGB 失败报告保持原记录，脚本读取已有对照评分，不在本次重新运行旧方法。

本次登记窗口为源帧 2220–2304，共 85 帧；光流沿用第 2231 帧的已复核人物框 `[451, 222, 474, 252]`。前 11 帧及校准帧不进入校准后的成绩：后续范围 2232–2304 包含 **48 帧明确可见目标、25 帧人工不确定**。报告分别保留 2232–2269 的 38 帧、2270–2294 的 25 帧不确定和 2295–2304 的 10 帧后段，不跨不确定区间累计连续成功。

完整输出保存规格、跟踪报告、轨迹、GIF、身份评分、逐帧光流诊断和汇总。汇总记录各段成绩、第一次目标选择失效、低于选择门槛的检测帧、输入／历史对照／实现文件哈希，以及独立会话评测和自动重识别是否完成。运行中冻结输入、历史对照或实现文件发生变化时，脚本拒绝生成最终汇总。

### 此次实录结果

冻结参数的单次运行仅在校准帧 2231 输出检测。校准后的正确目标帧为 **0/48**，与同一锚点的上一版固定 RGB 线索结果相同；三个新实例生成、复验和诊断的逐帧检测相符。

| 区间 | 独立参考 | 正确选中目标 |
|---|---|---|
| 2232–2269 | 38 帧可辨认目标 | 0/38 |
| 2270–2294 | 25 帧人工不确定 | 保持未知，不计入可见分母 |
| 2295–2304 | 10 帧可辨认目标 | 0/10 |

锚点提取了 27 个原始点。第 2232 帧的正向、反向、往返过滤和位移一致性过滤均剩 10 个点，保留率为 `10/27 ≈ 0.37037`，低于冻结的 `min_retained_fraction=0.5`，首次光流失效原因为 `insufficient_retained_fraction`。因此该帧没有输出低置信度检测；目标选择器在同帧以 `unusable_current_belief` 失效，不能将这次失败单独归因于选择器的 0.7 门槛。

失败记录保留原始参数和独立标签，没有依据结果放宽保留率、重新选框或补种子。完整数值及复现材料见[本次案例目录](../reports/recording-reviews/2026-11-28-dead-forest-ii-flow/)。

这是一项已知片段上的开发实验。成绩应按校准后可见帧、未确定身份的区间和后段定位分别解释；它不替代独立会话验证、全片准确率或跨遮挡身份恢复验收。工程回归见 [test_actor_flow.py](../tests/test_actor_flow.py) 与 [test_recording_flow_case.py](../tests/test_recording_flow_case.py)。
