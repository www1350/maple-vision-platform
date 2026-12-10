# 固定位置的离线私有运行时载体

本增量把完整原应用 ZIP、匹配的离线依赖和已批准私有运行时组装成一个可复核的外层工程候选，并新增中文双击入口。它属于 D01 的材料交付与统一入口部分；最终自动安装器、干净 Windows、完整 D10 和完整 v8 仍需各自的实际证据。用户当前不需要安装此候选或参加中间测试，所有实际用户用例继续为 `not_run`，`ready_for_user_acceptance=false`。

应用管理器、运行时拥有权、离线依赖和 Tk 界面仍使用完整原 B 中的既有模块，没有为此载体修改原应用、旧 A/B ZIP、原运行时、用户计划或关闭的研究。组件合同分别见 [PRIVATE_PLAYER_INSTALLATION.md](PRIVATE_PLAYER_INSTALLATION.md)、[PRIVATE_PLAYER_DEPENDENCIES.md](PRIVATE_PLAYER_DEPENDENCIES.md) 和 [PRIVATE_PYTHON_RUNTIME.md](PRIVATE_PYTHON_RUNTIME.md)。已有组件的 Windows 成功不能自动转为新外层入口成功。

## 1. 明确的材料输入

`scripts/build_private_player_carrier.py` 是标准库工程构建器。所有输入已经在本地；它没有下载、在线补依赖、安装应用、执行 Windows Python 或导入应用 wheel 的路径。现有材料层会在构建主机运行固定 pip wheel 中的元数据解析器，按明确的 Windows CPython 3.12.16 目标检查依赖闭包；它不会把 Linux 解释器伪装成 Windows，也不会调用或替换实际 `_check_host` 来获得资格。

| 输入 | 必需约束 |
|---|---|
| `--application-zip`、`--application-sha256` | 完整原 B ZIP 与调用方预先批准的 SHA-256；原字节复制到载体，不能重打包替代原件。 |
| `--application-manifest-sha256` | ZIP 内原 manifest 的独立批准摘要。全部成员的原名、CRC、长度及摘要都核对之后，才允许使用其完整 payload。 |
| `--wheelhouse`、`--wheelhouse-manifest-sha256` | 已闭合的完整来源目录与原 `wheelhouse.json` 摘要；固定 parser、全部 wheel、原材料锁和哈希 requirements 必须齐全。 |
| `--runtime-artifact` | 批准复用锁指定的实际原 artifact ZIP；不会自动重新编译运行时。 |
| `--runtime-reuse-lock`、`--runtime-reuse-lock-sha256` | 调用方明确批准的复用锁字节，固定原 producer、artifact、五份材料和 source-lock 身份。 |
| `--runtime-source-lock` | 原 manifest 所绑定的明确 raw source-lock 输入；大小、SHA-256、Git blob 与原 producer 记录一致。 |
| `--output` | 不存在的新目录，与所有输入分离；已存在或失败输出不复用、不续写、不删除。 |

当前材料锁绑定 B 0.16.0、应用源码 `429f6e426f651c7d81c44e0dc27a79dccfa4e237` / tree `aec671155af092cc587cb29b3ad741d84897680d`。原 B ZIP SHA-256 为 `72ce77e21f0a7320ef3745a61b99a61993e766d0be772685d3b6e4852b7f0bc5`，原 B manifest 为 `2574007de8fd1f0eb1e299ec66eb6854138f8f80d635aa67e77af3ae7cd0f5c4`；匹配 wheelhouse manifest 为 `445e68758968e46aac6184c9a8284f1deb68a6b23730331c5bb38c5dcea7512e`。完整原件来源、23 项逐项核验和历史应用身份见 [PRIVATE_CARRIER_MATERIALS.md](PRIVATE_CARRIER_MATERIALS.md)；构建时以同 checkout 的 `engineering/private-carrier-materials-v1.json` 为明确输入合同。运行时复用锁保留 producer `95b8707f44f0a3ef0751cbf5fc7719ae79f19a1f` / run `46675718297`；原 manifest 为 `cd6d6d2c2497e0ea81496ac71efc516a21a7c3a85a4daa84f7f152635987e5f4`，完整 inventory 是 5,518 文件 / 95,211,402 B。构建器仍要求调用方实际传入这些批准身份，不因候选自报 `passed` 而接受其他字节。载体提交不会改变内置应用的源码身份，既有版本的原生入口结果也不自动成为本轮候选的通过凭证。

