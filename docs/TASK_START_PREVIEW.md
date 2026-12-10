# 离线任务预览与开始记录

## 范围与当前缺口

本增量推进完整计划中 D04／D07 和 UA06 的任务理解、明确开始与前置拒绝记录。执行范围为现有项目自有合成环境的 `kind=run`。原回放、重推理、导出与包验证入口保持原合同；项目自有原生窗口练习继续使用自己的开始／停止和证据来源。

当前普通表单直接调用 `/api/jobs`。选择、地图、键位和任务校验失败时没有 job；队列满时虽已生成 UUID，但没有插入 jobs 行；executor 调度异常则可能发生在 jobs 行提交之后。这些情形需要独立的“开始请求”记录，不能把它们都描述为未创建任务。

本轮交付后，普通离线任务先显示实际配置的预览，再由用户明确开始。预览不运行模拟步骤、模型、窗口采集或物理输入。开始请求先保存，再检查当前配置与容量；业务拒绝和结果不确定都保留。历史读取没有开始操作。

原正式 UA06 仍包含真实死亡之林路线、本人／窗口／当前资源／输入范围等门禁。本增量不建立这些资格，全部实际用户用例保持 `not_run`，`ready_for_user_acceptance=false`。

## 页面交互

原 `kind=run` 主按钮显示“预览任务”。页面在同一位置展示以下内容，然后提供独立的“确认以上内容并开始离线任务”按钮：

- 所选职业包、地图包和版本、实际任务入口地图。
- 服务端从实际 mission 配置投影的阶段、导航目标和条件分支。条件分支按条件显示，不串成必经全部地图。
- 本次登记的感知方式、随机种子、模拟步数预算和故障样例。
- 明确选择的角色、已确认绑定与确认摘要。未选角色保持可选语义；填写角色却缺少有效确认是可读的阻断原因。历史草稿不会自动替代当前确认。
- 任务达到目标、步数预算耗尽、监督器终止或执行异常等现有结束条件；排队时可取消。后继[运行中停止](OFFLINE_RUN_STOP.md)仅在真实 controller 可用时显示明确操作，并把请求接受和完成停止分开；不把模拟步数换算成墙钟时长。

初始位置和资源只展示实际静态样例配置能给出的值，明确标为样例设定。未取得的值保持未知，当前游戏资源显示未读取。内置职业的简略 catalog 没有完整技能数组时，不能据此写成无技能；投影应来自实际职业定义。

任一表单字段或所用浏览器键位确认变化都使当前预览失效。离页、重开和历史查看不恢复开始按钮的确认状态。开始响应未到时冻结这一命令；网络结果未知时只读取该请求 ID，不重发开始、不猜最近 job、不自动再派发。

同页增加“开始记录”，分别显示时间、任务、前置结果、实际 job 或无 job，以及该 job 当前可读取的状态。开始请求计数与原运行记录、已完成执行来源分开。

## 稳定预览

`POST /api/task-preview` 接受 `{config, role_label}`。`config` 包含原 RunInput 的 `kind="run"` 和实际选择；`role_label` 是可选字符串。返回服务端派生的固定任务语义和 `preview_sha256`。这是显式预览读取，不创建 job 或开始记录，也不分配执行 UUID。

预览响应固定包含 `schema_version=1`、`scope="project_owned_synthetic_task_preview"`、`ready`、`preview`、`preview_sha256`、`problems` 和 `read_only=true`。业务条件无效时 `ready=false`、`preview=null`、`preview_sha256=null`，`problems` 是有界的 `{code, detail}` 列表。该预览尚未提交开始请求。

预览使用与真正提交相同的纯 `prepare_run(config)` 归一化过程，并返回独立的 `PreparedRun`。它包含服务端选定的实际地图快照、mission 内容、完整职业定义、规范键位确认、任务参数和真实结束条件。客户端不能注入 `_map_pack`、`mission_program` 或内部 provenance。读取 PreparedRun 的嵌套内容须得到独立副本，调用方不能改写随后真正提交的配置。

语义摘要不含每次读取时间、磁盘剩余量或每次新生成的标识；未变化的同一任务得到相同摘要。登记模型名称与实际模型文件资格分开说明，预览不加载模型或把未核验内容升为支持结论。

预览返回时间如有需要单独存放在摘要外。开始时重新从服务端当前选择构建同一语义，核对预期摘要；内容变化返回明确的 stale preview 拒绝，不悄悄换用新的任务。

