# 私有离线载体的真实 Windows 入口门禁

本门禁覆盖新载体的中文 CMD 入口、首次打开、重复启动拒绝、正常关闭和重开，并检验数据库缺失或为空时的拒绝与还原。
它不安装应用、不执行业务任务，也不把现有私有应用安装证据改写为新入口证据。
`clean_machine_verified`、`outer_installer_verified`、`full_a_b_matrix_verified`、
`application_installation_verified_by_this_gate` 和 `ready_for_user_acceptance` 均保持 false；
真实用户用例保持 `not_run`。完整 v8、22 章和既有用户验收计划不变。

## 实际入口与进程

`scripts/verify_private_carrier_entry.py` 在真实 Windows 桌面运行，使用被动核验过的独立载体。
driver、observer、载体和证据目录位于源码 checkout 之外；工作目录与数据目录相互分离。
材料准备阶段可以从明确批准的 GitHub 工件获取原件；实际入口使用已有完整离线材料。
这不能证明整台电脑始终断网，也不能证明没有预装开发环境的电脑已通过。

启动前对完整载体做 SHA/大小/文件清单校验，并按固定合同逐字节核对 CMD。
随后以 `GetSystemDirectoryW` 返回的系统目录为锚，固定启动其中的
`cmd.exe /d /v:off /s /c`，让中文 CMD 文件执行
同一载体里的 `runtime\python.exe -I -B -X utf8 launch.py`。
driver 不导入或修改产品模块，不加入产品测试后门，也不向产品界面自动提交安装或任务。

driver 保持自己创建的 CMD 进程句柄，通过 Windows 进程快照查找该活进程的 Python 子进程。
它检查当前父子关系、子进程创建时间、进程句柄中的 PID 与完整可执行文件路径，再保留该
子进程句柄。窗口枚举只保留该仍存活子进程拥有、标题明确匹配的可见窗口。关闭前重核
窗口身份，只给该窗口发送正常 `WM_CLOSE`；不会按进程名操作其他进程，也不发送全局键鼠输入。
实际退出必须同时由持有的 Python 和 CMD 进程句柄证明，不能用报告文件出现或 PID 消失代替。

Windows API 合同依据 Microsoft 官方文档：

