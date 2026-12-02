# 原生工程 driver 的退出观察

此增量补齐工程验证进程的退出证据，不宣称已经解释或修复 PR116 的实际停滞根因。PR116 的 [运行 46675716164](https://github.com/www1350/maple-vision-platform/actions/runs/46675716164) 在 2026-12-01 17:43:47.6274775Z 打印场景 `passed:true`，随后直到 18:09:43.2938579Z 被取消，间隔 1555.6663804 秒。该 run、Windows job 和原生步骤均为 cancelled。最后受管应用子进程的正常退出不等于外层验证 driver 已退出；原件没有外部 driver 退出码或停滞线程栈。

原业务操作、进程归属、正常停机和数据保护门禁保持原合同。全部实际用户用例仍为 `not_run`，没有中间用户验收请求，`ready_for_user_acceptance=false`。

## 两层结果与实际进程

`scripts/observe_native_driver.py` 只使用标准库，不导入 Tk 或启动应用。工作流向它提供原 driver 的明确完整命令、固定结果路径和独立的新诊断目录：

- 私有安装仍使用同一固定私有解释器，以及 `-I -B -X utf8`、checkout 外 driver 和原有全部业务参数。私有 driver 在原 `restricted_environment()` 前建立诊断对象；原环境隔离函数不放宽。包括观察器在内的六份 driver 文件由原逻辑在运行前后绑定。
- 旧版本管理原生门禁仍使用其选定 Python 和原参数。观察器实际持有这次 `Popen`，不按 PID 或端口接管任何其他进程。
- 原环境逐项转发，唯一新增变量包含本次诊断目录、nonce、driver 字节身份、诊断延时及总预算诊断的单调时刻。记录不包含环境变量秘密；参数及 cwd 明确保留。不会用 `runpy` 替换原入口或删除隔离参数。

原业务报告保留原样。外层成功还必须满足：实际 held `Popen` 退出码为 0；stdout/stderr 已在有界等待内达到 EOF；本次 PID、nonce、参数、解释器和隔离标记一致；`main_started → post_verify → main_returning → atexit_reached` 属于这次运行；main-returning 所记录的原报告大小与 SHA 等于退出后实际字节；报告的工程 scope、`schema_version`、`passed` 和 readiness 类型/值正确；driver 与观察器源字节未变。

观察器输出 `launch.json`、`stdout.log`、`stderr.log`、四份独立发布的阶段 JSON、`shutdown-tracebacks.txt` 和 `driver-exit.json`。外层 shell 另打印观察器命令实际返回码。工作流成功、原报告成功和外部正常退出必须同时检查，不能仅凭一个 `passed:true` 字段认定完整门禁通过。

## 有界诊断与失败

post-verify 与 main-returning 记录实际 Python 线程名称、ID、daemon/alive 状态和栈，以及实际管理器关闭状态、持有子进程及工作线程状态。线程列表和栈有明确上限，截取情况单独记录；这些瞬时状态本身不代替外部退出证明。

driver 建立诊断对象时预设一次总预算到期前的 `faulthandler.dump_traceback_later`，明确 `repeat=False, exit=False`。post-verify 只在自己的诊断时刻更早时提前这个 watchdog；兼容旧配置没有总预算时，仍在 post-verify 启动一次。具体规则见下节。诊断文件描述符保留到实际进程退出，避免解释器对象清理期间提前关闭并被其他文件复用。官方 [faulthandler 文档](https://docs.python.org/3.12/library/faulthandler.html) 说明了延时栈与描述符生命周期要求；实际栈内容来自执行，不能由构造的成功布尔值代替。

每个 stdout/stderr 默认最多保存 8 MiB。读到超额字节即失败，仅保存实际原始前缀，明确记录已观察与已保留字节；截断后绝不继续计成功。阶段记录总额 2 MiB、原报告 4 MiB、traceback 16 MiB；输出必须新建，拒绝链接、重解析点、与业务报告目录或 driver 重叠及旧报告复用。

总体超时或 post-verify 超时先写不可变 `failure-before-cleanup.json`，再仅清理观察器实际持有的 driver。terminate/kill 只是失败清理，永久保留失败，不能写成正常业务退出。未知孙进程状态明确保留；不删除运行时、工作区或数据，不执行 PID/端口接管。若保存失败记录本身失败，实际错误保留在外层错误输出与最终失败信息中，不伪称收据已保存。读取管道的 daemon 线程仅属于诊断观察器；应用与管理器的业务线程不改变。

原生 driver 另保存 `native-cleanup.json`。清理异常会使原本待返回的成功失败；原业务失败、清理失败、写证据失败分别保留，后一个错误不能掩盖前一个。这个静态报告盲点与 PR116 的未知实际停滞原因分开记录。

### 业务等待截止时的独立快照

安装过程也可能在 `post_verify` 之前停滞。两个入口因此在原有 `NativeManager.wait` 的 900 秒期限和失败清理的 60 秒期限仍观察到 busy 时，另外保存 `operation-timeout-0001.json` 至 `operation-timeout-0004.json`。这些文件有独立计数，每份最多 256 KiB；不占用或替代上述四个生命周期阶段。发布采用新建临时文件后重命名，已有快照不覆盖；外层收据绑定实际保留的快照及未完成临时文件。

每份快照记录实际 PID、driver 字节身份、阶段标签、实际单调时钟等待时长、原期限、当刻 busy 类型，以及最多 64 个 Python 线程各 32 层 frame 的相对文件名、函数名和行号。线程、帧、文字与字节配额的截取均明确标记；不读取 frame locals、环境、业务管道凭据或源代码行，也不调用 `controller.status`、`service.status()` 或产品锁。busy 表示界面仍有待完成操作，不单独证明已创建或尚未创建应用子进程。

截止时的 busy 失败已冻结：即使线程在诊断期间结束，仍抛出原超时消息。写快照失败作为异常附注保留，不能替换原超时。未启用退出观察器的旧入口不产生这些文件。该增量只增加实际位置证据，不延长原 900／60 秒等待、不优化或绕过产品核验，也不据此认定已查明 PR116 或私有安装失败的原因。

诊断对象在任何快照 I/O 前先锁存 deadline 次数，并将该事实附在原四个阶段上。外层要求次数始终为零，另外读取、核对和绑定实际快照；出现 deadline、未完成快照或不合法快照均不能通过。因此，即使调用方误吞原超时、写出 `passed:true` 并正常退出，甚至写快照失败而没有留下文件，原四阶段中的 deadline 事实仍会阻止外层成功。

### 总预算到期前的实际栈

准确源码 `a85666586101129d3f30807e1bc8a33c142137e3` 的完整 Windows [运行 46729934541](https://github.com/www1350/maple-vision-platform/actions/runs/46729934541) 在原生步骤达到 7,200 秒总预算后失败。官方工件中的外层收据是 `driver_total_timeout`、`normal_exit_observed=false`；只有 `main_started`，没有业务等待快照或 post-verify 栈。最终 held driver 退出码 1 是 observer 请求 terminate 后记录的，不能当作自然退出。这说明只在 post-verify 或界面等待分支启用诊断不足以观察同步业务代码停滞；日志中的“正在正常停止”也不能确定卡住的函数。

后继观察器在启动实际 child 前记录 `started_monotonic`、`total_trace_monotonic` 和提前量；提前量为原 `trace_delay` 与总预算一半中的较小者，生产工作流仍为截止前 15 秒。child 按这个绝对单调时刻启动一次 C faulthandler watchdog，不因进程启动延迟重新获得完整时间。Python 3.12 的 [monotonic 时钟](https://docs.python.org/3.12/library/time.html#time.monotonic) 是系统级且不受墙钟调整影响。已有四字段的旧诊断配置继续可读；未启用观察器的入口不新增定时器。

post-verify 仍保留原退出诊断：仅当 `post_verify + trace_delay` 严格早于已经安排的总预算诊断时刻，才以原延时替换 watchdog。原总预算诊断更早、相等或已经到期时，保留已有单次采样，不重复安排一个 1 ms 的异步采样。旧配置没有总预算时继续在 post-verify 启动一次。所有调用保持 `repeat=False, exit=False`，不在 main-returning 或 atexit 取消 watchdog；原 16 MiB trace 配额和留到 OS 退出的描述符不变。兼容文件名 `shutdown-tracebacks.txt` 因此也可能包含场景尚未返回时的栈。四个阶段 JSON 仍分别记录实际线程状态和栈，不依赖第二次 C 采样。

这个提前采样是位置证据，不是业务超时判定。若场景随后在原预算内完成、四阶段和实际退出全部合格，非空采样不会使它失败；实际超时仍先封失败再清理 held driver。机器未调度、driver 尚未初始化、文件写入失败或外部取消仍可能导致没有可用栈，不能保证每次总超时均能完成诊断，也不据此推断未记录的调用。

私有 [运行 46729652813](https://github.com/www1350/maple-vision-platform/actions/runs/46729652813) 则取得了两份真实业务截止快照：同一 worker 从 `RuntimeController._once:608` 的运行时重验推进到 `:624` 的后验，均在私有文件清单读取路径；返回后主线程在 executor 的退出 join 等待该 worker。这不是同一调用永久死锁的证明。所定位读取函数按配额申请缓冲区的独立缺陷及最小修复见 [私有原生门禁](PRIVATE_PLAYER_NATIVE_GATE.md)；新 Windows 结果必须重新取得。

观察器读取小阶段文件也存在按上限申请缓冲区的同类问题。它现在只申请已核实文件大小加一字节，原上限准入、前后 held/path 身份和长度检查全部保留。实际小文件分配反例、总超时前主线程/worker 栈、晚到 post-verify 不推迟采样，以及采样后正常完成仍通过均有真实子进程回归；这些作者实验不等于 Windows 产品门禁。

### 已到期诊断与正常退出的竞争（2026-12-02）

集成应用 `ae936a2890047b13815afad4b67019b0f3bd1c19` 的 [Windows CI 46851071798 / job 143355618796](https://github.com/www1350/maple-vision-platform/actions/runs/46851071798/job/143355618796) 保留一次真实失败：`test_diagnostic_before_total_deadline_does_not_make_a_completed_scenario_fail` 的子进程以 `3221225477`（`0xC0000005`）退出，外层正确拒绝；全套为 5,684 通过、1 失败、76 跳过。实际 checkout `120fe9d7d68c35536148c6439159ecd69ce933e9` 与应用 head 的 tree 相同。原 JUnit 已保留，该次工件没有失败子进程的栈，不能据退出码断定具体 C 调用。

已独立复现的调度缺陷是：原诊断已经写出字节后，post-verify 又安排 1 ms 原生 watchdog，与 main-returning、atexit 及解释器清理紧邻。CPython 的 [问题 #140815](https://github.com/python/cpython/issues/140815) 记录了类似 watchdog 与帧清理竞争；这只支持调查方向，不替代本次缺失的原生栈。修复移除这个重复安排，保留早到 post-verify、未完成 worker 和晚到 post-verify 的真实诊断、原超时以及正常退出判据，不增加重试或忽略异常退出。

确定性调度反例覆盖总诊断已过期、相等、仍更早和 child 延迟初始化，另保留早到 post-verify 与旧配置。真实子进程专项继续验证实际堆栈、四阶段、报告和 EOF。测试可通过 `MAPLE_DRIVER_TOTAL_DEADLINE_ARTIFACT_DIR` 将各次独立 child 的原始源文件、报告、阶段、采样及流写入新的保留目录；它是开发诊断，不向产品添加环境变量或用户步骤。新的 Windows 专项与综合运行各自记录结果，原失败不重定性。

## 工作流的有限时间预算

[GitHub 工作流规则](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idtimeout-minutes) 分别限制 job 与 step；job 到期仍会取消工作，`always()` 不能把所需时间自动延长。因此，观察器的期限必须落在外层步骤和 job 期限之内，并为失败清理及原件上传留出空间。

| 预算层级 | 完整 Windows CI | 私有安装门禁 |
|---|---:|---:|
| job 总上限 | 240 分钟 | 120 分钟 |
| observer 原业务窗口 | 120 分钟（7,200 秒） | 70 分钟（4,200 秒） |
| 含启动／有界失败清理的原生 step | 130 分钟 | 75 分钟 |
| 复制原 A 材料 step | 5 分钟 | 无此步骤 |
| preview 上传 step | 5 分钟 | 包含在下项 |
| `always()` 正式证据上传 step | 10 分钟 | 15 分钟 |
| 前置与 post 步骤剩余预算 | 90 分钟 | 30 分钟 |

完整 CI 在 PR116 的实际前置为 62 分 49 秒；扣除这些明确预算后还余 27 分 11 秒。现有工作流另保留较慢的 78 分 06 秒前置记录，按该记录仍余 11 分 54 秒。Linux job 保持原独立 20 分钟上限。

私有 [运行 46715318860](https://github.com/www1350/maple-vision-platform/actions/runs/46715318860) 的 job 开始于 18:29:25Z，原生步骤开始于 18:32:16Z，前置为 2 分 51 秒；按这次观测还余 27 分 09 秒。该执行的安装失败没有被此预算调整改写。两条 observer 的业务窗口、120 秒退出观察窗口、15 秒诊断延时及原业务等待值均不缩短或放宽。

这些余量只依据已见时长，不保证任意更慢前置、runner 故障或外部取消时仍能完成上传；发生取消或证据缺失时仍保留失败／不完整结果。此处没有以终止进程换取通过，也不把预算增加称作 PR116 根因修复或当前私有安装故障修复。

## 验证范围

本地专项使用真正的独立 Python 子进程，覆盖正常退出、非零退出、失败业务报告、报告后 non-daemon 线程挂起、错误 nonce、参数与源/报告字节绑定、缺失阶段标记、stdout/stderr 超额，以及捕获器部分构造失败。作者线程挂起产生的真实 `_shutdown` 与等待栈是观察器反例，不是 PR116 线程栈，也不是 Windows 应用安装结果。

截止诊断另用实际等待中的 non-daemon 线程执行两个原方法的短期限反例，核对 worker frame、秘密局部值未写入、写文件的真实拒绝、诊断期间真实线程结束仍失败、独立快照配额及未启观察器的兼容入口。短期限只属于作者反例；产品门禁默认期限不变。

两条实际 Windows 工作流仍需在新冻结源码上分别执行。旧取消、失败和成功业务报告保持原结论，不向后继源码继承 Windows 资格。