## 明确开始与持久关系

`POST /api/task-starts` 的有界命令固定为 `{request_id, expected_preview_sha256, config, role_label, confirmed}`：稳定 32 位十六进制 `request_id`、64 位摘要、原 run 配置对象、可选角色标签以及 `confirmed=true`。只有合法的外层命令才进入开始记录；无效 JSON、超限或未明确确认没有执行权限。外层 `config` 必须保留为有界原始对象，先保存，再做 RunInput 和业务验证，防止 FastAPI 提前拒绝后丢失开始记录。

收到合法命令后，先保存不可变命令 envelope，再执行业务前检。envelope 同时包含服务端预定的 job ID、创建时间、原命令和摘要，确保在 job 行提交后中断仍有精确查找关系。这里保留的是解析后命令的 canonical 编码，不声称保留了原 HTTP 排版。拒绝结果仍有该 request ID、原因码和 `job_id=null`。配置校验、角色确认、内容变化和队列容量拒绝都属于需保留的业务结果；存储无法保存请求时不得创建 job。

开始请求与执行 job 使用可验证的一对一持久绑定。新的内部 `submit_prepared_run(prepared, *, identity, intent_binding)` 入口接收预先固定的 job 身份，在已有 `jobs.config` 的私有字段中保存 `{schema_version, request_id, command_sha256, preview_sha256}`，与 jobs 行一次 INSERT/commit。原 `/api/jobs` 及其旧配置、派生操作语义继续可用，不能通过旧接口注入内部绑定。创建时间、`_submission_context`、容量检查和 INSERT 留在提交阶段。

这个关系必须跨越 `INSERT / db.commit / executor.submit / result publication` 的中断点：

| 已有事实 | 允许的后续行为 |
|---|---|
| 原命令和完整结果均保存 | 同 ID、同完整命令返回原结果；异命令冲突。 |
| 原命令已保存、结果不完整、没有可核验 job | 保留不确定，不再次提交，不因重开补一次执行。 |
| 原命令已保存、结果不完整、有精确 intent 绑定的 job | 被动显示原 job 及当前状态；不恢复调度，不把未保存的调度结果补写成成功。 |
| jobs 行已提交后 executor 报错 | 保留调度不确定与实际 job 关系；不能写成从未建任务，也不能无证据声称从未执行。 |
| 同一 job ID 已属于无关任务 | 拒绝，不接管该 job，不覆盖或重新派发。 |

相同 ID 的重试检查必须先于当前配置预检和容量检查。所有已存在但不完整的请求都禁止重放。只有新明确命令可以形成新的开始请求；历史读取与查询不制造后继。

## 存储、关闭与历史读取

使用独立有界文件库，沿用工作区 owner lease、目录身份保持、不可覆盖发布和完成标记。不得为本功能偷偷升级旧 SQLite schema 或扩大 D10 数据库白名单。失败残留、未知条目和未完成保存计入预算，不自动删除。

`GET /api/task-starts`、`GET /api/task-starts/{id}` 只读取原命令、原结果和精确绑定的既有 job。当前 job 状态与不可变的历史前检结果分字段显示。GET 不重新构建预览、不运行前检、不调度、不协调写入、不自动登记执行证据。

单条响应拆开 `record_state=complete/incomplete`、不可变 `result` 和动态 `projection`。`result` 包含 `precheck=accepted/rejected/unknown`、`dispatch=accepted/not_attempted/unknown`、原因码、实际匹配的 `job_id` 与固定预检资料；`projection` 包含 `job_binding=matched/absent/mismatch/unavailable` 和可读取的 `job={id,state,outcome,error}|null`。结果缺失时保持 null，精确 job 已存在也只在 projection 中展示，不补写结果。合法新请求保存出完整记录时返回 201，已存在的同命令返回 200；业务拒绝在记录内展示，不能仅返回没有记录身份的错误。

列表响应包含 `schema_version=1`、`scope="project_owned_synthetic_start_history"`、完整库存计数、原记录摘要和只读标记。接口的确切字段由后端与前端在实现前共同固定，不能将预定 job ID 显示成已创建的 job。

关闭先阻止新的开始写入，并等待已经接收的同步保存／提交返回；工作区 owner lease 在此之前不能释放。正常关闭后 D10 复制、快照和恢复保留这些普通文件，重新打开不重放开始操作。

