# Windows 首次离线安装工程候选

安装后激活和真实快捷方式重开合同见[已安装档案验证](INSTALLED_PROFILE_ACTIVATION.md)。现行材料锁接收已通过 Windows 入口验证的 76abfa2 载体，内置应用为 429f6e4。新的外层 EXE 与中文向导须逐级取得自己的原件和结果；此提交中的向导接收器仍固定历史 f3edd6a 原 EXE。下文各轮原件、失败和结果保留为历史记录；“当前”“本轮”指各记录所属轮次。
## 429f6e4 应用对应的 76abfa2 原载体

应用 429f6e4 的完整工程资格已在 [PR #153](https://github.com/www1350/maple-vision-platform/pull/153) 闭合并合并为 `174d944af8c819fd278f2fec2da8941c61ad8238`。本材料锁只接收 [76abfa2 的 Windows 载体入口 run 48464612013](https://github.com/www1350/maple-vision-platform/actions/runs/48464612013) 的原工件 `16362797083`：98,732,006 字节，SHA-256 `fb3e9e870e61f94ca4a1868532436fea75a0e2c7a22a78845de81d3dc5696ac1`。

从这份真实 Windows 原件取得的载体 ZIP 为 101,884,750 字节，SHA-256 `c36b91607572c319d03fc4d49b11a9e6d3906dbbb83671f1c45d56232159b7fd`。完整 5,582 个成员展开 164,410,354 字节；内层 manifest 为 1,157,652 字节，SHA-256 `b1bdbac49b122f76a2836038b31eb9cfba95c996c6d0010464ef402a73578482`。应用原件及其 23 项材料、95b8707 私有运行时的 5 项输入与实际展开内容分别核对，运行时原始 3,350 字节 CRLF source lock 保持不变。

八个实际 CMD 场景通过：首开、重复打开拒绝、正常重开、两个登记数据库各自缺失或为空时拒绝，以及原档案还原后重开。三次正常打开的 CMD 和私有 Python 均自然退出 0；五次拒绝均保留实际非零退出 1。外部持有驱动 PID 4400 在 144.609 秒后自然退出 0，无 kill 或 terminate，`unknown_descendants=true` 继续保留。

三张正常窗口原图都完整显示首用提示和两行载体页脚。首开及还原后的外框为 `[44,11,1024,728]`，正常重开的外框为 `[26,11,1006,728]`；三者均在该机 `[0,0,1024,728]` 工作区内，DPI 为 96，原 PNG 均为 980×717。五个拒绝对话框的中文原因与实际场景相符。此结果只覆盖该 runner 的显示环境。

关闭后的完整档案为 6 个文件、26,377 字节；保留的两份完整副本、正常重开及还原后的清单一致。四个数据库缺失/为空反例均保留操作前后原字节。持有 owner SQLite 独占事务时存在 512 字节 journal，关闭后该 journal 消失，因此没有把运行中清单与关闭后清单直接等同；未上传 journal 原字节的部分保持原驱动断言范围。初版被动审计错误假设嵌套脚本均为 LF，以及运行中/关闭后清单应完全相同，两次失败均保留，修正表示与生命周期假设后完成原件核对；产品与 Windows 原件未被重跑或修改。

这个提交更新准确材料锁及说明，由独立外层工作流构建新的 EXE，并验证冲突拒绝、完整安装字节、Unicode 开始菜单链接、首开及正常重开。完成后向导接收器再固定那一份原 EXE，验证中文按钮、已安装档案激活与原快捷方式重开。当前候选不包含后来独立研发的 6a86b68 停止增量，也不借用历史 EXE/向导结果。实际玩家 UA01–UA15 仍为 `not_run`，`ready_for_user_acceptance=false`。


## c177678 应用原件的外层安装通过与向导接收

[f3edd6a 的外层 Windows run 48396665071](https://github.com/www1350/maple-vision-platform/actions/runs/48396665071) 已通过原生安装、真实开始菜单首开及正常重开。原工件 `16332776325` 为 100,084,357 字节，SHA-256 为 `d817ad39a25f994a6a4a1dfda8d52918bdfcebc8013e7b3991175c35761406d6`；其中原 `MapleVision-Offline-Setup.exe` 为 99,815,091 字节，SHA-256 为 `6e4810eb0a5c790dd8ee475a6fb8708dd5460f097bab36d823432e35bb7b76d7`。它装入下节的原 cb319da 载体 ZIP，应用仍为 c177678，运行时仍为 95b8707。

该轮两次真实 Shell 打开分别持有并核对系统 CMD、私有 Python 及其管理器窗口；两组进程均正常退出 0。两次正常关闭后的五个数据文件、档案与登记数据库保持原字节一致。原始管理器截图均完整显示首用下一步提示、操作详情入口及两行载体页脚；实际外框 `[44,11,1024,728]`、客户区 `[52,42,1016,720]` 位于该机的 `[0,0,1024,728]` 工作区内，DPI 为 96，截图前后几何一致。两项场景的最早截图已在工作区内，后续绘制资格观察器请求的是同一矩形；其抬起／位置调用仍保留为实际执行事实。

本次只把向导接收器的来源和 EXE 身份更新为上述原件，不重新构建 EXE，也不改变 627 字节的载体材料锁（SHA-256 `15b3591cdb1ab9249d85f831456b536c24a1bca1faea52eafcd213334db79f21`）。接收器仍核对 GitHub 成功运行、原工件及其摘要、构建与实际安装收据，然后写出完全相同的 EXE。中文欢迎页、完成页和按钮操作，以及同一已安装档案的显式激活和真实快捷方式重开，由后继向导工作流单独生成结果。

下面 61add7d 的监视器类型冲突及其失败原 EXE 保留；本次通过不回填旧运行。既有 c8 应用的向导／激活通过也不能替代此次验证。hosted Windows、干净 Windows 与玩家现场各有独立范围；`ready_for_user_acceptance=false`，UA01–UA15 的实际玩家状态仍为 `not_run`。

## c177678 应用对应的载体材料

外层安装器接收 [cb319da 的 Windows 载体入口 run 48390678853](https://github.com/www1350/maple-vision-platform/actions/runs/48390678853) 的原工件 `16329920516`，共 98,599,895 字节，归档 SHA-256 为 `e4257f47f00318b04d2fc3d017b1b134182e956839418079d54ca50597665375`。原载体 ZIP 为 101,756,868 字节，SHA-256 为 `044555c358f688c02d628ca88046bf8c8e1f0bb9496749458c3703ed677d58ac`；内层 manifest SHA-256 为 `5b7265d23bdce3b60f9e9873cccc3131e15732647c60f5af410a64f647ca4fee`。原载体包含 5,582 个文件，展开 164,273,036 字节，装入已固定的 c177678 应用与依赖，运行时仍为 95b8707。

该工件的首开、重复打开、正常重开、两种登记数据库分别缺失或为空，以及还原原档案后重开，共八个实际 CMD 场景通过；每项均保留持有的 CMD 与私有 Python 的实际退出记录。驱动程序自然退出 0，没有 kill 或 terminate。外部进程观察器仍记录 `unknown_descendants=true`，不能扩大解释为机器上所有后代均已枚举。原档案备份、还原和比对保持字节一致。

三次正常打开的原始截图均完整显示首用下一步提示及两行载体页脚。其原生外框为 `[44,11,1024,728]`，客户区为 `[52,42,1016,720]`，实际工作区为 `[0,0,1024,728]`，DPI 为 96，截图前后坐标一致。这个结果仅覆盖该 runner 的实际窗口环境，其他 DPI、干净 Windows 和玩家现场仍须各自验证。

[此前 091ec73 的载体入口 run 48387896209](https://github.com/www1350/maple-vision-platform/actions/runs/48387896209) 在首次截图时报 `owned window changed during screenshot` 而失败；原件和缺少截图后坐标的事实继续保留，不能据此补写其最终位置。cb319da 只改了观察器：在原等待时限内，确认所属窗口响应、原生框稳定并位于实际工作区后再截图，继续严格核对截图前后坐标；没有移动、重绘或改变被测窗口。两轮载体 ZIP 字节相同，新的入口通过结果不回填旧运行，也不代表新 EXE 已通过。

本轮只固定经核验的原始材料。新的外层 EXE 需要重新构建、实际静默安装、验证原开始菜单链接与正常重开；随后向导接收器才可固定该 EXE 的原件，另行验证中文向导及已安装档案激活。之前的 c8ae8ea EXE 与向导原件继续保留，不能用来替代本轮结果。`ready_for_user_acceptance=false`，原验收计划及 UA01–UA15 的实际玩家执行状态不变。

### 首次外层运行的观察器类型冲突

[61add7d 的外层 run 48394130432](https://github.com/www1350/maple-vision-platform/actions/runs/48394130432) 完成了四种已有内容的冲突拒绝、静默首次安装、原始 Unicode Shell 链接检查和再次安装拒绝。开始菜单实际打开所属 CMD 与私有 Python 后，入口就绪记录显示窗口已从 `[44,51,1024,768]` 稳定至 `[44,11,1024,728]`。随后绘制观察器在第一张截图前报 `ctypes.ArgumentError`：其构造器给共享 `GetMonitorInfoW` 函数重设了另一同名 `MonitorInfo` 结构的指针类型，导致入口观察器自己的结构无法通过参数类型检查。该轮没有产生管理器 PNG；两项所属进程在失败清理时均正常退出 0，没有 terminate。第二次开始菜单重开、独立 Shell 作业及后续激活没有取得通过结果。

该失败的原工件 `16330137936` 为 99,814,864 字节，SHA-256 为 `a1cf38e64fdec74d3371d10971dcda89470c7aa46bae673fd9e80737a3e80a34`；其中原 EXE 为 99,815,091 字节，SHA-256 为 `eb704eebf7ca732e005774e46dd1c89b8ca263bd1d98e131888733d8d78f15f7`。原安装收据与失败现场保留；编译成功不作为外层安装通过。

后继修订让绘制观察器从同一个原生几何读取器取得工作区，不再改写共享的监视器指针原型，也不改成无类型指针。独立回归用实际 ctypes 函数指针转换复现旧错误，并检查构造绘制观察器前后原生几何结果一致，以及窗口所属进程变化仍被拒绝。应用、运行时和批准载体原件不变，新的外层 Windows 结果需重新取得。绘制资格沿用原有的所属窗口抬起／位置调整；它与入口就绪阶段记录的默认位置证据分开解释。

## 首次安装合同与历史材料

D01 的首次安装程序是中文、当前用户权限的 `MapleVision-Offline-Setup.exe`。程序包含启动所需的私有载体，安装时无需联网，也无需调用系统 Python、pip 或 PowerShell。PowerShell 和 Python 仅由开发方用于构建后的独立核对。安装成功后从开始菜单的“Maple Vision 离线预览”进入已安装的载体。

| 项目 | 此候选的合同 |
| --- | --- |
| 安装材料 | [Windows 入口 run 46870187699 的原始工件 15598412836](https://github.com/www1350/maple-vision-platform/actions/runs/46870187699/artifacts/15598412836)为 98,436,146 字节，归档 SHA-256 为 `b021339f497cb31a8e63b54921bf439fd355309e7ac7efa5b054b51eebd25d5e`。其中原载体 ZIP 为 101,548,916 字节，SHA-256 为 `ef7f610996334ae2b28328e23a034c66cdabf1744fbb3f00a15d1aee1f04be6c`；载体内 manifest SHA-256 为 `3e4937a99842fe338cf90c7bcb837418e77dd74852a3171ef4514b9c3c51fb1f`。载体源为 f08b828，内置应用 B 对应 d054605，复用运行时仍为 95b8707。 |
| 程序固定位置 | 当前用户本地应用目录下的 `MapleVision-Offline-Preview`。开始菜单目录和本地应用目录须位于同一本地固定盘，祖先目录必须是普通目录。 |
| 数据 | 沿用载体在首次显式启动时建立的位置和所有权合同。安装器发现此 manifest 已有数据目录时拒绝首次安装。业务数据不写入安装器暂存目录。 |
| 已有程序或快捷方式 | 停止，保留原内容。重复运行此首次安装包得到中文提示和非零退出码。 |
| 中断或并发 | 在独占新建的随机目录中逐个创建文件，以持有的 Windows 句柄比对源文件和目标文件的 SHA-256，并核对每层目录。释放子项句柄后，以仍持有的目录句柄执行同卷、禁止替换的改名。在最终位置再次核对整个载体，随后才通过已持有的文件句柄发布开始菜单快捷方式。错误保留原件及暂存现场。如果程序已发布而快捷方式未能创建，可直接双击安装目录的“打开 Maple Vision.cmd”。不自动删除、覆盖或移动已发布的数据。 |
| 验证范围 | 本地可验证构建和完整包体。Windows 工作流另测实际安装程序的静默执行、文件和快捷方式解析。工程安装通过仍须与正常玩家首次安装、向导操作、签名分发、干净 Windows、升级及卸载分开登记。 |

开发机准备 NSIS 3 和 Go 1.26.9 后，使用批准来源的原 ZIP 构建：

```sh
python scripts/build_private_carrier_installer.py --carrier-zip /path/to/MapleVision-Private-Preview.zip --output /path/to/new-build
```

构建器先核对原载体 ZIP 身份与界限，再从独占文件还原 5,582 项、164,044,306 字节，并调用原载体验证器核对材料清单和完整 B 包。Go 只用标准库编译 x64 Windows 安装辅助程序。NSIS 把辅助程序和原 ZIP 纳入中文向导，再次核对原 ZIP 和材料。目标机无需 Go。输出有 EXE、构建清单、编译日志及独立构建目录。构建器只接受新的输出目录。

[原生开发方流程](../.github/workflows/private-outer-installer.yml) 在 hosted Windows 2022 中以当前账号实际执行 EXE，先运行 Win32 目录句柄与禁止替换的回归，再为已有程序、已有快捷方式、已有数据以及数据父目录被文件占用各建立一个专用反例。首次成功后逐文件复核完整载体，读取真实 Windows Shell 快捷方式目标、工作目录及参数，再次运行安装器并重新核对全部文件。流程逐次写出实际退出码、耗时、最终材料 SHA 和所验证范围。失败时保留已有日志和构建物。该 runner 预装开发工具；当前候选未经 Authenticode 签名。此安装器固定当前批准的载体，后续合并的程序维护或资料页面功能需要取得相应的新包验证后才能重新固定版本。

所有真实玩家用例仍按现有验收记录登记，`ready_for_user_acceptance=false`。本候选供开发方复验。

当前材料已通过该次 Windows 载体的全部八项实际 CMD 入口场景：首开、重复打开拒绝、正常重开、四项登记数据库缺失／为空的拒绝，以及原档案还原后重开。每项的 CMD 与私有 Python 均正常退出，无 kill／terminate；外部持有进程的观察器也自然退出 0。[本次载体入口作业](https://github.com/www1350/maple-vision-platform/actions/runs/46870187699/job/143422006818)

本轮向导接收器固定 [outer run 46872737555 的原始工件 15599328901](https://github.com/www1350/maple-vision-platform/actions/runs/46872737555/artifacts/15599328901)，安装器源码为 `c08d98a`。GitHub 工件归档为 99,895,777 字节，SHA-256 为 `f7f548f8bf267539ed1ce87f29aa306c7ac4cf879b43cd6131234cdd64219fe7`；其中原 `MapleVision-Offline-Setup.exe` 为 99,606,350 字节，SHA-256 为 `09e2bd9b30f2615b2afb56a21b1703e7c51008c256e83bc8361b7ed1ddb62ece`。该 EXE 仍装入上表的 f08b828 载体、d054605 应用和 95b8707 运行时。

这份原 EXE 已完成实际静默首次安装、已有内容冲突拒绝和两次真实开始菜单打开。两次 CMD 与私有 Python 均自然退出 0，未 terminate；关闭后的五个数据文件共 26,279 字节，位置绑定、完整档案和两个数据库的原字节保持一致。[本次 Windows 安装与复开记录](https://github.com/www1350/maple-vision-platform/actions/runs/46872737555)

本次只更新原件接收绑定，不重新构建 EXE；载体材料锁、应用和运行时身份保持不变。中文向导的实际欢迎页、完成页、按钮及安装后启动仍待本轮专用工作流验证。下文旧 EXE 的历史向导结果不作为本轮中文向导的通过凭证。

## 开始菜单链接复验

[首次 Windows run 46832180232](https://github.com/www1350/maple-vision-platform/actions/runs/46832180232/job/143291730147) 的四项冲突按预期退出 2，实际首次安装进程退出 0，用时 13.696 秒。独立 Shell 目标／工作目录／参数断言失败，原记录没有保存三个实际字段，不能将失败归因到其中某一个。[原始工件](https://github.com/www1350/maple-vision-platform/actions/runs/46832180232/artifacts/15580024723)。

修订后该次实验先发布并复核真实程序目录，再向 Windows Shell 提交已存在的中文 CMD 路径和工作目录，通过 IPersistStream 在内存中取得快捷方式原字节。程序写入新文件并复读，随后才发布到开始菜单。专项用例调用独立的 WScript.Shell 读取实际生成的链接；完整安装门禁在断言前记录目标、工作目录、参数和快捷方式原件。

[独立历史复验](https://github.com/www1350/maple-vision-platform/actions/runs/46833060721/artifacts/15581371188) 中 WScript 的目标和工作目录均为空。原始 1,258 字节链接自身包含 Unicode 工作目录和 CMD 路径，在新的真实文件上生成链接后，WScript 专项也返回了空字段。两种读数分别保存。后继验证使用 Windows Shell 的宽字符接口读取原位置的真正文件：`IPersistFile.Load`、`IShellLinkW.GetPath`、`GetWorkingDirectory`、`GetArguments`。要求目标和工作目录分别绑定正确的现有对象，参数为空。另用同一份原始字节比较 WScript 在中文路径与纯 ASCII 临时路径的读数，并在独立的自制 CMD 上实际打开快捷方式，核对正常退出和在预期工作目录生成的标记。

[原 EXE 的 Unicode Shell 实测](https://github.com/www1350/maple-vision-platform/actions/runs/46833739572/artifacts/15581706009) 正确读出了真实的中文 CMD、工作目录和空参数，两个现有对象均核对通过。同一份链接移到全 ASCII 临时文件名后，WScript 可读工作目录，但目标显示为 `?? Maple Vision.cmd`。故工程候选沿用原 NSIS 产生快捷方式的方法，移除针对错误读数引入的自写序列化代码。最终工作流另以 ShellExecuteExW 从开始菜单的真实文件启动，要求返回的系统 CMD 进程、其私有 Python 子进程和中文管理窗口逐级核对。仅向该窗口请求正常关闭，复核两个程序的实际退出码、位置绑定收据以及首次打开前后的链接原字节。

## 集成应用与载体更新

[此前安装候选的真实 Windows 启动](https://github.com/www1350/maple-vision-platform/actions/runs/46834403329/job/143299154916) 和[历史原件的独立启动](https://github.com/www1350/maple-vision-platform/actions/runs/46834403329/job/143299154393) 均通过。f28f4a6 当时固定的是 [786c5a1 的 Windows 载体](https://github.com/www1350/maple-vision-platform/actions/runs/46837310639/job/143308867406)。该载体装入已通过 [Windows 专用离线验证的 fa101fb 应用 B](https://github.com/www1350/maple-vision-platform/actions/runs/46832616591/job/143293175546)，同时在已有位置的登记库或操作日志丢失、为空时保全现场。载体 ZIP 为 101,505,776 字节、5,582 个文件，展开 164,000,432 字节。安装器用该原 ZIP 重新构建。历史快捷方式观察仍保留各自的原始材料身份。

首次正常关闭后，开发方保留已绑定位置、状态目录完整文件清单及两个实际数据库的 SHA-256、结构和初始记录。再次运行首次安装 EXE 应被拒绝。随后从同一开始菜单快捷方式再次打开并正常关闭，逐项比较第一次和第二次的已关闭状态，保留两次独立的窗口截图及进程退出记录。

## 中文安装向导实测

首版[独立向导验证流程](../.github/workflows/private-outer-wizard.yml)从[当时已通过静默首次安装及两次开始菜单启动的工件](https://github.com/www1350/maple-vision-platform/actions/runs/46839241811/artifacts/15584745110)中取同一个 EXE，SHA-256 为 `28e9c6fcf31c0107f0634ae6e0b018ec3866e026175339a8c4f4b5b9c6615ca6`。在另一台 hosted Windows 的空产品配置中正常打开 EXE，记录持有的安装进程、欢迎页和完成页上的中文文字、可操作按钮及原始窗口截图。验证程序只激活该进程所属对话框中的主按钮。安装器正常退出后，从新建的中文开始菜单项实际打开管理器，复核安装文件、窗口、位置、数据库及正常退出。开发方的向导实测与干净 Windows 实测、玩家现场操作各有独立记录。

[首轮真实向导的 Windows 记录](https://github.com/www1350/maple-vision-platform/actions/runs/46841122375/job/143321704674) 显示，安装器在 13.297 秒内正常退出，随后从开始菜单打开的管理器和 CMD 也均正常退出。欢迎页控件文字已读到，但首张截图的标题和正文仍是白底。后续观测逐次保存真实桌面截图，要求欢迎页和完成页的实际标题、正文字框在截图中都已有深色字形，再激活该页主按钮。前一轮原始截图和控件读数继续保留。[原始向导工件](https://github.com/www1350/maple-vision-platform/actions/runs/46841122375/artifacts/15585001431)

同一 EXE 在 [Windows 向导复验](https://github.com/www1350/maple-vision-platform/actions/runs/46842123802/job/143325111848) 中再次通过。欢迎页首帧仍为空，第二帧的实际标题／正文字框分别含 1,681／3,934 个深色像素；完成页分别为 1,464／1,340 个。原图可读到中文说明和“安装”“完成”按钮。安装器正常退出用时 13.219 秒，之后开始菜单打开的管理器及 CMD 均正常退出。管理器截图为界面刚出现时的早期画面，完整首用指南需要另取绘制完成的全部界面。干净 Windows 与玩家验收仍未执行。[向导原图、控件记录和启动证据](https://github.com/www1350/maple-vision-platform/actions/runs/46842123802/artifacts/15585530019)

## 重新固定经验证的安装材料

外层安装器的现行材料记录在 [material-v1.json](../scripts/private_outer_installer/engine/material-v1.json)。应用 B 或载体变化后，先取得对应提交的 Windows 载体工件和入口验证记录。从该工件确认原 ZIP、内层 manifest 的 SHA-256、ZIP 字节数、文件数与展开字节数，并核对 GitHub 的仓库、工作流 run、源提交、工件 ID、名称、大小和归档摘要。将对应的来源及载体身份一起更新到该 JSON。上述历史结果仍指向当时执行的原件。

工作流按锁中的 ID 读取 GitHub 工件元数据，核对后下载该工件，将材料锁的 SHA-256 交给构建器。构建器验证原 ZIP、展开内容及 manifest，再将同一份锁的原字节嵌入安装辅助程序。最终 EXE 携带原 ZIP 和已编译的辅助程序，安装机无需另行提供材料锁。构建记录保留批准来源、材料锁和生成物的 SHA-256；Windows 工作流另存实际取得的工件元数据和原生安装结果。

### e9abe0a 载体的正常向导复验

本轮向导只接收提交 `1fb5b5b` 的原安装器。其 Windows 静默安装用时 15.976 秒，两次开始菜单启动均正常退出。两次早期截图均未画出所测文字，随后各有连续两帧完整显示八个中文字形，窗口范围内的遮挡数为零。该机保留的五个数据文件共 26,277 字节，两次正常关闭后的收据一致。[Windows 作业](https://github.com/www1350/maple-vision-platform/actions/runs/46848308369/job/143346165611)

向导工作流先核对 GitHub 的仓库、成功作业所属运行、提交、工件编号和原压缩包摘要，再读取其中出自同一固定载体的 EXE 和静默复开收据。工件 15586514966 为 99,865,838 字节，SHA-256 为 `019110a3f4d74d1ac453554faa1ac0fea87058e3341691f2fa09fb08e47805af`。EXE 为 99,566,983 字节，SHA-256 为 `26acc40fbcad522df4926b69d2ad2b70b02c03e7ac739a769352acaa8f973688`。正常向导的欢迎页、完成页、实际按钮和安装后开始菜单打开结果由该次独立 Windows 作业记录。[固定安装器及静默验证原件](https://github.com/www1350/maple-vision-platform/actions/runs/46848308369/artifacts/15586514966)

上述 EXE 在独立 Windows 作业中打开了中文向导。欢迎页首帧尚未绘出文字，随后核对了欢迎和完成两页的标题与正文，实际点击「安装」和「完成」。安装器在 17.297 秒后正常退出。通过开始菜单打开管理器后，两张连续截图都显示八个预期中文字形，CMD 和私有 Python 进程均正常退出。该 EXE 内的应用是 `e9abe0a`。后来加入的节拍器与 BOSS 分线计时有各自的应用候选和测试记录。[中文向导作业](https://github.com/www1350/maple-vision-platform/actions/runs/46850083968/job/143352235495) · [截图、进程收据与输入来源](https://github.com/www1350/maple-vision-platform/actions/runs/46850083968/artifacts/15589310275) · [玩家工具](https://github.com/www1350/maple-vision-platform/pull/133)
