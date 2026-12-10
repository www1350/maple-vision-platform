# 已保存离线运行的事件查看

本增量推进 D06／UA11 的普通离线运行入口：从原 trace 选择一次动作或终态，直接查看当时观察、决策原因、实际模拟动作、随后观察及保存画面。当前只接受已完成并成功登记的普通 `kind=run`；不将派生作业、自有窗口路线或录像混入这个生产者合同。它不启动 simulator、模型、回放、重推理或输入，不写运行记录、验收记录或执行分母。

## 来源与时间

每个响应固定原 attempt、登记摘要、源 manifest、trace 和 summary 摘要。URL 所请求任务必须同时符合登记外层及内层 receipt 的 `attempt_id`／`source_job_id`；缺失或错绑 receipt 返回冲突，不因它内部摘要自洽就接受另一个任务的身份。每次读取先复核不可变登记，再核对实际读取的原字节。动作事件 ID 为 `action-000000` 等，数字是原 trace 行位置；原行的动作边界序号必须与位置一致。唯一的 `terminal` 事件读取原 summary，不增加一个动作。

原截图按模拟动作边界每 8 步保存；只读恰好对应的 PNG，缺帧显示 `not_saved`。最后一条动作的后帧可使用原 `final.png`，明确标为该运行的终帧，不取相邻画面代替。原观察的 `sequence` 和 `timestamp_ms` 单独呈现，不能把动作边界序号当成观察序号：故障资料可能保存重复或旧观察。可用的 trace 对应 PNG 同时核对原编码摘要和解码 RGB 对应的 `frame_sha256`；终帧只有原 manifest 的像素来源绑定，不宣称存在没有保存的终帧 RGB 断言。

动作后的观察来自紧接的下一原行；最后一个动作读取原 summary 的 terminal observation。历史原件没有相应观察时保留缺失，不运行模型补齐。模拟器接受、输入映射收据和视觉效果分栏展示；`unknown` 不提升成命中、到达或按键成功。事件分类只按已有动作名归组：攻击／技能、移动／换层、其他动作及终态，不自动判定地图到达或真实技能效果。`attack` 类包含 `attack`、`jump_attack`、`cast`；cast 可能是伤害、治疗或增益，分类不宣称造成伤害。`navigation` 类包含 `move`、`jump`、`climb`、`portal`，其余动作归入 `other`，未知名称保留原文。

停止是原终态事件的一种。它展示已保存的停止请求、控制边界和原运行时 interruption，终态本身没有额外派发动作。停止请求瞬间没有另行截图，不把此前最后一个动作的画面冒充那个时刻；可以明确打开此前最后一个动作。`simulated_time_ms` 仍是模拟时间，不是墙钟停止延迟。

## HTTP 合同

三个入口均为 GET，使用固定普通运行 attempt ID，不接受本地路径：

| 路径 | 行为 |
| --- | --- |
| `/api/saved-run-evidence/{attempt}/events?offset=0&limit=16&category=all` | 返回有界事件目录，limit 为 1–32；category 为 all、attack、navigation、other、terminal。总 trace 行数、全部事件数和过滤后数量分别保留。 |
| `/api/saved-run-evidence/{attempt}/events/{event}?registration_sha256={sha}` | 返回与所选登记摘要相符的事件详情。摘要错误拒绝，不跟随新登记。 |
| `/api/saved-run-evidence/{attempt}/events/{event}/frames/{side}?registration_sha256={sha}` | 仅返回该事件已绑定的 before 或 after 原 PNG；缺帧返回 404，不临时生产画面。 |

目录和详情共同包含 `schema_version:1`、`read_only:true`、`scope:"read_only_saved_bytes_no_replay_or_reinference"`，以及 `attempt_id`、`registration_sha256`、`producer`、`source_manifest`、`trace_sha256`、`summary_sha256`。

目录 `kind` 为 `saved_offline_run_event_catalog`，`trace_rows` 和 `event_count` 是原完整分母。`page` 包含 `offset`、`limit`、`category`、`matching_events`、`returned`、`has_previous`、`has_next`；`events` 是条目数组。每个条目包含 `event_id`、`event_type`（action／terminal）、`sequence`（动作边界）、`category`、`action_kind`、`reason`、`visual_effect`、`execution_accepted`、`observation_sequence`、`observation_timestamp_ms`。`action_kind` 和分类来自原 `decision.action.kind`，表示决策意图；实际模拟动作是详情中的原 `execution.applied_action`，两者可能不同，界面分别标注。未知项是 null，不推断成功。

分页限制响应条目数量，不代表只读取该页原件。每次 GET 都复核完整登记并解析原 trace；沿用原运行包 512 MiB、trace 64 MiB 的输入界限，单行显示上限为 1 MiB。浏览器不定时轮询已完成事件；同一固定来源的重复 inspect 不重复请求目录。当前资格不包含最大输入体积的性能结论。

详情 `kind` 为 `saved_offline_run_event_detail`，`event` 为同一个条目，另有：

- `before`／`after`：各含 `boundary_sequence`、`observation`（原对象或 null）、`observation_source`、`frame`。frame 始终有 `available` 和 `reason`；available 时还有 `path`、`bytes`、`sha256`、`rgb_sha256`、`trace_pixels_matched`（终帧为 null）。停止／其他终态的 before 不提供请求瞬间截图。
- `decision`、`guard`、`execution`、`runtime`：对应原行对象；终态没有额外 execution。`terminal` 保存原终态说明，动作事件为 null。
- `stop_evidence`：仅原 operator stop 有原 request、control 及二者 SHA-256，其余为 null。
- `previous_action_event_id`：终态有实际前一动作才提供；`raw_trace_row` 保存动作原对象，终态为 null。

浏览器按完整 attempt、登记摘要、事件 ID 和当前选择代次核对响应。取 PNG 后重新核对编码字节数和 SHA-256，再在当前选择内显示。快速换事件、换任务、换页或离开视图后，旧响应和旧图片不能盖过新选择；失败不保留另一事件的画面。只打开事件不发 POST，也不填写“用户已看”或“验收通过”。

## 验证和范围

开发验证使用原离线生产者输出，以及明确署名的负例；分别覆盖停止 K=0／非零、正常终态、缺帧、重复观察序号、未知视觉效果、原件改变、身份冲突及迟到响应。测试期间所有读取输入和原账本分母保持不变。实际浏览器、安装 wheel 和 Windows 门禁须绑定最终候选来源。

此能力仍是项目自有合成证据的查看。完整 v8／22 章范围、原 A ZIP、原四份计划和所有关闭实验保持。UA01–UA15 的实际用户状态仍为 `not_run`，`ready_for_user_acceptance=false`；D07 的 UA11 case association 是后续独立工作，不因界面读取而补写。