固定上限为 128 个开始请求、单个命令 256 KiB、单个预览 512 KiB、单个结果 768 KiB、元数据文件 16 KiB、库内 1024 个路径、总共 128 MiB。失败和未知条目占用相同预算。列表完整计数与可见页使用同一库存，不把未完成请求从分母隐藏。

## 与旧执行证据的关系

新“开始请求总数”是独立统计。旧 `saved_run_catalog` 分母仍为已完成的 `kind=run` 加已经登记的 owned-route 来源；其中登记失败或未登记的已完成 run 继续计入。回放、重推理、导出、包验证和新的前置拒绝对该旧分母贡献仍为零。

新启动请求接受仅表示其调度结果，不表示任务成功、动作生效或用户验收通过。任务最终结果继续来自已有真实 job 与原始执行证据。历史任务不补造新的 intent，不反推过去的角色、资源或预览记录。

## 需要的因果验证

- 预览两次得到稳定语义摘要；不创建 job、执行 UUID、模拟步骤、模型或物理输入。
- 默认阶段、schema 2 导航与 schema 3 条件分支来自真实配置，unknown 不补正常值。
- 前检拒绝发生前已有完整原命令；拒绝无新 job，旧执行分母不变。
- 内容或角色确认变动使旧预览不能开始；前端晚响应不能恢复已失效的确认。
- 同请求重复和并发只对应一个原 job；异命令冲突；未知结果不重放。
- 实际子进程分别在原命令保存、job 提交和结果发布边界中断；重开只读旧事实，无隐式执行。
- executor 在持久 job 之后报错时保持不确定，不吞掉已发生的关系。
- GET、离页／重开、D10 复制恢复不改变历史、不启动任务；保留原任务成功与失败判定及分母规则。
- 实际 Chromium 走过预览、修改失效、明确开始、拒绝记录和历史重开；隔离 installed wheel 走真实 HTTP 保存／重开。各自以最终冻结源码资格为准。

本文是本增量的实现合同。最终候选的实际浏览器、安装包和 Windows 资格原件记录在接续 PR；原完整计划、旧 A 包及关闭研究保持不变。

## 当前实现与工程验证边界

任务表单已按“预览 → 明确开始 → 原请求记录”接入。原回放、重推理、导出和包验证仍使用原入口；原浏览器驱动继续验证这些操作，只为普通 run 增加一次预览和明确开始。新增浏览器驱动另外保存真实 HTTP 原请求和响应，覆盖服务端任务内容变化后的拒绝、服务端已接收而浏览器丢失响应、固定请求 ID 查询及跨端口重开。该驱动是否通过，以冻结版本的真实 CI 原件为准。

本地后端与存储相关的 13 个测试文件合并运行 315 项通过，无失败或跳过；其中包含 27 项新开始记录检查和 5 项独立关闭／D10 检查。这些数目与局部运行重叠，不能累计。新的页面因果检查执行完整交付 JavaScript，29 组通过；原五组页面检查也保留并通过。Node 使用人工 DOM／HTTP 场景，不等同实际 Chromium。

前端检查曾实际复现三个问题：错误类型的 ready 值被当成可开始；完整目录摘要缺失命令身份字段仍被采用；完整历史详情没有原 config 仍可展示接受状态。现已分别严格核验布尔值、完整元数据和完整记录中的原命令，同时保留合法的不完整记录和业务拒绝。首次失败和修复后报告分别保存，不覆盖原件。

首轮真实 Chromium 在旧完整工作台驱动的 390px 页面宽度检查失败，原件只有该检查的 `overflow=true`、无页面错误及更早页面截图，缺少失败时的布局和截图。开始记录表末列已改为可见的“记录”表头，移除宽表末列相对于页面绝对定位的隐藏文字。新的真实浏览器验证先保存原页面几何与 PNG，再执行原严格宽度检查；额外只恢复旧表头作明确标注的 DOM 反例，随后恢复原页面并实际滚动到记录按钮读取详情。旧 guard 与全部原业务检查保持不变；是否修复、是否复现该机制，以新冻结候选的原 CI 为准。新任务浏览器驱动也先保存截图和布局再检查宽度，失败取证不再被相同的宽度断言阻止。

