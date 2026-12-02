# 私有离线载体的真实 Windows 入口门禁

本门禁覆盖新载体的中文 CMD 入口、首次打开、重复启动拒绝、正常关闭和重开。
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
随后启动实际 `%SystemRoot%\System32\cmd.exe /d /v:off /s /c`，让中文 CMD 文件执行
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

## 三个场景

| 场景 | 必须观察到的结果 |
|---|---|
| 首次打开 | 真实中文管理窗口可见；两份位置收据原字节相等，准确绑定载体、runtime 和独立数据根；正常关闭后 Python 与 CMD 均自然退出 0。 |
| 重复启动 | 第一窗口仍由原持有进程拥有；第二条真实 CMD 链显示自身的中文失败窗口，关闭后 Python 与 CMD 均自然退出 1；原数据和位置收据未改。 |
| 关闭后重开 | 使用同一 CMD 再次显示管理窗口；位置绑定与已有数据保持原字节；正常关闭后 Python 与 CMD 再次自然退出 0。 |

每个窗口出现的上限为 300 秒，每次正常关闭后的进程退出上限为 120 秒。
独立 observer 的总上限为 1800 秒、`post_verify` 后退出上限为 120 秒、诊断栈延迟为 15 秒。
这是一条新入口门禁的明确边界，不改变 PR121 或既有安装/升级门禁的时限。
只有外部 observer 的真实进程退出证据、四个生命周期标记和内部三场景结果同时通过，
才能记录此入口工程门禁通过。出现诊断栈本身不能替代失败条件或成功条件。

Windows 的启动字节锁在第一进程存活时不能当作普通可读文件去扫描。
重复启动前后的只读数据比较明确排除该单个锁文件；首个进程关闭后再读取并保留它的原件。
不忽略其他未知文件、损坏位置收据或产品材料变化。

## 原始证据与失败

每个场景保留 CMD/Python 进程身份、窗口句柄/标题/边界、真实桌面区域截图、原始 stdout/stderr、
实际退出码和关闭时序。截图是 Windows 桌面的真实像素，不能代替进程或状态证明。
完整载体的前后清单、位置收据、关闭后的数据文件与独立 observer 证据一起保留。
数据原件最多 512 个文件、单文件 4 MiB、总计 16 MiB；截图限制宽高各 4096、单张 PNG 16 MiB。

失败输出不覆盖、不自动清空。清理首先请求正常关闭已证明归属的窗口；只有已绑定并仍持有
句柄的自有进程才能在失败清理中被强制结束，且该情况永远不能算正常退出或门禁通过。
清理异常同时保留，不能遮盖原错误。系统进程快照中的其他进程信息不写入证据。

Linux 的被动材料校验、源码检查与明确的非 Windows 拒绝用例均只属于准备工作。
在真实 Windows 运行、收取原件和独立复核完成前，本文件不登记任何入口通过结果。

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
