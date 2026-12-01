# 已保存任务的不可变证据登记

本增量把工作台已经完成并写盘的 structured offline run，以及明确导入的已封存 owned route，接入独立证据链。它解决的是“完成任务之后，D07/D08 如何只读引用原运行”的工程问题，不改变任务结果，也不把合成任务改称国服实机或用户验收。

## 身份与状态

- `run` 作业生成的 UUID 同时是稳定 `attempt_id`。登记绑定 schema 2 `offline-run-bundle` 的原始 `manifest.json` SHA-256、字节数、逐文件 SHA-256 与字节数。
- 登记状态单独保存在 `run_evidence_registrations`。作业先提交 `finished`，随后才尝试登记；登记异常保留为独立 `error`，不会把已经完成的作业改成执行失败。
- 同一 attempt 重试登记是幂等的。已经成功登记后，若原 manifest 或任一文件发生变化，读取和投影会拒绝，而不是重绑到新字节。
- replay、reinfer、failure export 和 bundle verify 只引用原 attempt。它们的 `attempt_denominator_contribution` 为 0；任务分母来自所有实际完成的 `run`，不会因登记失败而减少。
- 新提交会保存提交时可得的本机 OS、架构、Python 和所选职业／地图／模型／任务。历史作业没有该字段时保持 `unknown_not_backfilled`，不拿当前机器倒填。
- owned route 使用其执行前已经写入的 attempt ID 和 `evidence-manifest.json`，被动复制封存清单中的字节后独立登记。导入、查看和投影都不启动新路线。登记失败与原执行的完成、失败、停止、接管状态分开；同一 attempt 的重试不增加次数。
- 目录的分母由已完成的 Workbench run 与已进入导入登记的唯一 owned-route attempt 分项组成；已取得有效封存身份后发生的登记失败仍保留在分母中，重复导入不重复计数。它不代表已经发现磁盘上所有尚未导入的路线。列表有展示上限，总数不受该上限截断；同次响应的计数和条目在同一个数据库读快照中取得。

## 被动读取边界

登记和查看不调用 simulator、模型、回放、重推理或游戏输入。读取器分别验证离线 run 的 schema 2 manifest 和 owned route 的封存合同，逐项核对现存普通文件，拒绝越界路径、错误摘要、空 trace 行、超预算文件和 SHA 不一致。实际投影读取的 trace、截图和源文档仍须符合登记的摘要与字节数，不能用先前的一次校验替代后续实际读取的身份核对。收据比较保留 JSON 类型，`true` 与 `1`、`false` 与 `0` 不可互换。

两种来源在目录、选择界面及投影中保留不同身份：

| 来源 | kind | scope | real_client_result |
|---|---|---|---|
| 离线工作台任务 | `workbench_offline_run` | `project_owned_synthetic_fixture` | `false` |
| 项目自有窗口路线 | `owned_live_route_execution` | `project_owned_live_synthetic_route` | `false` |

原生 `OwnedLiveRouteExecution` 按 [OWNED_ROUTE_EVIDENCE.md](OWNED_ROUTE_EVIDENCE.md) 提供独立 producer identity、稳定 attempt ID 和完整封存文件清单。工程界面的导入入口只接收已经封存的目录；用户当前无需操作这一入口。旧路线缺少新生产者合同的，仍可按旧查看方式使用，不为其补造身份或当时的环境。

## D07 与 D08

D07 的验收记录目录和单条记录会列出当前工作台已完成的离线 attempt，以及已导入的 owned-route attempt 和各自登记状态，不追加“开发通过”，也不填写用户选择。

D08 的“本地反馈”页可从已登记 attempt 创建固定投影：

- 指定非负 trace 起点及 1–64 行；投影保留请求范围、实际返回范围、前后遗漏数、原任务结果、producer scope 和源 manifest。owned route 不套用离线任务最多 2500 步的限制，查看窗口也不缩减原运行行数。
- 可请求最多 16 个截图序号。离线工作台截图间隔固定为 8，owned route 按其实际封存清单取帧；只有恰好保存的 PNG 才进入投影，缺帧显示 `not_saved`，不取邻帧、不截图、不重放补图。
- 投影包含派生的 `projection.json`、有界 `trace.jsonl`，原字节 `summary.json`、`source-manifest.json`，以及所选的实际 PNG。每个文件固定 SHA-256 与字节数，投影 ID 同时绑定 ledger ID/revision、计划、环境绑定、attempt 和登记版本。
- 投影文件自动加入该 ledger 的 D08 素材白名单，之后仍须逐份选择内容、处理隐私、查看实际输出并明确本地导出。投影不自动成为用户结果。
- 同一 ledger 最多保存 128 个不同投影，同时受反馈页的全部素材数量、总字节、单文件及图片限制约束；普通已登记证据与已有投影共同占用这些预算。新增内容在发布前按实际反馈读取器检查，超限会拒绝本次新增，不让已有目录变得不可读；已有 ID 仍可幂等引用。完整文件与回执在扫描目录之外暂存，准备完成后才原子发布，正常并发读取不会看到缺少回执的半成品目录。
- 素材目录保留原 `saved_run_projection_ids`，并提供从已核验回执生成的 `saved_run_projections` 摘要。界面显示来源、请求范围、实际截图与未保存序号，刷新后仍可检查；创建投影期间冻结本次参数输入。

旧 ledger 历史及原证据路径不变。旧 schema 1 投影按原身份读取；新 owned-route schema 2 投影显式绑定 producer。没有任务投影的旧反馈上下文继续使用 `acceptance_record_only`；选择任务投影时使用向后兼容的新上下文 `acceptance_record_and_saved_run_projection`，并固定所有 projection ID。

## 当前限制

- 当前两种生产者都属于项目自有合成环境；不是录像、授权真实客户端或正式服证据。
- 每种来源只提供实际保存的 PNG；未保存序号没有像素证据。
- 隐私过滤仍不声称识别所有秘密；反馈导出前必须查看实际处理后文件。
- G08 的最终普通玩家记录仍需实现“只选结果，现象说明可选”。当前工程表单和任务投影完成的是证据接线，不是最终发布资格。
- `ready_for_user_acceptance=false`，全部真实用户用例继续为 `not_run`。

## HTTP

| 路径 | 行为 |
|---|---|
| `GET /api/saved-run-evidence` | 分项列出已完成离线 run 与已导入 owned route 的分母、登记状态和只读摘要。 |
| `GET /api/saved-run-evidence/{job}` | run 或派生 job 对原 attempt 的登记引用。 |
| `GET /api/saved-run-evidence/{job}/projection` | 返回指定 trace 区间和截图可用性；不执行任务。 |
| `POST /api/jobs/{run}/evidence-registration` | 仅重试已完成 run 的独立登记。 |
| `POST /api/owned-route-evidence/import` | 被动导入一个已封存的项目自有路线目录；不执行路线。 |
| `GET /api/owned-route-evidence/{attempt_id}` | 读取该路线的独立登记状态与不可变收据。 |
| `POST .../feedback/saved-run-projections` | 固定所选 ledger/revision 下的原始 manifest、summary、有界 trace 与精确截图投影，加入 D08 白名单。 |
