# 自有窗口练习的本地反馈

本增量为[已结束的自有窗口练习](OWNED_DESKTOP_WORKBENCH.md)接通 D08 的素材选择、隐私处理、实际输出预览和本地 ZIP。来源保持 `project_owned_native_desktop_visual_loop`；它记录软件自己窗口的真实桌面采集与有限执行，不是正式客户端或用户验收结果。

完整 v8 / 22 章范围、原用户计划及所有 `not_run` 用例保持不变，`ready_for_user_acceptance=false`。当前不要求用户安装中间包、测试、整理日志或补录资料。

## 普通入口

1. 在【自有窗口练习】选择一份已经实际结束、完整封存并能回看的记录，点击【选择本次练习的反馈素材】。
2. 软件核对所选作业、原运行身份和封存，准备独立的公开素材投影，再进入既有【本地反馈】页面。候选素材默认全部不选；不创建验收账本、用户观察或新的任务尝试。
3. 逐份选择原帧或公开动作记录。图片可按原像素坐标遮挡；JSON 只输出明确勾选的标量字段。每次最多选 16 份素材。
4. 【生成脱敏预览】后逐份打开实际输出。页面显示输出文件对应的原帧及遗漏序号，施放原记录中的 `UNKNOWN` 继续显示为未确认。
5. 逐份核对并明确确认后，【导出本地反馈包】保存同一批预览字节和清单。软件不上传或发送反馈，也不填写验收结果。

反馈页的【返回自有窗口练习】始终可以返回当前控制界面。准备历史反馈不占用 native 控制锁，不会把另一场练习的停止请求改成对历史项操作。响应丢失时不自动重发 prepare、preview 或 export；切换记录或离开页面后，旧响应不能改选新来源、恢复旧确认或触发下载。

没有完整封存、实际 Future 尚未返回或原件已经变化时，不开放新的反馈投影。已有现场保留，不回填缺失帧，不借邻帧或公开样例补齐，也不重新执行练习。

## 原始字节与公开投影

`OwnedDesktopWorkbench.capture_feedback(id)` 先检查实际已准入作业是否结束，再核对原 request/result、manifest、公开 review 及其成员。原件读取和投影生成在 native 控制锁外进行。

`capture_owned_desktop_review` 从一次被动核验捕获的同一批原件生成既有公开 review 和对应 PNG 字节。原有回看 schema 和输出保持不变；新增接口只把已核对的公开内容交给反馈层，不传出 oracle、nonce、commands、responses、原始机器路径或 source identity。

独立投影绑定以下身份：

| 字段 | 含义 |
| --- | --- |
| `id` | 工作台原作业身份 |
| `run_id` | 原生产者运行身份；prepare 与所选回看中的身份一致 |
| `manifest_sha256` | 原始封存清单的实际字节摘要 |
| `review_sha256` | 对应公开回看的字节摘要 |
| `projection_sha256` | 固定公开素材及其严格元数据的投影身份 |

候选目录只有最多 60 张实际保存 PNG 和 1 份公开 review。原帧的序号、字节数、PNG 摘要和两个单调时钟值与原证据对应；时钟在 HTTP、JavaScript 和 ZIP 中始终是十进制字符串，不转换成可能失真的浮点数。

`result_status`、计数、执行前缀和视觉效果分别保留。`prefix_saved` 不是完整任务完成，执行确认也不能改写视觉效果。反馈的 `is_execution_attempt=false`、`attempt_denominator_contribution=0`，不会增加运行分母或把导出记成执行成功。

## 登记、并发与容量

每个 Workbench 宿主只允许一个反馈控制器。控制器使用独立的单线程 worker；这样历史图片读取和隐私投影不排在 native 执行队列中。反馈写入在自身 SQLite 事务中核对实际库存、创建独立阶段目录、写完固定收据后原子发布；中断与未知残留继续占配额，已有正常投影不被覆盖或删除。

| 约束 | 当前固定上限 |
| --- | --- |
| 已登记及残留的反馈会话 | 8 |
| 合并候选素材 | 128 个、64 MiB |
| 新模式单次选中素材 | 16 个（PNG 与公开 JSON 合计） |
| 全反馈保存空间 | 512 MiB，实际残留文件也计入 |
| 等待中的实际反馈操作 | 16 |
| 导出上下文 | 沿用全局 8 KiB，不扩大 |

既有 FeedbackStore 的全局单次 32 项上限不变；16 项只约束这个新来源。反馈候选登记与全保存容量分别检查，新写入还预留既有有界 preview/export 所需的空间。

重复 prepare 核对已经登记的同源投影并返回同一身份；源或投影不匹配时拒绝，不能用重新计算摘要的派生文件批准自身，也不能静默重建。链接、硬链接别名、非普通文件和读取前后身份变化在新适配层被拒绝。

## 预览与导出关联