原 raw source-lock 与工件 canonical `material-lock.json` 均保留。raw source-lock 的来源是本次 consumer 的明确 checkout 输入，其字节符合原 producer 身份；不能写成从原 producer artifact 找回了该 raw 文件。原工件并没有收录它。交接规则沿用 [PRIVATE_PLAYER_NATIVE_GATE.md](PRIVATE_PLAYER_NATIVE_GATE.md)。

## 2. 外层输出与字节闭合

成功输出包括 `MapleVision-Private-Preview/`、同名 `.zip` 和外部 `build-report.json`。准备过程的自有目录与失败残留保留。载体目录固定包含以下部分：

| 相对路径 | 内容与责任 |
|---|---|
| `打开 Maple Vision.cmd` | 中文双击入口，仅选择当前载体 `runtime/python.exe`；没有 `py`、PATH Python 或网络后备。 |
| `launch.py` | 新标准库启动层，原始源码字节纳入清单。 |
| `carrier-manifest.json` | 整个不可变载体文件的大小、SHA-256、Git blob、目录、数量及总字节；另绑定六类核心材料身份。 |
| `materials/application.zip` | 完整原 B ZIP，原字节保留。 |
| `application/` | 原 B 的全部 payload 与原 manifest，包含真实完整 manager 模块；不能只拣几个脚本代替。 |
| `wheelhouse/` | 与原 B 精确匹配的完整离线材料源。 |
| `runtime/` | 原批准完整私有 Python 3.12.16 / Tk / pip / venv；未创建任何应用 venv。 |
| `materials/runtime/` | 原 runtime ZIP、manifest、build/probe 记录、canonical 锁、实际 raw source-lock 复制件和批准复用锁。 |
| `说明.txt` | 中文工程范围、固定位置要求、数据位置和失败保全说明。 |

构建器只在任何 venv 创建之前，将刚准备的 runtime 移到载体内固定的 `runtime/`。最终材料清单同时与调用方最初批准的各摘要、原 runtime 逐文件清单以及完整原 B ZIP 交叉核对；不能由组装期间的新扫描值替换批准基准。输入与使用的工程工具记录实际原字节摘要、Git blob 和路径 stat，构建末再次读取并核对。原输入不修改。

ZIP 只使用普通文件成员，不带链接、目录成员、加密或未经支持的压缩方法。路径必须是 NFC、无控制字符的可移植相对路径；拒绝父目录跳转、反斜杠、NUL 截断、保留名、尾空格／点、大小写别名以及隐含目录别名。除声明目录外，额外空目录也拒绝。普通文件必须单链接；每次读取都比较实际路径与持有句柄的身份，以及各自读取前后的完整状态。Windows 路径 stat 与 fd stat 的 ctime／四种文件后缀合成执行位差异遵守此前修复的窄合同，不放宽同一 API 前后变更检查。读取请求使用已核长度加一，策略上限不作为每个小文件的分配大小。

