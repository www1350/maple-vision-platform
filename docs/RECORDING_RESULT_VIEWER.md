# 在安装版查看已有录像分析结果

工作台的「真实录像复核 → 已有分析结果」可以打开已经生成的 tracking replay 和候选、人物身份或运动评分。用户不需要安装模型、运行推理命令或重新评分。

这是**已存结果的只读查看入口**。它检查原始像素和文件之间的绑定，显示保存的预测、轨迹、人工参考和评分；不启用模型候选，不向客户端发送输入。

## 1. 普通使用流程

1. 安装玩家预览包，双击 `Start-Workbench.cmd`，在浏览器打开控制台显示的本机地址。
2. 进入「真实录像复核」。在「已有分析结果」中查看当前结果目录。
3. 将提供的完整私有结果包解压到该目录。目录下直接包含 `index.json`、源录制目录和分析子目录，不要再嵌套一层 `recording-results`。
4. 点击「重新读取结果」。通过检查后选择录像分析结果，查看叠加画面和保存的评分。
5. 拖动时间轴、填写**原片源帧号**，或选择「参考漏检 / 错人」「未知 / 目标失效」并点击上一个、下一个。画面下同时显示窗口时间和原片时间。

Windows 默认目录为 `%LOCALAPPDATA%\MapleVision\preview\recording-results`。如果启动器已经配置其他工作目录，以页面显示的位置为准。页面不接受用户提供的文件路径；重新读取始终只访问当前工作目录下的固定清单。

「保存的轨迹」显示原报告里的选定目标、当前轨迹、不确定身份和保留假设。可以切换到保存的检测框或原始画面，并单独开关人工参考框。放大后在画面内部滚动；390px 宽屏幕使用同一组控件。

保存的 GIF 是抽样预览，可能跳帧。上方逐帧时间轴使用完整 `tracks.jsonl` 和对应源像素，不能用 GIF 的采样帧数替代整段帧数。

v0.12.0 查看器同时支持原 schema 1 选人与显式 schema 2 [新观察段](FRESH_ACTOR_ANCHOR.md)。后者显示「从本帧开始新观察段；不承接此前人物轨迹」，并检查一次初始化事件、前后 epoch、完整当前观测、选择身份和报告事件摘要。它仍只核对保存证据，不重跑状态或模型；历史 0.11 安装包不能据此宣称支持新格式。

## 2. 明确的目录清单

清单格式如下，所有路径相对 `recording-results`。可直接复制 [示例 JSON](examples/recording-results-index.json) 为结果包的 `index.json`，再按实际归档调整条目。该示例只登记目录，不包含录像或模型。不读取其他目录，也不自动搜索电脑上的录像或模型。

```json
{
  "schema_version": 1,
  "kind": "recording_result_catalog",
  "entries": [
    {
      "title": "Ⅰ 训练参考 · 30帧",
      "recording": "source-i",
      "replay": "evaluation/train-tracking",
      "benchmarks": [
        {
          "report": "evaluation/train-benchmark.json",
          "labels": "train-projection/projected-annotations.json",
          "collection": "collection",
          "projection": "train-projection"
        }
      ]
    },
    {
      "title": "Ⅱ 开发验证 · 回放211帧 / 评分6帧",
      "recording": "source-ii-training",
      "replay": "evaluation/val-tracking",
      "benchmarks": [
        {
          "report": "evaluation/val-benchmark.json",
          "labels": "val-projection/projected-annotations.json",
          "collection": "collection",
          "projection": "val-projection"
        }
      ]
    },
    {
      "title": "Ⅱ 已有开发对照 · 85帧",
      "recording": "source-ii-evaluation",
      "replay": "evaluation/legacy-tracking",
      "benchmarks": [
        {
          "report": "evaluation/legacy-candidates.json",
          "labels": "candidate-labels.json"
        },
        {
          "report": "evaluation/legacy-actor.json",
          "labels": "legacy-actor-labels.json"
        }
      ]
    }
  ]
}
```

