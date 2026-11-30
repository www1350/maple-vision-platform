# 已保存任务的不可变证据登记

本增量把工作台已经完成并写盘的 structured offline run 接入独立证据链。它解决的是“完成任务之后，D07/D08 如何只读引用原运行”的工程问题，不改变任务结果，也不把合成任务改称国服实机或用户验收。

## 身份与状态

- `run` 作业生成的 UUID 同时是稳定 `attempt_id`。登记绑定 schema 2 `offline-run-bundle` 的原始 `manifest.json` SHA-256、字节数、逐文件 SHA-256 与字节数。
- 登记状态单独保存在 `run_evidence_registrations`。作业先提交 `finished`，随后才尝试登记；登记异常保留为独立 `error`，不会把已经完成的作业改成执行失败。
- 同一 attempt 重试登记是幂等的。已经成功登记后，若原 manifest 或任一文件发生变化，读取和投影会拒绝，而不是重绑到新字节。
- replay、reinfer、failure export 和 bundle verify 只引用原 attempt。它们的 `attempt_denominator_contribution` 为 0；任务分母来自所有实际完成的 `run`，不会因登记失败而减少。
- 新提交会保存提交时可得的本机 OS、架构、Python 和所选职业／地图／模型／任务。历史作业没有该字段时保持 `unknown_not_backfilled`，不拿当前机器倒填。

## 被动读取边界

登记和查看不调用 simulator、模型、回放、重推理或游戏输入。读取器只接受有界的 schema 2 manifest，逐项核对现存普通文件，拒绝链接、越界路径、错误摘要、空 trace 行、超预算文件和 SHA 不一致。

当前生产者身份固定为：

```text
kind  = workbench_offline_run
scope = project_owned_synthetic_fixture
real_client_result = false
```

原生 `OwnedLiveRouteExecution` 已按 [OWNED_ROUTE_EVIDENCE.md](OWNED_ROUTE_EVIDENCE.md) 补齐独立 producer identity、稳定 attempt ID 和完整封存文件清单。该合同仍明确为项目自有合成路线；本登记表当前只接 structured offline Workbench run，下一增量才能把原生路线作为第二种生产者复用到只读服务，不能提前称为已接入。

## D07 与 D08

D07 的验收记录目录和单条记录会自动列出当前工作台已完成 attempt 及登记状态，不追加“开发通过”，也不填写用户选择。

D08 的“本地反馈”页可从已登记 attempt 创建固定投影：

- 指定 0–2500 的 trace 起点及 1–64 行；投影保留请求范围、实际返回范围、前后遗漏数、原任务结果、producer scope 和源 manifest。
- 可请求最多 16 个截图序号。工作台截图间隔固定为 8；只有恰好保存的 PNG 才进入投影，缺帧显示 `not_saved`，不取邻帧、不截图、不重放补图。
- 投影包含派生的 `projection.json`、有界 `trace.jsonl`，原字节 `summary.json`、`source-manifest.json`，以及所选的实际 PNG。每个文件固定 SHA-256 与字节数，投影 ID 同时绑定 ledger ID/revision、计划、环境绑定、attempt 和登记版本。
- 投影文件自动加入该 ledger 的 D08 素材白名单，之后仍须逐份选择内容、处理隐私、查看实际输出并明确本地导出。投影不自动成为用户结果。

旧 ledger 历史及原证据路径不变。没有任务投影的旧反馈上下文继续使用 `acceptance_record_only`；选择任务投影时使用向后兼容的新上下文 `acceptance_record_and_saved_run_projection`，并固定所有 projection ID。

## 当前限制

- 仅接 structured offline Workbench run；不是录像、授权真实窗口或正式服证据。
- 保存的 PNG 本来就按 8 帧间隔采样，未保存序号没有像素证据。
- 隐私过滤仍不声称识别所有秘密；反馈导出前必须查看实际处理后文件。
- G08 的最终普通玩家记录仍需实现“只选结果，现象说明可选”。当前工程表单和任务投影完成的是证据接线，不是最终发布资格。
- `ready_for_user_acceptance=false`，全部真实用户用例继续为 `not_run`。

## HTTP

| 路径 | 行为 |
|---|---|
| `GET /api/saved-run-evidence` | 列出实际完成的 run 分母、登记状态和只读摘要。 |
| `GET /api/saved-run-evidence/{job}` | run 或派生 job 对原 attempt 的登记引用。 |
| `GET /api/saved-run-evidence/{job}/projection` | 返回指定 trace 区间和截图可用性；不执行任务。 |
| `POST /api/jobs/{run}/evidence-registration` | 仅重试已完成 run 的独立登记。 |
| `POST .../feedback/saved-run-projections` | 固定所选 ledger/revision 下的原始 manifest、summary、有界 trace 与精确截图投影，加入 D08 白名单。 |
