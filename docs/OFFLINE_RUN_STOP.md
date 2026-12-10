# 普通离线任务的运行中停止

本增量为工作台的普通 `kind=run` 增加协作停止，补上“排队可取消，运行后只能等待”的工程缺口。它推进第 11、12、14、16、20 章的任务控制、终态证据和界面，以及 D04／D06／D07 的项目离线范围。执行对象仍是项目自有合成环境；项目自有原生窗口练习保留自己的停止合同。本增量没有取得正式客户端输入、真实用户接管或墙钟停止时延的资格。完整 v8 / 22 章不变，实际 UA01–UA15 仍为 `not_run`，`ready_for_user_acceptance=false`。

## 普通操作与状态

选择一个正在运行的离线任务，界面先读取该准确 job 的当前控制能力。只有后端确认它仍由本进程的有效 controller 持有、尚未选定终态且动作入口开放，才允许点击“停止这个离线任务”。排队任务继续使用原“取消排队”；动作回放、重推理、分层包导出与验证继续使用各自原执行合同。

停止请求只针对按钮所属的 job ID。切换任务、离开页面或等待其他请求返回，不会把这个 ID 替换成当前列表中最新的任务。丢失响应后，页面仅自动读取同一 ID 的状态，不自动再次 POST。用户再次明确点击时仍提交同一 job 的停止请求，由后端返回原请求或明确拒绝；不会生成新任务、重新执行开始请求或覆盖已有 partial。

请求被接受后，界面显示正在结束当前操作并保存记录。只有 run 的证据封存、`result.json` 以及 job 终态已经完成，才显示“已停止”。运行结束和后续证据注册是两个事实；停止成功不等于目标完成、独立验证通过或真实用户验收通过。停止发生前物理目标已经满足时，独立 oracle 的结果仍可为 true，不为配合终止原因把它改成 false。

## 控制边界与错误保留

每个活跃 run 有独立 controller。请求处理与 worker 的 policy、dispatch、实际 simulator step 使用同一把控制锁仲裁。停止请求先关闭后续动作入口，再独占写入小尺寸的原始请求；写入、短写、flush 或 fsync 失败也不重新打开入口。失败保留真实已有字节并返回错误／未确认，worker 只能错误结束，不能制造正常 stopped 证据。

API 不并发调用 TaskRuntime。已经发生的 step 继续完成执行 receipt、下一帧观察、当前 trace row 和 belief 更新；下一动作不再发生。随后由 worker 在完整动作边界调用真正的 terminal interruption，取消其调度队列和未执行意图。停止不增加一个 idle 动作，也不改变原配置的步数预算。

自然完成、失败、预算耗尽与停止请求在同一仲裁下选定终态。已选定的自然结果不会被较晚请求改成用户停止。已选择终态但尚在保存文件的阶段也不冒称全部保存完成。模型加载或正在执行的推理可继续返回，不强杀线程；本增量不声明其即时中断或最大墙钟停止时延。

当前 lab 仍在正常结束时统一写出 trace。若下一帧推理、row 构造或保存中途失败，保留真实错误和现有文件，不声称崩溃前已有不存在的完整连续前缀。合法 JSON 文件可能在 fsync 报错前写完，历史读取不能仅凭文件完整就反推当时接受成功。worker 仅从当前 controller 成功接受的内存原件封存命令副本；进程重启不会从遗留请求恢复控制或补造 stopped。

## HTTP 合同

`GET /api/jobs/{job_id}/stop` 为准确 ID 的纯读取。`POST` 同一路径接收空 JSON 对象 `{}`；首次成功保存请求返回 202，同 job 已有可确认原请求返回 200。排队任务、派生操作和已自然终结且没有原请求的 job 返回 409，未知 ID 返回 404。请求保存失败返回 503，并保持动作入口关闭及 partial 原字节。

| 字段 | 含义 |
| --- | --- |
| `schema_version`, `job_id` | 版本 `1` 与本次准确 job ID。 |
| `request_state` | `absent`、`recorded`、`incomplete` 或 `unavailable`；文件存在不自动等于运行已停止。 |
| `request`, `request_sha256` | 可核验时返回严格原请求及其原字节 SHA；否则为未确认状态。 |
| `job` | 该 job 的 ID、kind、state、outcome、error；保留既有 job 状态模型。 |
| `stop_state` | `not_requested`、`requested`、`stopped`、`interrupted`、`error` 或 `unconfirmed`。 |
| `can_request_stop` | 严格 boolean；仅当前真实 controller 仍可接受停止时为 true。历史记录不授予控制权限。 |
| `detail` | 对当前状态的说明；不作为新的执行指令。 |

同一个 job 最多一份固定的 `{job_id}/stop-request.json`，不引入新的数据库表。重复调用返回原时间、原边界及原字节，不能重新序列化覆盖原件。旧 queued cancel 的重复调用仍为 409；旧 TaskStartStore 的三个原文件、拒绝和未知结果均保持不变。

## 回放、注册和数据保留

停止控制使用 `run/stop-request.json` 原字节副本与 `run/stop-control.json` 版本化 sidecar，均纳入现有 bundle schema 2 的 manifest，并与 summary 的 `stop_control` 对应。两份控制文件各至多 4 KiB；普通工作台沿用最多 2,500 步的既有限制。命令 SHA 绑定原始字节；请求副本、控制证据、summary 与明确的停止 terminal cause 成套出现。缺项、未知字段、未列入 manifest 的停止文件以及 schema 1 混入停止材料均拒绝。无停止的旧 run、summary 和注册 receipt 不增加 null 或默认字段。

动作边界 K 必须是严格整数，满足 `0 ≤ K ≤ max_steps`，并与实际 trace 行数、summary.steps、最终 simulator sequence 和时间一致。动作回放从实际执行重算最终状态；完整重推理按已验证控制在 K 精确消费一次停止，继续比较所有 trace、终帧 observation、runtime 状态和语义 summary。不能用 summary.steps 截断、改小 max_steps，或把用户停止伪装成监督器判断或预算耗尽。重推理若在控制边界前自然终结，不能强行替换其结果。

分层包导出／验证使用同一控制合同。保存证据注册仍是被动操作，校验控制材料、完整 schema-2 行结构、内部引用及已知 attempt ID，不运行 simulator、模型或回放。仅剩序号与末态哈希的重新封存行不能作为完整停止证据。结构和字节校验不替代完整重推理对观测、信念与 runtime 的语义复验。停止后的原 run 仍只贡献一个原 attempt，派生操作不新增分母。这些验证证明记录的控制计划与产物一致，不证明真实用户物理点击的身份。

D10 沿用普通文件复制、快照和恢复，保留完整记录、各阶段 partial 和未知原文件，不改变严格数据库 schema。工作区拥有权只在 owned writer 和 worker 排空后释放；重开、历史 GET 和恢复不自动续跑或补发 stop。旧程序若不理解新增停止原因，应明确拒绝对应派生验证并保留原证据。

## 开发验证

必须覆盖零步、预算边界、当前动作及下一帧处理中停止、自然终态竞争、重复请求、保存失败和合法 JSON 后 fsync 失败。篡改边界、时间、最终状态、job ID 或 terminal cause 后即使重算 manifest，也必须由相应语义校验拒绝。浏览器因果验证覆盖响应丢失、迟到 GET／POST、切换任务与页面、新 origin 纯读及明确用户重试。

精确源码的 CI、原件、原始失败和独立复核结果记录在该候选 PR。本文描述合同与应取得的门禁，不代替尚未完成的最终源码资格；429f 的既有安装链保持独立身份。
