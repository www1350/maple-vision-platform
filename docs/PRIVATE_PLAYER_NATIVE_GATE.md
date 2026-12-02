# 私有运行时与离线应用安装候选

此增量将明确的私有 Python/Tk 基座、固定离线依赖材料和现有版本管理器接起来。工程门禁使用真正的 Windows 桌面、打包应用、原生管理界面、独立 venv 和受管进程。它不代表最终外层安装器、无预装 Python 的电脑、所有 A/B 组合或用户统一验收已经通过。

完整 v8 的 22 章、D01—D10 和既有用户验收计划保持不变。工程脚本只创建自有合成练习与未执行的验收草稿；全部真实用户用例仍为 `not_run`，`ready_for_user_acceptance=false`。用户不需要运行本候选的中间命令或提供中间验收。

## 明确复用的运行时材料

`engineering/private-player-runtime-reuse-v1.json` 固定复用已经完成原件核验的运行时组件：

| 身份 | 固定值 |
|---|---|
| 仓库 | `www1350/maple-vision-platform` |
| 原始组件运行 | `46675718297`，attempt 1 |
| 原始源码 head | `95b8707f44f0a3ef0751cbf5fc7719ae79f19a1f` |
| 原始源码 tree | `38363893b63e23ad7d0ba6c9ee028c0b4ada2049` |
| 官方 artifact | `15502914063`，38,778,546 B |
| 官方 ZIP SHA-256 | `67596f69dbc880909ffa45fa0dbaae80e8a46e8b6605fbc50a3d37681a9fba98` |
| 内层 runtime ZIP SHA-256 | `883f17c6e3a32c762eec41c11e8a1ac698a312cd3a1b7d33c876a3b0678f1cfa` |
| 原 manifest SHA-256 | `cd6d6d2c2497e0ea81496ac71efc516a21a7c3a85a4daa84f7f152635987e5f4` |

