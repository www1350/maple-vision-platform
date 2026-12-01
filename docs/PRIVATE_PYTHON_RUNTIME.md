# 私有 Windows Python/Tk 运行时前置验证

这个独立工程增量验证 D01 的一个前提：能否把完整 Python/Tk 放在产品自己的目录中，移到含中文和空格的新路径后，仍独立创建界面和虚拟环境，并保持现有版本管理器的进程归属合同。它不是最终安装器，不改变已有 A/B 包、应用版本、安装登记或用户验收状态。

## 固定材料和构建

[材料锁](../engineering/private-python-runtime-v1.json)固定官方 CPython 3.12.16 的 commit/tree，以及其 Windows 构建使用的七份官方源代码或二进制依赖的 commit/tree。构建从这些准确对象检出，不按浮动分支或标签取材料。每份实际输入另保存逐文件 SHA-256、Git blob 和大小；实际 MSBuild、C/C++ 编译器、链接器、Windows SDK 与运行库记录路径、版本和摘要。

Windows x64 Release 使用官方 [PCbuild/build.bat](https://github.com/python/cpython/blob/2c2462afc5d978d31f3d073001fc202d269917ff/PCbuild/build.bat)，显式 `BuildForRelease=true`。这是必要条件：[官方 _tkinter 项目](https://github.com/python/cpython/blob/2c2462afc5d978d31f3d073001fc202d269917ff/PCbuild/_tkinter.vcxproj)在其他构建中可以嵌入绝对 Tcl 构建路径。七个 external 目录在构建前已按锁核对；没有重新执行其浮动标签下载。

首轮准确源码 `e984b909f1c3f922716ca9453dc74c3fc2f432f7` 的 [Windows 运行 46635328954](https://github.com/www1350/maple-vision-platform/actions/runs/46635328954)已完成编译，实际编译命令返回 0、140.609 秒、0 warning/0 error；随后的原字节核对在 `Include/internal/pycore_ast.h` 拒绝继续。官方构建日志同时记录重新生成该文件、`pycore_ast_state.h` 和 `Python-ast.c`。本轮没有进入 layout、迁移或原生探针，也没有产生 runtime ZIP；原失败 artifact 及其 SHA-256 `79f43ab8ab678466b5aaeb1aac8cfb4252bca0f7814e9692aeaf32c618df48e5` 保留。该工件没有生成后源文件原字节，不能把首轮差异直接断言为换行变化。

第二轮准确源码 `fe360e7d3964fc6bd4f4e0461d36fb0cc2ca44c9` 的 [Windows 运行 46639736260](https://github.com/www1350/maple-vision-platform/actions/runs/46639736260)编译命令同样返回 0，耗时 131.593 秒。新的来源检查完成全部 4,732 项，4,722 项原字节相同，10 项变化；已列入范围的三个 AST 输出获准，其余七项被准确拒绝。此轮保留了全部变化项的原 Git blob、编译前收据、实际编译后字节及有界 diff；独立被动复读确认这十项均仅为 LF→CRLF，所有内容与摘要相符，未执行工件代码。失败 artifact SHA-256 为 `4eb2a7d0f1ad44b0e25fbbbd91c874234ff4ba8fed0b4e8a2b5efbc979fc9ea1`；原失败不改写。此轮仍未进入后置 external 检查、layout、迁移或原生探针，没有产生 runtime ZIP；这也不能补证首轮缺失的编译后字节。

第三轮准确源码 `c5c7cf35cd32cb4666ec6e8273ceb90ee2437b8a` 的 [Windows 运行 46642550156](https://github.com/www1350/maple-vision-platform/actions/runs/46642550156)通过了源码和 external 核对；编译返回 0、111.187 秒，layout 返回 0、12.172 秒。运行时探针执行 7.953 秒后失败：`base/child.log` 和 `failure-events.json` 记录 `AttributeError: module 'zlib' has no attribute '__file__'`。探针前后的完整运行时清单相同；没有通过 base ready、原生文件选择框、venv 或缺失依赖负例资格。原失败 artifact SHA-256 `885a947d0c044820bcecd5bfd5dfea80f195840826095bdce5de8b92f338e42d` 保留。这次在探针前已冻结完整候选 ZIP，38,881,554 字节、SHA-256 `e545ff8c7e068812b0d9434da8cab1eb09ea46db71b465c263917a8c0b1976d4`；生成 ZIP 不代表它已通过资格验证。

后置检查只允许下表十个精确路径发生严格 CRLF/LF 转换，归一化后的完整字节必须同时匹配原 Git blob 与已核验的编译前工作字节。所有生成规则来自同一锁定 commit 的 [PCbuild/regen.targets](https://github.com/python/cpython/blob/2c2462afc5d978d31f3d073001fc202d269917ff/PCbuild/regen.targets)。

| 官方生成步骤 | 精确输出路径 | 生成器与输入依据 |
| --- | --- | --- |
| `_RegenAST_H` | `Include/internal/pycore_ast.h`、`Include/internal/pycore_ast_state.h`、`Python/Python-ast.c` | [Parser/asdl_c.py](https://github.com/python/cpython/blob/2c2462afc5d978d31f3d073001fc202d269917ff/Parser/asdl_c.py)，读取 `Parser/Python.asdl` 并使用 `Parser/asdl.py`。 |
| `_RegenOpcodes` | `Include/opcode.h`、`Include/internal/pycore_opcode.h`、`Include/internal/pycore_intrinsics.h`、`Python/opcode_targets.h` | [generate_opcode_h.py](https://github.com/python/cpython/blob/2c2462afc5d978d31f3d073001fc202d269917ff/Tools/build/generate_opcode_h.py) 与 [makeopcodetargets.py](https://github.com/python/cpython/blob/2c2462afc5d978d31f3d073001fc202d269917ff/Python/makeopcodetargets.py)，读取 `Lib/opcode.py`。`pycore_intrinsics.h` 虽不在 `_OpcodeOutputs` 项中，但明确出现在官方 Exec 参数及生成器写入目标中。 |
| `_RegenSbom` | `Misc/externals.spdx.json`、`Misc/sbom.spdx.json` | [generate_sbom.py](https://github.com/python/cpython/blob/2c2462afc5d978d31f3d073001fc202d269917ff/Tools/build/generate_sbom.py)，读取原 SPDX 材料、`PCbuild/get_externals.bat` 与固定的受管源文件集合；这里只允许换行变化，不允许版本、校验和或其他 JSON 内容变化。 |
| `_RegenTestFrozenmain` | `Programs/test_frozenmain.h` | [freeze_test_frozenmain.py](https://github.com/python/cpython/blob/2c2462afc5d978d31f3d073001fc202d269917ff/Programs/freeze_test_frozenmain.py)，读取 `Programs/test_frozenmain.py`；官方目标同时依赖 opcode 输出。 |

实际编译字节与原输入分别绑定；生成器、规则文件、ASDL/opcode 等输入、其他源码和七份 external 材料继续按原身份及字节核对。其他官方生成文件也不会自动获得豁免。任何语义或其他空白变化、未知文件变化、缺失、链接或超限仍须拒绝；必须先保存实际差异再判断，不能通过忽略生成文件放行。

使用新编译解释器运行官方 [PC/layout](https://github.com/python/cpython/tree/2c2462afc5d978d31f3d073001fc202d269917ff/PC/layout)，包含稳定 ABI、pip、Tcl/Tk、venv/ensurepip 及可重定位的预编译缓存。采用普通 `Lib`、`DLLs` 目录，不使用不含完整 Tk/pip 的 embedded 包。所有 staging 目录必须新建；清理继承的 Python/Tcl/Tk 变量，防止 layout 偷用构建机的 Tcl 或已有 site-packages。官方许可材料缺失直接失败，不能接受上游的 warning 继续生成候选。

运行时生成后移动到中文、空格路径；原 source、build 和 layout 临时目录改名保留，原路径不再可用。随后只通过候选的绝对 `python.exe` 执行实际验证。完整运行时文件清单在验证前后必须相同；ensurepip 的子进程不会自动继承 `-B`，所以采用官方预编译布局，并对任何新增缓存或文件变化报错。

## 文件模块与内建模块来源

锁定 CPython 的 [PC/config.c](https://github.com/python/cpython/blob/2c2462afc5d978d31f3d073001fc202d269917ff/PC/config.c) 在 `_Py_HAVE_ZLIB` 下登记内建 `zlib`；[pythoncore.vcxproj](https://github.com/python/cpython/blob/2c2462afc5d978d31f3d073001fc202d269917ff/PCbuild/pythoncore.vcxproj) 为包含 external 的构建定义该宏，将 `Modules/zlibmodule.c` 和 zlib C 源直接编入 Python 核心 DLL。[python.props](https://github.com/python/cpython/blob/2c2462afc5d978d31f3d073001fc202d269917ff/PCbuild/python.props) 选择 `zlib-1.3.1`；准确锁定依赖的 [zlib.h](https://github.com/python/cpython-source-deps/blob/4dc98e1909830e2bdc2a9cc2236e3c5d5037335b/zlib.h) 定义版本 `1.3.1`。[zlibmodule.c](https://github.com/python/cpython/blob/2c2462afc5d978d31f3d073001fc202d269917ff/Modules/zlibmodule.c) 分别从该头文件和 `zlibVersion()` 暴露编译版本与运行版本。

探针因此保留其余 16 个模块的实际 `__file__` 映射，另外只为 `zlib` 记录内建来源。它必须出现在实际 `sys.builtin_module_names` 中，`_imp.is_builtin("zlib")` 必须返回整数 1，模块与 spec 名称必须一致，两个 loader 都必须是实际 `BuiltinImporter`，origin 为 `built-in`，`has_location` 为 false 且没有 `__file__`。编译及运行版本都必须为 `1.3.1`。其他缺少文件位置的模块仍拒绝；不把 DLL 路径伪造为模块的 `__file__`。

内建记录另列实际加载的唯一 `python312.dll` 路径、大小与 SHA-256。父进程把它与完整运行时清单和探针前已冻结的 `runtime-manifest.json` 对照；清单中的其他文件也必须逐项匹配实际字节摘要。构建器显式传入 `--runtime-manifest` 与 `--materials-lock`，包外探针收据绑定两个文件的原字节摘要、固定 CPython/zlib commit/tree，以及 manifest 已有的原输入、实际编译输入、来源和工具链材料摘要。外部核心 DLL、缺失核心 DLL、伪内建属性、错误版本或材料不匹配都不能通过。此修复不能回写第三轮的实际失败；下一次实际 Windows 运行仍须通过完整门禁。

## 实际门禁

- 候选版本、64 位架构、实际解释器和 base prefix 一致；标准库、扩展模块、Python/Tcl/Tk DLL 与 Tcl 脚本的实际来源属于候选目录。Windows 系统 DLL 单独识别，不能把另一份 Python/Tk 当成系统资源。
- 真正创建 Tk 窗口，进行事件处理，打开并取消原生文件选择框；不以 `import tkinter` 代替界面运行。ready 与对话框取消后各记录一次完整来源，父进程两次使用相同规则核验；不能漏掉打开对话框后才加载的外部 DLL。
- 使用新建 venv、随包 ensurepip 和明确关闭索引的 pip 操作，记录真实来源；不从当前用户、系统 Python 或网络补依赖。
- 沿用现有管理器 `owned_python_launch`，实测 venv 服务的 ready PID 等于持有的 Popen PID，prefix 属于这个 venv，base 属于私有运行时，最终正常退出。这里只验证运行时机制，不能冒称完整应用安装流程。
- 在候选的独立测试副本中分别移除必须的 Tk DLL、Tcl 数据，真实启动应失败；不得回落到 runner 的安装目录。原候选不被修改。
- 保存失败、完整输入和输出摘要、日志、原生收据、运行时 ZIP 与包外验证结果。最终源码和实际 run 身份保存在对应分支/PR 中，不能用先前源码结果替代。

## 保留的后续工作

这个门禁运行于预装 Python 的 hosted Windows runner；即使清理环境变量和 PATH，也不能把它叫做干净电脑安装验收。后续仍需最终外层安装入口、固定依赖的离线 wheelhouse、真实 A/B 完整原 ZIP 绑定、共享运行时所有权及卸载、旧系统 Python 管理安装的兼容状态和明确迁移、无预装 Python/Tk 的干净 Windows 实测。

现有版本管理器只接受与当前管理器实际 base 相符的 venv。切换为私有 base 后，原系统 base 的环境不能靠改写 `pyvenv.cfg`、复制 venv 或放宽 same-file 校验继续启动；需独立的兼容性状态与同代码新环境/正常数据快照恢复流程。

完整 v8 22 章、D01—D10 与用户统一验收计划不变。全部实际用户用例保持 `not_run`，`ready_for_user_acceptance=false`；用户不参与这个工程候选的中间测试。