随后真实浏览器已经复现同页只替换旧表头时页面从 390px 扩至 600px，恢复后回到 390px，并完成实际右滚读取。逐图审查又发现：已查回明确结果后，预览顶部仍残留“开始结果不确定”；这段旧提示也已由完整交付 JS 的 Node 反例复现。查询现在只在原编辑上下文仍适用、期间未更改且没有更新预览时，显示原请求 ID 和实际保存状态；完整拒绝与不完整／不确定结果仍保留自身含义，不恢复开始权限或再发 POST。旧浏览器详情取证也增加等待本次 GET 返回的实际任务状态，防止相同请求 ID 的旧详情提前满足截图条件。原失败原图和修复候选的证据分别保存，不能把先前图中的旧状态改称新投影已显示。

后续逐图审查又保留了单条详情已完成、同一请求的开始历史行仍显示运行中的原件。单条读取通过身份校验、且仍对应当前选择代次时，现在把这一份 projection 同步到该完整 request ID 的可见历史行；同时核对原命令摘要、预览摘要、创建时间、角色及已知 job 绑定。ID 与摘要只接受原始字符串，目录中的重复 request ID 拒绝整次读取，不能靠显示用的前八位识别同一行。原列表计数、前置结果和不完整／拒绝含义不因该局部投影更新而改写，也不创建新的 GET、POST 或开始权限。

每个请求分别记录已观察投影的代次。列表请求发出后收到的新单条投影，不会被该晚到列表覆盖；两个请求的观察彼此独立。原命令或已知 job 绑定冲突会保留读取错误，不静默拼成成功。若原结果从未完整保存变为完整，详情可以展示新结果，目录原结果栏及计数留待下一次目录读取一并更新；缺少原命令摘要的 incomplete 记录也不参与局部投影合并。之后新发起的列表读取仍展示它读到的事实，而详情属于最后一次有效单条读取；这不是全页原子快照，也没有把独立运行列表、停止卡片和开始记录的轮询时刻合并。切换历史选择、离页／返回后，旧详情、开始 POST 或原请求恢复响应不能抢回新的详情选择或自动选择任务；查询失败提示标明原请求身份。

已核实的原命令字段、原结果和已知 job ID 独立于当前投影保存：后来的 unavailable 或缺失字段可以如实显示不确定，不能清掉这些绑定，再接受另一个 job 或矛盾的原结果。即使新记录的 metadata 不完整，其中提供的非空字段仍要与已知字段一致。目录所有行通过校验后才记录本次学到的绑定；同页最多保留 128 个请求身份，超限时拒绝新读取，不逐出仍已知的旧身份。动态投影和页面选择代次保持原有边界，这份身份记忆不恢复执行权限。

本轮新增 Node 反例覆盖旧行不更新、晚列表覆盖、矛盾绑定、旧 POST／恢复响应抢选等问题，保留原失败；真实浏览器原驱动在原 fixed-ID GET 后同时核对所选详情和精确历史行的实际任务文字，再保存截图。浏览器及安装资格仍须来自修复候选本身。

审查还补上了新任务排队后的职业内容固定：新执行从 PreparedRun 中恢复原职业包；实际 held executor 用例在排队后修改职业目录，运行仍产生原包与原初始资源。预览中的内置默认阶段按当前任务运行器的固定 fight、collect、talk 规则投影；schema 2／3 直接来自所选 MissionProgram。模型文件仍为 not_checked，初始资源只属于静态样例。

合法角色确认与非法参数现在记录为配置问题，只有确实缺失或不一致的角色确认才使用对应角色原因。第一轮后端测试中误用旧 catalog 字段名、独立存储测试中缺少样例配置、以及前端测试使用非领域条件名的作者错误均保留为原失败，没有为此改变旧执行分母或添加不存在的任务条件。

## 接口附录：前后端共同固定的 DTO

下列字段是本轮接口合同。SHA 字段均为小写 64 位十六进制；请求及已发生的 job ID 均为小写 32 位十六进制。`role_label` 为 null 或不超过 100 字符的非空角色标签。错误原因均为有界 `{code, detail}`，不是供用户执行的命令。

### 任务预览

外层严格为 `{schema_version:1, scope:"project_owned_synthetic_task_preview", ready, preview, preview_sha256, problems, read_only:true}`。无效业务配置返回 `ready=false`、两个 preview 字段为 null；合法外层的预览请求不产生开始记录。