原运行的实际记录见 [GitHub Actions](https://github.com/www1350/maple-vision-platform/actions/runs/46675718297)。它证明相应源码的 hosted Windows 运行时组件；本增量显式复用这些材料，并另行验证应用源码及安装行为，不把原组件运行写成当前应用源码的测试结果。

准备器 `scripts/prepare_private_player_runtime.py` 只读取这一个被锁定的工件，核对外层 ZIP、五份指定材料、内外一致的 manifest，以及全部 5,518 个 runtime payload 文件。所有目录必须新建，原输入不覆盖，错误和部分输出保留。GitHub Authorization 仅用于仓库 API 请求，不转发给存储重定向。准备器不会执行运行时，也不会把解包成功写成应用安装成功。

原 producer 有两份 JSON 值相同、原始字节不同的材料锁。manifest 绑定构建时 checkout 工程文件的原始字节；工件中的 `material-lock.json` 则是 producer 另行输出的排序紧凑 JSON，不能拿它替代原输入。

| 材料 | 大小 | SHA-256 |
|---|---:|---|
| 原 manifest 绑定的 checkout source-lock | 3,350 B | `7ecc2e1e0e103e920098ef4e56f5e395ba5490e070045d2c495a4d6eaab61709` |
| 原工件 `material-lock.json` | 2,704 B | `b5feb7d1e0dcca01423a283966e7289fe8505a1fd1c7dcfaddd5f9643353c265` |

工作流显式将实际 checkout 的 `engineering/private-python-runtime-v1.json` 作为 `--runtime-source-lock` 传入。准备器要求实际读取的大小、SHA-256 和原字节 Git-style blob `11358f9f4af1bbfe1dfdec17c3c1faf6c9f832fc` 同时符合原 build-report/manifest 和复用锁；来源仓库 blob `20c717c658fa969ef257e24c104e50af858c3100` 是独立字段，不能与工作区原字节 blob 混用。通过后才将实际输入原样复制为 `component-materials/runtime-source-lock.json`，并保留原工件的 `material-lock.json`。准备器不会转换换行或重新序列化来满足摘要；实际输入不匹配就失败。原工件没有归档 raw source-lock，本次复制是新的、符合原 producer 字节身份的明确 checkout 输入，不能声称找回了旧工件中的原文件。

安装 driver 只接受准备目录下的固定 runtime、manifest 和两份材料锁路径。它重新核对原字节大小、摘要、Git-style blob、来源记录及原 canonical member，再把新独立 source-lock 交给原来的严格 `bind_runtime_materials`；该校验器保持不变。校验器返回的 manifest/source 摘要也必须等于预先批准的身份，避免读取期间替换成另一组自洽材料。工程 driver 复用准备器的有界、无链接、路径/句柄稳定性读取器；包含退出观察器在内的六份 checkout 外 driver 原字节均纳入前后绑定，导入后恢复原 `sys.path`。安装结束再次读取原复用锁、准备报告和全部材料，不能用此时的新值刷新最初基准。

工作流启动解释器时同样从已知准备目录推导固定路径，不能先执行准备报告指定的解释器，再等 Python driver 检查路径。准备报告中的原组件身份必须与批准复用锁逐字段、逐类型一致；最终安装报告从批准锁输出组件身份，不能复制未经核对的来源声明。

运行时直接解包到含中文和空格的最终实验路径。后续 venv 从此处创建，整个实验期间不再移动基座、不移动已建 venv，也不重写 `pyvenv.cfg` 来接纳其他 base 的环境。

## 材料获取与安装分别记录

`scripts/collect_player_wheelhouse.py` 在明确的 Windows x64 CPython 3.12.16 基座中使用随包 pip 25.0.1 解析原包的精确 pin 和 `workbench` extra。解析采用 `--dry-run --ignore-installed --only-binary=:all:`，保存原始 report 和日志，不安装应用或依赖。

pip 的 [installation report](https://pip.pypa.io/en/stable/reference/installation-report/) 是获取计划，本身不是最终锁文件。因此采集器只按 report 中的 `files.pythonhosted.org` 完整文件 URL 和 SHA-256 下载，再记录实际字节数，并交给独立材料模块核验全部 wheel、RECORD、Windows tags、版本、markers、extras 和传递闭包，生成安装使用的哈希要求锁。来源 URL 是材料来源记录，不是发布者签名。

同一原包的本地 `file:` URL 使用与固定 pip 相同的 `normpath/abspath` 和 `urljoin/pathname2url` 规则，避免将 Windows 小写盘符错误地视为另一个包。非本地原包、错误摘要、源码包、直接 URL 依赖、其他源站、错误解析器或其他目标环境均拒绝。

进入应用安装后只使用完整核验的本地 wheelhouse。所有 pip 调用显式采用 UTF-8、隔离配置和固定目录，依赖安装含 `--no-index --require-hashes --only-binary=:all:`；没有失败后的联网补齐。`PIP_CONFIG_FILE` 指向 `os.devnull`，因为 [pip 配置文档](https://pip.pypa.io/en/stable/topics/configuration/) 明确将其定义为关闭配置文件加载，而单独 `--isolated` 不等于关闭全部 global/site 配置。固定 pip 版本的实际配置反例另有保留。

这证明的是明确的离线安装路径。运行机器在前面的材料获取阶段使用网络，不能据此声称整台机器从始至终断网。

## 实际 Windows 门禁

工作流 `.github/workflows/private-player-installation.yml` 在 `feature/private-player-installation-*` 分支上执行，可手动触发同一门禁。退出观察增量将其 job 上限设为 120 分钟：原 observer 业务窗口仍为 70 分钟，原生步骤共 75 分钟，`always()` 证据上传另限 15 分钟，剩余 30 分钟用于前置和 post 步骤。[运行 46715318860](https://github.com/www1350/maple-vision-platform/actions/runs/46715318860) 已见前置耗时 2 分 51 秒，据此还余 27 分 09 秒；该运行的实际安装失败保持失败，预算不修改业务等待或修复其安装故障。预算不是对任意慢速前置、外部取消、上传或成功的保证。普通全量 CI 继续独立运行，完整层级预算见 [DRIVER_EXIT_OBSERVATION.md](DRIVER_EXIT_OBSERVATION.md)。

1. 在单独的 build host 中用固定构建工具生成 wheel，完成已有的真实安装 smoke 和 Windows first-use，然后由原打包器生成精确 B 包。没有省略打包器原有的 Windows wheel 与源码身份要求。
2. 将指定运行时材料准备到稳定路径，把工程 driver 复制到 checkout 外。实际管理器 helper 全部来自完整核验后的 B ZIP。
3. 绑定原 runtime manifest、实际全部文件、当前管理器解释器、prefix/base prefix、实际 Python core DLL 和隔离参数。材料获取前后再次核对 runtime 全部文件。
4. 使用原生版本管理界面选择原 B ZIP，显示计划并确认。管理界面的响应性、token/revision、原包身份及原有 Popen/私有管道约束保持原合同。
5. 在已安装 release 的实际 venv 中启动独立受管进程，创建真正的 Tk 窗口，执行 NumPy 矩阵运算、Pillow 像素操作和 pydantic 验证。先按原严格规则核对 stdlib/Tk 来源，再核对实际加载的三类 `.pyd`、所有 DLL 路径和完整已安装 distribution 集合。工程 driver 导入结束后恢复原 `sys.path`，不得把工程目录加入应用搜索路径。
6. 从管理界面明确启动应用，运行自有合成练习，保存真实 HTTP 返回的任务和未执行验收草稿，等待正常自有退出。关闭并重开管理器后不恢复旧计划、不自动开服务；再次明确启动后读取相同记录。
7. 从界面移除受管应用环境，确认原基座不变、数据保留。重开后使用同一原始 B ZIP 安装到新的 release 目录，再核对原生依赖、既有任务与数据，正常停止并再次重开。
8. 最后重新核对原 B ZIP、依赖材料、工程 driver 和完整 runtime；保存实际事件、数据库一致备份、安装与卸载记录、正常退出收据和原生截图。

管理器基座只需要标准库与 Tk，Pillow 属于 release 的应用依赖。验证脚本因此使用 Windows GDI 和标准库保存截图，不能为了截图向共享基座装入应用包。

## 失败与证据

首个实际 Windows 执行 [46689413951](https://github.com/www1350/maple-vision-platform/actions/runs/46689413951) 使用冻结源码 `c9d32e90946b1ab9257a8eb0a81ce47deee4a5a1`、tree `7999896a6258a49d59bdd84f0c128d35b815236f`。应用 wheel smoke 和打包通过，但运行时准备器在读取材料时以 `input identity changed before reading` 失败，后续实际私有应用安装步骤跳过。原工件 `15510434274`（964,534 B，SHA-256 `6d32b60082e028b206130de263be5da79ad97d3ffa332559166f28e94fa1c225`）及失败收据保留，不能回写为成功。

准备器和依赖材料读取器原先把路径与句柄的 `st_ctime_ns` 直接比较。CPython 的 [Windows 时间语义问题](https://github.com/python/cpython/issues/157671) 说明路径 stat 的该字段可能仍是创建时间，而 fstat 是元数据变更时间。修正将跨接口的文件身份比较与各接口自身的稳定性检查分开：设备、文件身份、类型/权限、链接数、长度、mtime 及可用 birthtime 仍须一致；读取前后路径自身及持有句柄自身的完整指纹均保留 ctime 检查。没有删除变更检测，也没有放宽原批准 SHA、链接/reparse 或大小限制。原实现的时间语义反例先失败后修复，真实重写文件和各类中途变更反例另行记录。当前修正仍须由新冻结源的实际 Windows 运行验证；旧运行不因此获得安装资格。

独立审阅还从两个固定版本的官方源码确认另一个差异：[path stat](https://github.com/python/cpython/blob/v3.12.10/Modules/posixmodule.c) 会为文件名以 `.exe/.bat/.cmd/.com` 结尾的普通文件合成 `0111` 执行位，[fd stat](https://github.com/python/cpython/blob/v3.12.10/Python/fileutils.c) 则只使用文件属性。对应 C 文件与固定 3.12.16 源码的 Git blob 完全相同。只修 ctime 的候选仍会拒绝 `python.exe` 的强制读回，因此保留阻断收据并继续修正：仅在 Windows、上述明确后缀及完整合成执行位这一情形，跨接口比较先去除路径视图的合成位；文件类型、真实读写权限和其他身份仍严格比较。同一路径或句柄前后的完整 mode/ctime 不归一化，其他平台、其他后缀及反向/部分执行位差异不接受。确定性本地 API 反例与真实 Windows 测试分别记录。

第二次实际 Windows 执行 [46698087501](https://github.com/www1350/maple-vision-platform/actions/runs/46698087501) 使用冻结源码 `313e529eccd96d489c5bf2a433085ed846b97fc7`、tree `c48aeef6d79dd7e306671096b5d5bca2346648c3`。修复后的准备阶段成功核验并保留全部 5,518 个 runtime 文件 / 95,211,402 B；随后应用 `preflight` 在 `Frozen runtime manifest does not bind the actual material-lock bytes` 处失败。入口误传的是原工件 2,704 B 的 canonical member，严格校验正确拒绝了它，尚未进入依赖获取和应用安装。官方工件 `15513554788`（1,540,278 B，SHA-256 `ab3861de1491bf42953ff0fd33580569186737155d5d7e0923e712b816248375`）及原失败报告保留。显式 raw source-lock 交接修复须在新冻结源码上另行验证，不能回写旧执行或用本地 authored 反例代替 Windows 成果。

第三次实际 Windows 执行 [46707056857](https://github.com/www1350/maple-vision-platform/actions/runs/46707056857) 使用源码 `d0a0f22cccaf63b4e84bcb4821ee5cf63941973e`、tree `d128b801a5928307896d568cf2af5a1b3aeda50e`。准备器成功从新的实际 checkout 读取并复制原样 3,350 B source-lock，严格 runtime 材料绑定通过；获取依赖前后全部 5,518 个 runtime 文件保持原字节。随后材料闭包校验以 `unsupported core metadata version` 失败：实际下载的 16 个依赖中有六个使用 core metadata 2.5，旧 helper 只支持到 2.4。应用安装仍未开始。官方工件 `15519371968`（50,188,423 B，SHA-256 `4a47ec6f80b9bd0a0de8122efa1492ac4cc71d443eed9b7bf64a36984b128f46`）和全部原材料、失败报告保留。

后继依赖解析增加有界的 2.5 字段与明确的导入名称冲突检查，具体合同见 [PRIVATE_PLAYER_DEPENDENCIES.md](PRIVATE_PLAYER_DEPENDENCIES.md)。它用该次实际原 B、原锁、固定 pip parser 和全部 16 个原始 wheel 完成只读材料闭包复核，原输入前后摘要不变；没有导入或安装待安装 wheel。这个复核仅关闭格式解析反例，真实 Windows 安装仍须由新的冻结源码另行执行。

同一前驱 `313e529` 的完整 Windows CI [46698103988](https://github.com/www1350/maple-vision-platform/actions/runs/46698103988) 保留实际结果：5,289 passed、71 skipped、1 failed。唯一失败是准备器的反斜杠 ZIP 路径反例。固定 CPython [3.12.10](https://github.com/python/cpython/blob/v3.12.10/Lib/zipfile/__init__.py) 与 [3.12.16](https://github.com/python/cpython/blob/2c2462afc5d978d31f3d073001fc202d269917ff/Lib/zipfile/__init__.py) 的 `ZipInfo` 在创建和读取时都会按宿主分隔符转换名称，并截断 NUL；旧 fixture 因而没有在 Windows 写入预期的反斜杠原名，原校验器仅看规范化后的 `filename` 也不足以拒绝这种输入。新 fixture 明确保存两个 ZIP header 中的原名，并先断言真实 `orig_filename`；准备器同时要求原名与 `filename` 完全一致，保留其余路径、类型、配额及批准材料检查。真实 ZIP 读取的两种分隔符视图与 NUL 反例在修复前产生四项实际失败，另保留合法嵌套及中文路径的正例；这是本地边界验证，不等于 Windows 门禁通过。

退出诊断候选 `a85666586101129d3f30807e1bc8a33c142137e3`、tree `c64e0d3e4d872cc0fe4b06d81975c7cf34290971` 的实际私有 [运行 46729652813](https://github.com/www1350/maple-vision-platform/actions/runs/46729652813) 仍失败。900.031 秒业务截止和 60 秒清理截止的两份真实快照均记录 `maple-manager_0` 正在完整运行时文件复核；调用位置从 `_once` 的 probe 前复核推进到 probe 后复核，不能解释为同一调用永久死锁。日志中的 pip 依赖／应用安装及 `pip check` 已结束，但管理事件尚无 `installation_verified`，本次不能借用其他运行的安装资格。`main_returning` 声明退出码 1、引用失败报告；随后原始线程栈显示主线程在 `concurrent.futures.thread._python_exit` 等待该 worker。外层在 post-verify 后 120 秒仍未见实际退出，才终止自己持有的 driver：`terminate_requested=true`、`normal_exit_observed=false`。最后 held exit code 1 不是正常退出证明。原快照、栈、报告、清理失败和外层失败分别保留。

据真实快照定位到的 `_read`，另做了当前 Linux CPython 3.12.16 的独立内存分配反例：原代码对小文件也调用 `stream.read(policy_limit + 1)`。同一 27 B 内容的实际 tracemalloc 峰值如下；这是本地分配测量，不是 Windows 耗时或根因比例测量。

| 读取器 | 该调用原策略上限 | 原实现峰值 | 按已核文件大小读取后的峰值 |
|---|---:|---:|---:|
| 依赖／私有 runtime 材料 | 128 MiB | 134,224,562 B | 7,239 B |
| 版本与工作区存储 | 256 MiB | 268,441,618 B | 6,431 B |
| 程序拥有权记录 | 16 MiB | 16,787,519 B | 1,062,283 B |

三处修正仅将读取请求改成已核验的文件大小加一；程序记录使用既有完整 `_entry` 的大小，其前后摘要仍保留。原策略上限、普通文件／链接／重解析点要求、路径与句柄身份、读取前后稳定性、精确长度和调用方批准摘要全部保持，各次 `revalidate()` 也全部保持。额外一个字节用于发现超过已核大小的增长；没有用文件大小或 mtime 缓存替代实际内容读取。程序记录原有 1 MiB 分块摘要解释了其仍约 1 MiB 的峰值。

三份低峰值反例在原实现分别实际失败；相同专项中的真实增长、截断、同大小重写、句柄关闭后的同内容替换、空文件、精确边界及超额拒绝原本通过，修复后继续通过。三处生产修复的首轮本地广泛专项为 284 passed、6 个需要真实 Windows 的 skipped。独立复核随后发现新测试的 2 MiB 峰值上限没有容纳原 Windows 摘要器同时持有的 1 MiB ctypes buffer 与 `buffer.raw` 生成的 1 MiB bytes；本地真实 ctypes 重叠反例测得 2,100,821 B。最终作者测试因此采用 4 MiB 上限，仍明显低于三份原失败的 16／128／256 MiB 分配；没有改变任何文件策略上限、生产摘要缓冲或既有测试。最终这 24 项专项另行重跑，原 284／6 结果保留其原测试身份。

这些本地结果不证明新 Windows 安装通过，也不证明旧完整原生门禁的全部耗时原因；旧失败原样保留。原 900／60／45 秒业务期限、退出观察、数据保护和最终用户准入均不因这项分配修正改变。

每个阶段都保留实际失败，成功字段只在全部实际流程与证据收集完成后写入。受管子进程的失败清理放在 `finally` 中，保存失败收据本身出错也必须释放本次持有的 Popen；它不能被记为正常业务退出。

工件包含原始 wheel smoke、精确 B 包、组件复用锁、此次 checkout 的原始 source-lock、其独立原字节复制件、准备收据、完整运行时 manifest、原 canonical material-lock、实际获取的 wheel/锁/report、管理记录、原生依赖 ready/exit 和界面图片。运行时组件完整原 ZIP 由明确的外部工件身份引用，不复制为新源码的运行时构建成果。包含 venv 的 `temporary` 目录不上传；必要的管理事件、程序所有权与卸载收据已由现有保留器复制到正式证据目录。

业务流程结果在 `private-installation-report.json`。工作流另由独立标准库观察器持有实际 driver 的 `Popen`，保留原业务报告及 stdout/stderr，并要求本次 main-returning 报告摘要、真实退出码 0 和有界管道收尾同时成立，才写出外层 `driver-exit.json` 的 `passed=true`。两份结果和实际工作流结论须分别核对；业务报告已经成功而 driver 超时，外层仍失败。具体记录、日志配额及失败清理边界见 [DRIVER_EXIT_OBSERVATION.md](DRIVER_EXIT_OBSERVATION.md)。

观察器启用时，原 900 秒业务等待和 60 秒失败清理截止仍 busy 会另留最多四份有界线程位置快照。它们不占四个主生命周期阶段，不读取 locals、环境、源代码行或产品状态锁；记录实际 elapsed、原期限和 busy 类型，写入失败也保留原超时。busy 不是应用 Popen 或 ready 状态证明，这些诊断不改变安装判据，也不预先解释实际失败原因。

这些结果仍只涉及本文件定义的工程候选；`clean_machine_verified`、`full_a_b_matrix_verified`、`outer_installer_verified` 和 `ready_for_user_acceptance` 保持 false。最终外层安装入口、共享运行时卸载责任、旧系统 base 的明确迁移和没有预装 Python/Tk 的 Windows 实测仍需后续工程结果。