- [PROCESSENTRY32W](https://learn.microsoft.com/en-us/windows/win32/api/tlhelp32/ns-tlhelp32-processentry32w)
- [Process32FirstW](https://learn.microsoft.com/en-us/windows/win32/api/tlhelp32/nf-tlhelp32-process32firstw)
- [QueryFullProcessImageNameW](https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-queryfullprocessimagenamew)
- [GetProcessTimes](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-getprocesstimes)
- [WaitForSingleObject](https://learn.microsoft.com/en-us/windows/win32/api/synchapi/nf-synchapi-waitforsingleobject)
- [GetSystemDirectoryW](https://learn.microsoft.com/en-us/windows/win32/api/sysinfoapi/nf-sysinfoapi-getsystemdirectoryw)

## 入口场景

| 场景 | 必须观察到的结果 |
|---|---|
| 首次打开 | 真实中文管理窗口可见；两份位置收据原字节相等，准确绑定载体、runtime 和独立数据根；正常关闭后 Python 与 CMD 均自然退出 0。 |
| 重复启动 | 第一窗口仍由原持有进程拥有；第二条真实 CMD 链显示自身的中文失败窗口，关闭后 Python 与 CMD 均自然退出 1；原数据和位置收据未改。 |
| 关闭后重开 | 使用同一 CMD 再次显示管理窗口；位置绑定与已有数据保持原字节；正常关闭后 Python 与 CMD 再次自然退出 0。 |
| 损坏后打开（四次） | 在测试副本中分别移走两个数据库或提供空文件。窗口和错误输出指明故障，两个进程退出 1，已存数据维持原字节。 |
| 还原后重开 | 测试程序放回原数据库后重新打开并正常关闭。两个进程退出 0，位置绑定、档案清单与原始数据库一致。 |

每个窗口出现的上限为 300 秒，每次正常关闭后的进程退出上限为 120 秒。
首次标题可见后还须连续观察同一窗口的稳定几何：至少 3 次观测且持续 0.3 秒，
全部属于原来的 300 秒窗口期限，最后一次观测完成后仍须在期限内。每次用不超过剩余期限且
最多 100 毫秒的 `SendMessageTimeoutW(WM_NULL)`
检查这个持有子进程的消息循环，并以 `GetUpdateRect(..., FALSE)` 只读观察根窗口待绘制区域。
管理窗口外框和客户区还须在同一驱动 DPI 坐标系的 monitor work area 内。
任一位置、身份、可响应性或待绘制状态改变都重新计算稳定区间；错误窗口保持其原有身份与退出合同。
这只是捕获就绪条件，不能证明完整页面已经绘制或替代原图人工复核。驱动不移动窗口、
不要求重绘、不导入产品代码，也不提交任何业务操作。
独立 observer 的总上限为 1800 秒、`post_verify` 后退出上限为 120 秒、诊断栈延迟为 15 秒。
这是一条新入口门禁的明确边界，不改变 PR121 或既有安装/升级门禁的时限。
只有外部 observer 的真实进程退出证据、四个生命周期标记和内部全部场景结果同时通过，
才能记录此入口工程门禁通过。出现诊断栈本身不能替代失败条件或成功条件。

Windows 的启动字节锁在第一进程存活时不能当作普通可读文件去扫描。
重复启动前后的只读数据比较明确排除该单个锁文件；首个进程关闭后再读取并保留它的原件。
不忽略其他未知文件、损坏位置收据或产品材料变化。

## 原始证据与失败

每个场景保留 CMD/Python 进程身份、窗口句柄/标题/边界、真实桌面区域截图、原始 stdout/stderr、
实际退出码和关闭时序。截图是 Windows 桌面的真实像素，不能代替进程或状态证明。
每张原 PNG 旁另存绑定其原 SHA 的 `.geometry.json`，含截图前后 frame、native client、
monitor、work area、DPI、持有进程归属及截图后的窗口枚举。两端几何和完整窗口身份仍必须
完全相同；捕获后不相同时先保留原 PNG 与收据，再明确失败，不能用重拍覆盖失败图。
若窗口或归属进程在后检前消失，收据保存已有字段与有界错误，并重抛原异常；不能把缺失
的后检值当成稳定。收据写入本身失败时也保留原异常，并另记写入失败。
完整载体的前后清单、位置收据、关闭后的数据文件与独立 observer 证据一起保留。
数据原件最多 512 个文件、单文件 4 MiB、总计 16 MiB；截图限制宽高各 4096、单张 PNG 16 MiB。

失败输出不覆盖、不自动清空。清理首先请求正常关闭已证明归属的窗口；只有已绑定并仍持有
句柄的自有进程才能在失败清理中被强制结束，且该情况永远不能算正常退出或门禁通过。
清理异常同时保留，不能遮盖原错误。系统进程快照中的其他进程信息不写入证据。

Linux 的被动材料校验、源码检查与明确的非 Windows 拒绝用例均只属于准备工作。
在真实 Windows 运行、收取原件和独立复核完成前，本文件不登记任何入口通过结果。

## 首次 Map 与截图的边界修正

run `48387896209` / job `148603286416` 的准确工程源为
`091ec731eff89959445f89e74211e2595696f95e`，使用 c177 应用原件。
它在第一个真实 CMD 场景的截图末尾失败：`owned window changed during screenshot`。
首次枚举外框为 `[44,51,1024,768]`；原 PNG 已写出但客户区未完整绘制，原报告没有保存
截图后的外框，所以不能把最终位置或持续绘制故障当成已观察事实。
窗口首次 Map 定位与过早截图之间的竞争是据此作出的解释，后继实际运行须分别验证。
该失败 run、原 PNG、driver exit 1 和未知后代状态保留，不能由随后成功覆盖。

修正只在 observer 中加入上述就绪检查和几何原件，不改变已锁定应用、载体源码、原材料、
窗口总时限、正常关闭条件或截图前后身份断言。依据 Microsoft 的
[WM_NULL](https://learn.microsoft.com/en-us/windows/win32/winmsg/wm-null)、
[SendMessageTimeoutW](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-sendmessagetimeoutw)
与 [GetUpdateRect](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-getupdaterect)
合同，WM_NULL 检查响应性，非零有限 timeout 保留边界，`bErase=FALSE` 不发送背景擦除请求。

## 测试程序复审修正

v1 的作者 Linux 准备测试为 20 项通过；随后独立四项反例真实得到三项失败、一项通过。
这暴露了测试程序自身的判断漏洞，不代表已经在 Windows 执行或产品已产生相应异常。
v1 原源码、测试输出和独立反例全部保留，v2 仅修正以下判断边界：

- 初次路径状态与打开后文件描述符状态以稳定身份、大小、mtime 及可用的创建时间交叉比对，
  只允许 Windows 已知的可执行文件权限位差异。ctime 不跨 API 强求相等；路径前后和
  描述符前后各自仍比较包含 ctime 的完整状态，不能把检测删除。
- 初始数据库只支持已经正常关闭且无 sidecar 的新建数据库。immutable 只读打开之前、
  查询之后及最终复读时，都拒绝 `-wal`、`-shm`、`-journal`；原件保持原样，不做 checkpoint。
- 精确检查 SQLite 非内部对象：运行日志必须只有 `events` 表，注册库必须只有 `entries`
  和 `active` 表。VIEW、trigger、未知表和异常初态字段均拒绝，不能仅凭查询得到零行判为空。

独立反例使用自有微型文件和 SQLite 数据库；没有打开 Windows 设备、运行载体或改写真实业务数据。

## 系统 CMD 与私有材料的不同文件边界

真实入口 run `46804521126` / job `143199063366` 在 `EntryProcess.start` 中调用
`plain(COMSPEC)` 时失败；`Popen` 尚未执行。该原报告没有记录系统 CMD 的实际 mode 或 nlink，
因此不能把硬链接数量写成这次失败的实测根因。Microsoft 的
[System Writer 说明](https://learn.microsoft.com/en-gb/windows/win32/vss/in-box-vss-writers)
指出 System32 的许多系统文件与 WinSxS 文件存在硬链接；系统文件不能直接套用自有材料的
单链接所有权规则。这是本次窄修正的依据，原失败报告保持失败。

现有 `restricted_environment` 仍从白名单中的 `SYSTEMROOT` 构造 `COMSPEC`；它没有继承
宿主任意原始 `COMSPEC`。driver 现在还要求这个受限环境中的 `SYSTEMROOT\System32` 和
`COMSPEC` 分别与 Windows API 返回的目录及该目录下固定的 `cmd.exe` 相等。
比较仅采用 Windows 的路径大小写语义；不展开变量、不调用 resolve、不接受相对路径、
`.`/`..`、重复分隔符、NUL、UNC、扩展命名空间、备用数据流或尾部空格/句点别名。
API 使用明确的 `LPWSTR, UINT → UINT` 签名和 32768 字符缓冲区；返回零、返回值达到或
超过容量、字符串长度与返回值不一致时均拒绝，不使用截断内容继续启动。

只有上述固定系统命令的文件检查允许 `nlink >= 1`。命令必须是非空普通文件，文件和每级
祖先都不能是 symlink/reparse，祖先必须是目录。原 `plain`、`read`、私有载体/runtime/
证据材料的单链接限制和受限环境内容不变；没有通用“允许硬链接”开关。

每个场景的原始 process record 新增 `system_command_file`，记录 API 锚、命令路径及
`Popen` 前后的路径状态和实际持有文件描述符状态，包括设备、inode、mode、nlink、大小、
mtime、ctime、可用的创建时间、文件属性与 reparse tag。同 API 前后必须完整相等；
路径与描述符初次交叉比较只复用已有的 Windows mode/ctime 差异规则。持有文件在进程
创建后才关闭，发生替换、写入或链接数变化会失败；已返回的 Popen 对象仍保留给现有
自有进程失败清理，不会丢弃或改为按 PID 接管。后核验异常记录在原件中；若 Popen 等步骤
已经抛错，保留原异常并追加后核验说明，不用第二个异常遮盖它。文件句柄关闭失败也单独
记录；已有异常继续作为主异常，不能被关闭错误替换。

Linux 回归使用实际自有硬链接、替换及写入，另以明确的 API 返回值替身检查长度和路径
拒绝。这些仅证明窄文件边界和错误保存行为；不执行 Windows 命令，不表示真实入口已通过，
也不改变 300/120/1800 秒时限、私有解释器隔离或任何最终用户验收状态。


## 关闭后的数据库损坏与恢复

Windows 工程门禁先完成首次打开、重复打开和正常重开，再封存这次测试创建的完整健康档案。测试在原绝对路径新建一个独立副本，保留固定位置绑定。四个场景分别移走或清空副本里的版本登记库及操作日志库。每次都从同一中文 CMD 启动，检查私有 Python 拥有的失败窗口、包含具体数据库名的中文错误和两个进程的实际退出码 1；对比退出前后全部档案文件的长度、SHA-256 及目录清单。

测试程序只在拒绝证据完整时，将保存的数据库原字节还原到副本。四次还原逐一核对完整档案，最后再从 CMD 打开管理窗口并正常退出，核对两个原始数据库、初始登记 nonce 和位置绑定。工件保留健康原件、损坏前后清单、错误输出、截图和恢复后的进程证据。这个原生用例使用新建空业务档案；另有开发自测用一个已经登记应用并生成安装计划的档案检查相同四类损坏。测试程序中的还原操作不构成产品备份恢复界面验收。真实用户用例仍为 `not_run`。
