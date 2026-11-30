# 原生自有路线生产者证据合同

本合同为 `OwnedLiveRouteExecution` 增加稳定 attempt 身份和完整封存清单，供后续只读登记服务接入。它只描述项目自有窗口／无头测试中从当前合成画面逐步观察、决策、派发和核验的路线，不是国服客户端输入、真实游戏效果或用户验收。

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

## 当前限制

- 该生产者仍使用项目自有合成地图、渲染器、视觉策略和输入映射，不是正式客户端证据。
- 深度 `verify_live_route_execution` 会重算合成路线，用于开发回归；后续登记必须调用被动 `verify_owned_live_route_evidence`，不能借登记重放任务。
- 本增量只补齐生产者身份和封存合同，尚未把原生路线接入 D07/D08 的统一登记、投影和反馈选择。
- `ready_for_user_acceptance=false`；全部真实用户用例保持 `not_run`。