复用既有 FeedbackStore 的逐字段选择、图像遮挡、隐私字段拒绝、真实预览、明确确认及精确 preview SHA 检查。新 `owned_desktop_feedback_only` context 采用严格字段和类型校验：

- `owned_desktop` 带原 job/run/seal/review/projection 身份、原计数与 cast 状态。
- `selected_assets` 与实际输出文件的 source ID 和类型一一对应；PNG 关联精确原序号及字符串时间，公开 JSON 的帧和时间为空。
- `omitted_frame_sequences` 严格等于原保存帧集合减去本次输出 PNG；`review_selected` 只表示公开记录是否有输出，不代表全文已加入。
- 原始动作明细只在用户可逐字段选择的 review 中，不自动加入 context；固定上下文不包含自由文本原因或私有字段。

前端独立核对唯一公开 JSON 的摘要与绑定的 review SHA 一致；预览两份文件数组必须保留所有条目，并有唯一来源、文件身份和包内路径、有效字节数与摘要。导出响应的 export ID、preview ID、manifest SHA 及同源下载路径须与刚确认的预览完全一致，同一作业中的旧 ZIP 也不能替代当前选择。

新预览、读取预览及导出会在既有 `_load` 检查点重新核对原封存和固定投影；源缺失、变化、跨记录复用或改写后重算派生清单都会冲突。完成后的 ZIP 则可独立读取：即使无关原件随后丢失，已确认文件仍按原登记、清单与字节校验返回，不重新生成。

## 关闭与工作区占用

`busy_jobs()` 根据保留的真实 Future 是否已返回报告聚合反馈活动，不以磁盘收据已经写完作为结束依据。`close(wait=False)` 关闭新操作入口并返回当前事实；`close(wait=True)` 等已准入操作和实际 worker 退出，不取消或重放操作。

ASGI lifespan 先请求 native 练习停止，再等待反馈关闭，之后关闭只读观察服务并释放 Workbench。等待同步反馈线程使用线程池，事件循环仍可运行。托管版本入口把反馈活动纳入 busy 检查、父管道断开处理和最终退出事实；活动未结束不能建立正常关闭快照。

直接调用公开 `Workbench.close()` 也会先等待同一宿主的反馈服务，随后关闭既有执行器和工作区租约。整个等待过程不持有 native 控制锁或 manager 锁。

版本管理器对 `owned-desktop-feedback/feedback.sqlite3` 使用独立、精确的保存合同：`user_version=0`，仅有 `feedback_sessions(id TEXT PRIMARY KEY, receipt TEXT NOT NULL, receipt_sha256 TEXT NOT NULL)` 一张表。它与其他已知数据库一样通过真实 SQLite backup 固化已提交记录，核对 schema、约束、完整性及行摘要；原帧、公开投影、预览和已完成 ZIP 随同工作区原字节保存。此合同不添加应用迁移，不扩大已有全工作区路径、文件或空间上限，也不接纳其他路径的同名数据库、未知表、列、触发器或版本。正常退出和同代码恢复条件保持原样，各数据库的独立快照不冒称跨库原子事务。

## HTTP 合同

固定前缀：`/api/owned-desktop-practice/sessions/{id}/feedback`。所有路径使用服务器已保存身份，不接收任意目录、窗口、动作或回放参数。

| 请求 | 行为 |
| --- | --- |
| `POST /prepare` | 严格输入 `expected_run_id`、`confirmed:true`，明确准备或核对同源候选 |
| `GET` | 只读既有候选；不自动 prepare |
| `GET /sources/{source_id}`、`/content` | 按请求的精确 SHA 返回素材说明或同源字节 |
| `POST /previews` | 严格输入投影 SHA 和 1–16 项选择 |
| `GET /previews/{preview_id}`、`/files/{file_id}` | 核对并读取实际输出 |
| `POST /exports` | 指定 preview ID、精确 preview SHA，明确确认 |
| `GET /exports/{export_id}` | 返回已经完成且属于此 job/run/projection 的 ZIP |

继续沿用同源、本机服务、严格请求字段、有界请求体及响应 `no-store` / `nosniff`。新模式与验收记录、录像投影和随包反馈演练保持独立来源。

## 已复现问题与验证范围

独立边界首轮 26 例中有 25 通过、1 失败：给投影 PNG 加硬链接后仍能读取。修复限定于新适配器的普通单链接文件、目录链和读取前后身份校验，旧 FeedbackStore 全局合同未放宽或重定义；原 26 例期望保持相同，修复后全通过。

随后独立追加直接关闭宿主的真实反例：反馈 Future 仍阻塞时，旧 `Workbench.close()` 已返回，外部 SQLite 进程能够取得独占事务。窄修复在释放租约前等待反馈服务；同一反例保持字节不变，完整 27 例通过。两份原始失败、源码快照、JUnit 与后续通过分别保留。