`recording` 必须是已有导入录制目录，含完整 `manifest.json` 和全部帧 PNG。`replay` 必须恰好包含现有跟踪格式的 `report.json`、`tracks.jsonl`、`preview.gif`。`benchmarks` 可以为空，最多包含四份不同类型的报告；没有标签和评分时只显示轨迹，不计算准确率。

上述示例按冻结实验的实际用途登记：Ⅰ 的 30 帧对应 train，Ⅱ 的 211 帧对应 val 回放，其中只有 6 帧进入本轮评分；Ⅱ 的旧 85 帧保留为已有开发对照。目录名里的 `training` 是历史名称，不能用它推断本轮 split。页面分别显示复核帧数和回放帧数，精确率无分母时显示「无可评分分母」，召回 0 则保留为 `0.00%`。

旧 85 帧 actor 报告的完整窗口口径是 0/60 个可见目标帧正确，另有 25 帧参考不确定。冻结实验汇报另按锚点源帧 2231 之后的范围统计，为 0/48 个可见目标帧，另有 25 帧参考不确定；2220–2231 这 12 帧不进入该锚点后分母。查看器保留原报告的完整窗口 0/60，不改写文件或重新计算实验汇报口径。

检测候选、轨迹和独立评分也分别展示。例如训练窗口保存了两类各 60 个候选，但没有形成轨迹或选定主角；这与完整复核类的候选评分是不同结论。原报告中的模型身份只用于来源核对，打开这些结果不会初始化或启用该模型。

支持的保存报告类型：

| `kind` | 所需标签 | 显示范围 |
|---|---|---|
| `recording_candidate_benchmark` | 源录制绑定的 candidate annotations | 完整复核类 TP/FP/FN、已提供参考命中数、空间配对、逐帧参考对照 |
| `recording_assigned_candidate_benchmark` | 对应投影的 `projected-annotations.json` | 同上，并保留冻结分配与历史用途的投影收据 |
| `recording_actor_benchmark` | 独立 actor labels | 目标召回、选择覆盖、错人/歧义、未审与不确定参考 |
| `recording_movement_benchmark` | 独立 movement labels | 保存的运动候选评分、未知状态和逐帧对照 |

`collection` 与 `projection` 是 **assigned candidate** 报告专用的可选字段，必须成对提供。提供完整集合后，查看器调用现有 `validate_recording_reference_projection`，重新核对集合文件、冻结 assignment、原始参考和完整分配投影，并要求结果与保存报告里的收据完全一致。可以让 train 和 val 两个条目引用同一份完整 `collection`。

不提供这两个字段时，仍核对源录制、投影标签、轨迹和报告内收据的绑定，但明确返回 `projection_assignment_revalidated: false`，页面显示「本次未重验完整分配与投影」。不能把这种模式写成检查过完整集合。

## 3. 当前检查与保存报告的边界

每次启动或显式重新读取时，查看器：

- 校验所有源帧 PNG/RGB、manifest 和绝对源帧号、原片时间、窗口时间。
- 校验跟踪窗口身份、状态配置、保存的检测器元数据、选人/运动配置、整段轨迹行与报告内计数。
- 校验 trace/GIF 哈希、每个 GIF 解码采样画面的 RGB 哈希、帧映射与时长。
- 校验评分标签的源绑定、轨迹绑定和保存报告的配置收据；人物/运动评分还核对原跟踪报告、预览和 manifest 的文件哈希。
- 在请求原始图像或 GIF 时重新检查相关源文件；替换源像素后拒绝继续显示该文件。

报告与诊断在载入后作为只读快照显示。改变磁盘上的报告或标签需要显式重新读取；清单或任一条目无效时清空结果列表并显示错误，合成练习和其他工作台页面仍可使用。快速换帧、换结果或重新读取会撤销旧画面的显示资格，迟到的图像和请求不会恢复旧帧。