| `preview` 字段 | 精确结构 |
| --- | --- |
| `schema_version`, `kind` | `1`, `"run"` |
| `selection` | `{job, map_id, model, mission}`，四项均为实际服务端选择字符串 |
| `class_definition` | `{kind:"builtin"或"package", id, version:string或null, definition:object, content_sha256}`。内置定义为完整 ClassSpec，不凭简略 catalog 填空 skills。 |
| `map_definition` | `{kind:"builtin"或"package", id, version:string或null, entry_map, definition:object, content_sha256}` |
| `mission` | `{id, schema_version:1或2或3, conditional:boolean, entry_map, stages, content_sha256}` |
| `mission.stages[]` | `{map_id, phases:string[], navigation:object或null, transitions:[{condition,target_map}]}`；条件分支不能按数组顺序误读为必经路线。 |
| `parameters` | `{seed, max_steps, fault, model, model_file_qualification:"not_checked", wall_clock_duration:null}` |
| `input` | `{role_label:string或null, profile:object或null, confirmation:object或null, receipt_sha256:string或null}` |
| `initial_state` | `{scope:"static_synthetic_fixture", map_id, x:number或null, y:number或null, hp:number或null, mp:number或null, ammo:number或null, current_game_resources:"not_read"}` |
| `end_conditions` | 新预览为 `["mission_complete","step_budget_exhausted","supervisor_terminated","operator_stop","execution_error"]`；历史原件保留当时的结束条件。 |
| `cancellation` | 新预览为 `{queued:true,running:true}`；历史原件保留当时的 false，不据此授予当前控制权限。 |
| `ready_for_user_acceptance` | `false` |

### 单条开始记录

GET 单条与 POST 返回相同形状。完整记录的原结果不可变；projection 在每次读取时反映精确绑定的已有 job。响应中的 `read_only` 指展示记录本身不会恢复执行；显式 POST 仍是写入命令。

| 字段 | 类型／含义 |
| --- | --- |
| `schema_version`, `scope` | `1`, `"project_owned_synthetic_start_history"` |
| `request_id` | 固定请求 ID；损坏记录仍能从合法文件名取得它 |
| `created_at`, `command_sha256`, `expected_preview_sha256` | 字符串；原 envelope 无法核验时为 null |
| `config`, `role_label` | 原命令的配置对象及角色标签；无法核验时为 null |
| `record_state` | `"complete"` 或 `"incomplete"` |
| `result` | null 或 `{precheck,dispatch,code,detail,job_id,preview,preview_sha256}` |
| `result.precheck` | `"accepted"`、`"rejected"`、`"unknown"` |
| `result.dispatch` | `"accepted"`、`"not_attempted"`、`"unknown"` |
| `result.code`, `result.detail` | 有界稳定原因码及人可读说明；正常提交码为 `"submitted"` |
| `result.job_id` | 写结果当时精确匹配的已发生 job ID 或 null；不是预定 ID |
| `result.preview`, `result.preview_sha256` | 本次固定前检预览及摘要；未取得时为 null |
| `projection` | `{job_binding,job}` |
| `projection.job_binding` | `"matched"`、`"absent"`、`"mismatch"`、`"unavailable"` |
| `projection.job` | null 或 `{id,state,outcome,error}`；后三项来自已有任务，不冒充开始结果 |
| `problems` | `{code,detail}` 数组，保存不完整或损坏等问题 |
| `read_only`, `ready_for_user_acceptance` | `true`, `false` |

仅 `result.job_id` 和 `projection.job_binding="matched"` 时的 `projection.job.id` 可以指向实际任务。内部预定 ID 不作为“已创建任务”公开。`result=null` 时即使 projection 找到任务，也不补写成功结果。

### 开始记录目录

固定外层为 `{schema_version:1,scope:"project_owned_synthetic_start_history",inventory,records,read_only:true,ready_for_user_acceptance:false}`。

`inventory` 严格包含 `{request_slots,known_requests,complete,incomplete,unknown_entries,total_bytes}`：已知请求包括全部不完整 ID；`request_slots=known_requests+unknown_entries` 用于有界存储预算。无法归属的残留条目单独展示，不能冒充确定发生的开始请求，也不能从容量统计中消失。

`records` 包含所有有界已知请求的摘要。摘要保留单条结构，但移除 `config`，添加 `selection:{job,map_id,mission}|null`；`result` 移除大体积 `preview`，其余字段保留。历史配置缺失／无效时 selection 为 null。界面读取单条详情后才能展示其完整固定预览。