独立 v1 审阅保留了四项实际失败：ZIP 首次读取之后、建立身份基准之前的真实替换被漏掉；`.` 及两种 Windows 上标数字设备名被路径层误接受。后继先建立读取前后稳定的字节／路径基准，要求待验证 ZIP 的实际原字节同时等于该基准，最后仍核对同一原基准；不会将更晚的扫描值补成新基准。路径层明确要求至少一个路径段，并按 [Microsoft 的文件命名合同](https://learn.microsoft.com/en-us/windows/win32/fileio/naming-a-file) 拒绝 COM／LPT 后的上标 `¹²³` 及其扩展名；同类 [控制台对象](https://learn.microsoft.com/en-us/windows/console/console-handles) `CONIN$`／`CONOUT$` 和 `CON .txt` 形式也明确拒绝，按当前 CPython Windows 路径规则去除 basename 末尾空格后比较精确保留名。v1 源码、被动组装、作者通过结果和独立失败原件均保留，不能把 v1 写成可发布候选。

默认界限是 18,000 文件、单文件 256 MiB、材料总量 768 MiB、清单 JSON 8 MiB；原 runtime 准备器和 wheelhouse 模块还保留各自更窄的限制。构建完必须从真实外层 ZIP 逐成员读到 EOF，验证 CRC、完整成员集合、长度、SHA-256 和 Git blob，然后再次核对载体及输入。只有这一完整被动流程结束，`build-report.json.passed` 才为 true。

CMD 由最终 manifest SHA 确定性生成，并将该摘要作为唯一参数传入启动层。manifest 不收录自身或 CMD 的摘要，避免自引用；启动层仍逐字节核对整个 CMD 固定框架及参数，不能借此排除任意其他入口文件。外部发布 ZIP 的批准身份绑定这一整组字节。

## 3. 启动、目录与真实服务生命周期

双击入口执行的 Python 命令固定为同包绝对路径下的 `runtime/python.exe -I -B -X utf8 launch.py --manifest-sha256 …`。路径来自 CMD 自身目录，工作目录变化不会改选解释器或包。CMD 先清除 Python/Tcl/Tk 注入变量并将 PATH 限定到 Windows 系统目录；启动层随后只保留既有私有门禁使用的 OS／用户目录白名单。隔离、禁写 bytecode 和 UTF-8 必须由实际命令行开启，不能把环境变量当成已生效的隔离 flags。

入口先给中文等待说明。任何失败有中文错误窗口与 stderr，CMD 保留失败窗口及真实非零退出。缺材、改材、额外文件／目录、链接／重解析点、硬链接、解释器不符和位置绑定异常都停止，不寻找系统 Python 或联网修补。

在执行 B 的任何 helper 之前，启动层核对完整载体、原 B ZIP 的原字节身份及所有成员，并确认解出的 `application/` 与全部原成员完全一致。canonical manager 模块只从已经核过的内存 bytes 编译，避免“先核后由 import 重读”窗口；同名预加载模块直接拒绝，CWD/PYTHONPATH 旁路不作为来源。已核模块的导入上下文覆盖整个 service、UI、worker 与正常关闭；结束后才恢复导入状态。

实际初始化使用原 `bind_private_runtime`、`verify_dependency_source`、`PrivateInstallation`、`VersionManager` 和 `VersionManagerWindow`。真实宿主仍必须是同一 private exe/base/prefix/core DLL、Windows x64 CPython 3.12.16，并满足实际隔离 flags。原 runtime、依赖与拥有权的每次完整 revalidate 均保留，不引入大小或 mtime 缓存。

数据根固定为当前用户的 `LOCALAPPDATA/MapleVision/private-carrier-v1/<carrier-manifest-sha256>/manager`；没有 data-root 命令行覆盖。它与整个载体、runtime、wheelhouse 分离，不能接管旧默认 `MapleVision/version-manager` 或旧系统 base 的环境。缺失、相对、父目录跳转、链接或不支持的 LOCALAPPDATA 会在创建状态前拒绝。此候选只支持本地 DOS 盘路径。

同一个 carrier 身份先取得一个实际持有的文件锁；Windows 使用真实字节范围锁，POSIX 作者反例使用真实 flock。锁不记录或接管 PID／端口，不删除旧锁文件，只由当前持有句柄的进程释放。现有 VersionManager 的独立 owner SQLite 锁仍保留，启动层锁不替代产品拥有权。

首次绑定分别在载体根和独立状态根用独占新建写入相同 `carrier-location.json`，绑定 manifest SHA、绝对位置、载体／runtime 目录 identity 和 manager 路径。它是载体唯一明确的可变 metadata 例外，普通业务数据仍全部在外部。后续两份原字节都须存在并完全一致，字段也必须与实际位置严格同型匹配。任一份缺失、损坏、两次写入间中断、复制／移动后换状态根或原位置下替换 runtime 目录都拒绝；不补签、不清空、不重新首次绑定，不重写 `pyvenv.cfg`。普通未启动候选可以在第一次绑定前选择最终目录。

现有窗口仍只自动 refresh。新入口将该窗口的安装包选择按钮配置为“审查内置离线安装”，明确选择本载体内原 B；仍由用户阅读并确认原计划，不要求用户猜 ZIP 在哪里。启动窗口不会自动导入、安装、启动工作台、开浏览器或恢复旧任务。界面另显示本机工程预览与固定位置说明。

后继界面源码将内置安装包作为窗口的明确配置，使按钮和首用说明采用同一条路径：点击“审查内置离线安装”，核对并确认方案，安装完成后再点击“启动工作台”并确认。已有版本正常安装时，重开后的说明直接引导启动；工作台已经运行时，引导打开当前工作台。安装方案和进行中的提示按管理器实际核验的私有离线绑定说明“安装无需联网”，不再将离线安装描述为下载依赖。普通 ZIP 管理入口保持原流程。该界面改动需要重新构建并验证相匹配的应用与载体，不改变既有冻结 EXE 的内容或资格。

实际安装后的重开截图还暴露了小屏幕布局问题：长数据路径和载体范围说明会挤压版本表与方案正文。后继界面将这两个区域放入可纵向滚动的中部，保留其内容高度；当前状态、主操作、进度、错误与详情入口保持固定。首次打开时，固定提示栏直接显示安装、确认与启动的下一步。新方案准备完成后自动滚到方案及确认按钮，取消与正常状态刷新保留滚动位置。窗口仍采用原屏幕内尺寸；这一布局仍需用新构建的真实 Windows 窗口核对可读性及原静态标签合同，不能沿用旧截图证明修复。

后继 [Windows 运行 48373384411](https://github.com/www1350/maple-vision-platform/actions/runs/48373384411) 的截图中，方案正文及确认按钮已能显示，但任务栏仍遮住窗口最底部；该原件没有外框与工作区坐标，不能把具体级联位置当作已测量事实。新的首开定位在窗口首次真正显示时读取同一线程坐标上下文中的实际外框、客户区与所在显示器工作区，包括任务栏偏移和负坐标显示器。原外框能放入时只调整位置；只有外框确实过大才按实际边框开销缩小，并保留至少 840×600 客户区。工作区连最小可读尺寸也容不下时明确报错、禁用业务控件，刷新后仍保留定位诊断与详情；关闭沿用原有明确的正常停止确认，不自动关闭运行中的工作台。定位只执行一次，不增加计时器或线程，未显示即关闭及构造失败也释放尚未触发的显示回调。

实际 Windows Tk 隔离检查先记录并断言产品默认首开的外框、客户区、工作区与固定按钮可见范围，不由测试预先移动窗口；正常首开和载体 `withdraw → deiconify` 均须成立。之后才保留原 964×678 客户区下的表格、方案与滚动确认按钮检查，以及原关闭、重开、后台回收和计时器释放检查。未显示即关闭另核实显示回调与全部引用释放。这些检查在非 Windows 环境跳过；作者几何反例不证明实际 Windows 通过，新构建的原生收据仍是本修复的必要门禁。

正常关闭保留原 `request_close → service.close → worker join → owner-thread dispose`。busy／归属未知继续按原合同拒绝关闭；不以强杀、daemon 化业务线程或 `os._exit` 制造成功。半初始化异常会尝试等候本次已排队 worker 正常结束，再执行原服务关闭；若服务仍不能关闭，清理失败附在原异常上，不覆盖原错误或声称正常退出。最终只有原窗口确实 closed/disposed、worker 不忙并再次核对保留材料后，入口才返回 0。

## 4. 验证与尚未取得的资格

作者测试使用明确标为 authored 的不可执行 runtime 和小型 wheels，实际运行被动 builder／固定元数据 parser、完整 ZIP 复读、真实文件修改／链接、跨进程锁竞争、双位置收据中断、导入旁路与线程关闭反例。Linux 直接运行实际入口必须拒绝不支持的 host，不能 mock 真实 Windows 材料为通过。已有批准材料可以另做一次真实被动组装，其原件身份、返回码及每一成员复读另封作者证据；这一结果仍只是材料组装。

以下字段始终保持 false：`product_qualified`、`clean_machine_verified`、`outer_native_launcher_verified`、`ready_for_user_acceptance`。`passed=true` 仅表示明确被动构建流程结束，不能代表 GUI 已打开、应用安装通过、性能根因已解释或 D01 完成。尚未有本增量的专用原生 Windows 入口结果；后续门禁必须实际覆盖 CMD 到同包 Python、窗口正常关闭／重开、重复启动拒绝和真实 held-process 退出，再按其真实证据报告。

私有 Python 已开始执行后才可能做 Python 层的自检。包内 manifest／launcher 不能独立认证被整体替换的解释器、入口及清单，也不是 OS 代码签名；发布方外部批准的整个 ZIP 身份是本合同的信任起点。最终签名分发、自动复制到稳定产品目录、快捷方式、共享 runtime 卸载责任、旧 base 的明确迁移和无预装 Python/Tk 的干净 Windows 仍未完成，不把工程候选交给用户承担这些开发工作。