当前检查返回 `source_pixels_checked: true`、`artifact_bindings_checked: true`，同时明确 `inference_performed: false`、`metrics_recomputed: false`、`saved_verification_is_current_verification: false`。**原评分报告中的 `verification` 是原报告生成时的重推理记录；这次打开结果不会再次执行模型、重算轨迹或重算整份评分。** 文件哈希证明内部一致性，不证明来源真实性、审核正确性或模型准确率。

候选逐帧页面为了定位已提供参考的漏检，会复用原报告的置信度和 IoU 阈值，将**已保存检测框**与独立参考作一对一显示匹配，返回 `display_matching_of_provided_references_only`。它不运行模型，不覆盖保存的汇总指标，也不把未标注人物当阴性。未审核、不可判定和没有分母的指标保留原状态；没有问题标记不等于人工确认正确。

目标框、独立身份参考和空间配对仍是不同证据。界面显示「保存的选定目标」不等于认证角色归属、自动识别用户、动作成功或获得输入授权。开发训练/验证窗口不构成新的独立会话评估。

## 4. 固定 API 与限制

| 接口 | 作用 |
|---|---|
| `GET /api/recording-results` | 固定目录、载入状态和结果列表 |
| `POST /api/recording-results/reload`，请求体 `{}` | 重新检查同一固定目录；拒绝路径及其他字段 |
| `GET /api/recording-results/{id}` | 源信息、逐帧问题索引、保存评分摘要和当前显示检查 |
| `GET /api/recording-results/{id}/frames/{sequence}` | 窗口序号对应的保存轨迹、独立参考和诊断 |
| `GET /api/recording-results/{id}/frames/{sequence}/image` | 经源绑定检查的实际 PNG |
| `GET /api/recording-results/{id}/preview` | 经哈希检查的保存 GIF |

`id` 由清单条目、跟踪报告文件哈希和各评分报告文件哈希确定。客户端只能选择这些已注册 ID 与有界帧序号。原始路径不出现在 URL 参数中。

从 v0.10.1 起，清单不超过 64 KiB、32 个条目，每个录制至多 5000 帧。沿用现有报告、JSONL、PNG/GIF、标签和集合限制，并额外限制总显示数据预算为 256 MiB；条目数量增加不放宽这些预算。拒绝绝对路径、`..`、非规范分隔、驱动器语法、软链接、Windows junction 和越界文件。读取不会改写原录像、轨迹、标签、评分或 assignment。

## 5. 工程验证

`tests/test_recording_result_viewer.py` 的独立手工归档含两个人物、非零源偏移、保存的目标失效/未知/漏检和单独 actor 参考。它不调用模型、跟踪或评分函数，检查正常工作目录入口、严格 API、只读性、绑定拒绝与缺失清单的兼容性。

`tests/test_recording_result_candidates.py` 单独验证旧候选评分、新 assigned wrapper、完整集合引用的可选边界、同一集合不同来源的投影拒绝，以及 candidate 与 actor 同时挂载。`tests/test_recording_result_movement.py` 验证旧运动报告中的 `fn`、`fp`、`abstained_positive` 和未知状态保留为问题索引。这些参考、预测和报告均为独立手工工程数据，不是模型准确率结果。

`tests/test_recording_result_fresh_anchor.py` 独立手写新观察段归档，在禁止推理、状态更新和跟踪复验的条件下检查只读展示与 HTTP 入口，并挑战重算外层哈希后的旧轨迹、旧速度、重复/缺失事件、错误 epoch、当前观测和模式版本。它不调用生产状态生成器来构造预期轨迹，也不提供真实录像成绩。

`scripts/verify_workbench_browser.py` 在真实 Chromium 中操作已有结果的原图/叠加切换、源帧定位、漏检跳转、播放、采样 GIF、390px 布局、放大和迟到图像。它使用明确标注的手工归档，只验证界面合同；是否实际通过由对应提交的浏览器运行报告决定。合成工程测试不替代私有真实录像候选的模型质量结果。
