# 原生自有路线生产者证据合同

本合同为 `OwnedLiveRouteExecution` 增加稳定 attempt 身份和完整封存清单，并由工作台只读登记服务接入 D07/D08。它只描述项目自有窗口／无头测试中从当前合成画面逐步观察、决策、派发和核验的路线，不是国服客户端输入、真实游戏效果或用户验收。

## 稳定身份

路线目录创建后、第一次决策前即生成随机 32 位十六进制 `attempt_id`，写入 `attempt.json`。同一个执行的 `summary.json`、`player-review.json` 和 `evidence-manifest.json` 必须使用相同身份。生产者固定为：

```text
kind               = owned_live_route_execution
scope              = project_owned_live_synthetic_route
surface            = project_owned_window_or_headless_test
real_client_result = false
```

每次新执行贡献一个 attempt 分母；回放、查看、复核和以后登记均只能引用该身份，不能生成新分母。

## 封存边界

执行到 `completed`、`taken_over`、`failed` 或 `stopped` 终态后才写 `evidence-manifest.json`。清单逐文件固定相对路径、SHA-256 和字节数，覆盖：

- 开始时的 attempt、初始状态、运行配置、地图包、职业包、键位及确认收据；
- 每个实际执行前保存的 `frames/NNNNNN.png` 与原始 `trace.jsonl`；
- 最终状态、最终 PNG、原生预览 GIF、执行摘要和不可变 `player-review.json`。

被动复核拒绝缺失、额外、越界、链接、重复、字节变化、身份分歧或清单自校验变化。复核只读已保存字节；封存动作声明 0 次模拟器运行、回放、重推理、模型调用和游戏输入。

交互窗口随后生成的时间轴和抽样回放位于 `derived/`。`derived/player-playback.json` 是不可变执行 review 的展示投影，`derived/route-playback.gif` 或 `derived/route-takeover.gif` 是展示媒体；它们不属于封存执行，不能改写 attempt、结果或分母。旧 schema 2 路线仍可按原位置复核，但没有新生产者合同，不能据此补写稳定身份。

## 被动登记与反馈

工程工作台可明确选择一个已经封存的目录，通过 `POST /api/owned-route-evidence/import` 导入；服务不在导入时执行路线。副本只包含清单中的执行字节及原清单，展示用的 `derived/` 不进入封存副本。登记保存原 attempt 与 manifest 身份，同一身份重复导入保持幂等，不会把导入操作算成新的路线尝试。

目录同时显示离线 Workbench 与 owned-route 两种来源，保留各自范围和截图策略。它只统计当前已知的完成 run 与已进入导入登记的唯一路线；有效封存身份后的登记失败仍计入分母，重试不重复计数。它不推断尚未导入目录中的执行次数。计数与展示条目使用同一个数据库读快照。

查看时不只依赖先前的完整校验：实际读取并解析的 trace、截图及源文档仍须满足登记摘要与字节数。收据比较保持 JSON 类型，返回的 producer、操作计数和其他元数据不与共享预期值或调用方对象共用可写字典。新投影在完整文件与回执准备好后原子发布，创建时同时检查投影数量和整个反馈素材目录的实际容量；超限新增被拒绝，已有投影可继续幂等引用。

反馈界面显示已核验投影的来源、请求区间、实际截图及 `not_saved` 序号；刷新后仍可查阅。空截图分隔项不会被转换成第 0 帧，创建期间不能改变本次请求参数。完整验收仍未开放，这些工程入口当前不要求用户操作。

## 当前限制

- 该生产者仍使用项目自有合成地图、渲染器、视觉策略和输入映射，不是正式客户端证据。
- 深度 `verify_live_route_execution` 会重算合成路线，用于开发回归；后续登记必须调用被动 `verify_owned_live_route_evidence`，不能借登记重放任务。
- D07/D08 登记只复制封存清单声明的原始字节，使用原 attempt 身份且幂等；查看和反馈投影不会增加分母。登记失败保存在独立状态中，不改写路线的 `completed`／`taken_over`／`failed`／`stopped` 终态。
- 登记接受封存合同字节预算内的完整 trace，不把 64 行查看窗口当作运行行数上限。目录把不可变的 `registered` 收据与当前副本的 `available`／`invalid` 可读性分开显示；副本失效不会伪装成可选素材，也不会改写原路线终态。
- owned route 沿用逐次实际保存的截图清单，不套用离线 Workbench 每 8 帧采样规则。请求缺失截图时明确返回 `not_saved`，不替换邻帧。
- 旧路线没有当时环境事实时保持未知；登记时不得拿当前机器信息回填执行上下文。
- `ready_for_user_acceptance=false`；全部真实用户用例保持 `not_run`。