整合审查另以生产 JavaScript 和隔离 Node harness 实际复现四个 UI 反例：接受不匹配的公开 review SHA、将重复输出来源静默折叠、两份数组同时缺少输出 SHA 仍通过，以及同作业旧导出响应触发下载。前端新增上述严格关联检查，并修正正向 authored fixture 的合同字段；四份原反例及当时源码保持不变，修复复验与正向流程分别保存。这些反例不代表后端已经接受伪造封存。

首次完整远端回归的源码 `ab43eda` 在 Ubuntu 得到 6,090 通过、1 失败、88 跳过，实际用时 526.99 秒。原有 `test_managed_workspace_copy_preserves_timer_records_and_independent_new_writes` 在普通服务正常关闭后复制工作区，因新反馈数据库尚未登记到严格存储合同而被拒绝；其后安装和 Chromium 步骤没有执行，浏览器截图为 0。修复仅为上述固定路径补充精确数据库声明，原失败测试和未知数据库拒绝不变，并增加实际反馈保存／恢复与 schema／WAL 边界检查。旧源码的原始日志、JUnit、包和通过的 native／HTTP 分项分别保留；修复后的完整源码须重新取得自己的资格。

同一 `ab43eda` 的独立私有离线安装随后在 `install_and_switch / activation` 实际失败，原错误为 `Unknown workspace database cannot be activated`。应用健康检查子进程已正常退出，但版本和工作区没有激活，工程 driver 以 1 退出。原安装证据不包含工作区 payload，因此它直接证明的是未知数据库激活被拒绝；具体新数据库路径的归因来自同源代码、上述完整回归和本地复现。修复后的实际安装仍需自己的独立门禁，存储测试中的安装夹具不能替代该验证。

保存合同修复源码 `3e5fbf2` 的原 Ubuntu 完整回归为 6,101 通过、88 跳过、0 失败，用时 900.40 秒；原复制失败和新增十项存储合同均通过，隔离安装包自检通过。随后 Chromium `158.0.8127.88` 的自有窗口 UI 资格为七项通过、一项失败，最后一项移动端反馈尚未运行。桌面反馈已完成 prepare、preview、export 三个请求，但 `Download.path()` 抛出 `Download.path: canceled`；原报告没有下载 ZIP 摘要，保留七张成功场景截图和一张失败截图，不能记成九项或十一张截图通过。旧 acceptance 浏览器脚本的两条 `Task exception was never retrieved / Target closed` 也保留，不能用它们代替本次下载失败的具体归因。

对原 authored 静态服务直接请求该精确导出 URL，实际复现 HTTP 404。这证明原测试服务没有附件入口；Chromium 下载是否绕过 routing 仍是结合原请求记录的推断。窄修复只让 browser fixture 为当前场景明确登记精确 URL 和已生成的不可变 ZIP，真实 loopback 服务返回这些字节，并记录实际 GET 的状态、完成写入的字节数及摘要。若下载进入 Playwright routing，明确继续到同一服务；场景结束清空登记，旧场景和相邻 URL 均不提供附件。原九个场景、实际 `Download.path()` 读盘与 ZIP 逐字节相等、三次 POST、无 native 动作及原期限保持不变，并补记浏览器下载 URL、文件名与 failure。独立纯 HTTP 回归不需要启动 Chromium；它不代表修复源码已经通过真实浏览器资格，最终源码仍须取得自己的远端原件。

本地 HTTP 检查覆盖实际路由、精确原 PNG、实际遮挡像素、明确 JSON 字段、preview/ZIP 字节相等、跨源/同源限制以及真实 Future 对托管关闭的阻断。Node 检查使用生产 JavaScript 与明确构造的 DOM/API；真实 Chromium 单独验证普通与 390 像素界面，但其数据仍是明确构造的 mock API/PNG，不能冒充原生执行。

既有两例 Windows TCP/native 资格在自己的最终源码上追加实际反馈检查：正向原生运行后的首末原帧、遮挡及 UNKNOWN 字段进入实际 HTTP 预览和 ZIP，并在服务器真实关闭重开后核对同一 ZIP。保存合同修复再让同一正向例对已正常关闭的真实工作区执行独立复制、固定快照及恢复，在恢复位置重新启动实际 HTTP 服务，核对原 review、候选清单和相同 ZIP，并重新验证原工作区未变化和快照仍有效；这个存储检查不冒称应用安装或激活。停止用例继续验证实际工作未返回时反馈 prepare 被拒绝。原两例数量、120 秒进程时限、native 动作/采集/10 秒/250 毫秒预算都不改变。

新增两模块进入严格玩家包清单和隔离 wheel 静态导入检查；installed smoke 核实实际页面入口及未知反馈 GET 不会制造练习。安装静态检查不算 native 执行。准确最终 head 的全部 CI、原件审查与合并身份只记录在本增量 PR，不将父版本结果借给新源码。
