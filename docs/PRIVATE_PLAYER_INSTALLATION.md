# 明确私有运行时的离线应用安装接入

本增量将已批准的私有 Python/Tk 材料和已验证的离线 wheelhouse 接入现有版本管理器。调用方必须显式提供两份绑定；默认管理器继续使用既有安装模式。材料缺失、损坏、目标不符或确认后变化都会失败，没有自动索引访问或系统 Python 回退。

这是可供独立 Windows 工程门禁实际执行的应用接入代码，不是最终普通用户安装器或干净机器资格。它不改变原 A/B ZIP、用户验收计划、关闭的视觉实验和实际用户案例。`ready_for_user_acceptance=false`。专用实际执行入口与资格范围见 [PRIVATE_PLAYER_NATIVE_GATE.md](PRIVATE_PLAYER_NATIVE_GATE.md)；该入口实现存在不代表其 Windows run 已通过。

## 调用接口与固定位置

```python
from manager_dependencies import WindowsCP312Target, verify_dependency_source
from manager_private_installation import PrivateInstallation, bind_private_runtime
from version_manager import VersionManager

runtime = bind_private_runtime(
    final_runtime_root,
    manifest_path=original_external_runtime_manifest,
    expected_manifest_sha256=approved_runtime_manifest_sha256,
)
source = verify_dependency_source(
    wheelhouse_root,
    bundle=complete_application_bundle,
    target=WindowsCP312Target("3.12.16"),
    expected_manifest_sha256=approved_wheelhouse_manifest_sha256,
)
mode = PrivateInstallation(runtime=runtime, dependency_sources=(source,))
service = VersionManager(fresh_manager_root, private_installation=mode)
```

调用这段 API 的管理器进程本身必须由最终位置的私有 `python.exe -I -B -X utf8` 启动。运行时应在创建任何应用 venv 之前放到最终稳定路径。接入层不移动运行时或已创建的 venv，不重写 `pyvenv.cfg`，不收编原系统 Python 安装。最终产品移动、升级或卸载共享 base 需要后续专门的拥有权合同。

`VerifiedPrivateRuntime` 提供 `root`、`python`、`target`、分离的 `binding`、`revalidate()` 和 `current_identity()`。它严格要求 Windows CPython 3.12.16、64 位、隔离/不写字节码/UTF-8 三个实际 flag，并核对当前 `sys.executable`、`sys._base_executable`、prefix/base_prefix 和 Windows 实际加载的 `python312.dll` 都属于批准的同一目录。路径使用普通文件身份比较，不通过宽泛大小写字符串等价接纳别处副本。

原 runtime manifest 的每项文件行是 `{size, sha256, git_blob}`。验证器复算全部真实文件的大小、SHA-256 和 Git blob SHA-1（`blob <size>\0` 加原字节），保持原始 `files_sha256` 序列化合同；不会删除字段或重写原清单来适配。它还检查完整必需组件、固定 ensurepip wheel、额外/缺失文件、目录别名、链接、重解析点和原目录身份。调用方给出的外部 manifest 原字节 SHA 是批准输入；清单中自报成功不是发布方签名或独立本机资格。

一个 `PrivateInstallation` 接受 1—8 个不可变依赖来源，各自按完整原包 manifest 的实际 SHA 选择，目标必须与私有 base 一致。同一个原包出现两个来源拒绝。来源目录、运行时和管理器状态互相分离，外部路径中的 `..` 在任何目录创建前拒绝。

## 新状态目录与确认绑定

私有模式只创建全新管理器根，或打开已绑定到同一私有 base 的根。先做预检，再由 `ManagerStorage` 分配状态；直接调用 `RuntimeController` 也先核对目录分离，随后才能创建目录。`runtime/private-runtime-binding.json` 保留运行时原路径、目录身份、manifest/file-index 摘要及固定目标；默认模式拒绝打开这个根，私有模式也拒绝接管已有 legacy 根。

安装、切换、显式重装和旧数据导入计划绑定私有 base 与精确依赖来源；用户确认之后、`operation_requested` 之前重新核验。即使 UI 中的原包选择没有变，wheelhouse 字节变化也会拒绝旧计划。此确认绑定只保存固定摘要和路径，不把完整 wheel/运行时文件清单塞进管理器 journal。

## 实际安装顺序

1. 验证完整原包、运行时当前身份、所有离线材料与闭包。失败时不创建安装 claim 或 venv。
2. 记录既有程序拥有权 claim，在正式 release 目录执行私有 base 的 `-I -B -X utf8 -m venv --copies`，随后完整复核 base。
3. 进入 `VerifiedDependencySource.installation(...)`：复制原锁与所有 wheel 到该操作全新暂存目录，写准备收据并核验字节。
4. 执行适配器提供的依赖 pip 调用，再以 `--no-index --no-deps --only-binary=:all:` 安装精确应用 wheel，最后执行 `pip check`。每条 Python 命令均显式带 `-I -B -X utf8`；清理继承的 pip/Python/Tcl/Tk 环境，并设 `PIP_CONFIG_FILE=os.devnull`。所有 pip 命令关闭版本检查。
5. 上下文正常退出时核对暂存材料、准备收据、原 wheelhouse 与原包，写实际 input-verification 收据。然后完整复核私有 base。
6. 执行原有真实 installed probe，核对实际包/venv/解释器/runner 身份，写 installation 收据并封存已有程序拥有权库存。
7. 版本管理器继续其既有快照、复制迁移、真实健康启停和 CAS 激活顺序。没有提前把安装命令返回 0 当作工作区可激活。

Windows 的安装命令复用已验证的 base 选择器：以真正 base 创建进程，仅从已验证 venv 路径派生受控 `__PYVENV_LAUNCHER__`，避免 redirector 子 PID 混淆。应用 probe/migrate/serve 仍使用既有持有 `Popen` 句柄、认证管道、精确 PID、包与工作区身份核对；没有引入按端口或任意后代 PID 接管。

失败保留安装尝试、原包、日志和已分配的环境/材料，不自动重放。私有 `manager-install-failure.json` 记录实际安装阶段；只有真实普通 `.venv` 目录仍在时 `failed_environment_retained=true`，目录尚未创建则为 `false`，无法读取该事实则为 `null`。这不是正常停机快照，也不生成激活成功。暂存上下文中的失败另保留其实际材料阶段。

## 包合同与兼容

新构建的应用包包含 `manager_dependencies.py`、`manager_private_installation.py` 及严格的 `private_offline_installation` 可选合同。两份 helper 与合同必须共同存在，schema 必须是真正整数，且 `automatic_network_fallback` 必须为 `false`。缺一项或伪造类型会拒绝。

既有完整 schema-1 包没有这些新 helper/字段时继续按原合同验证。旧包中的标准管理器无需导入私有 helper；新控制器只有显式 opt-in 才加载它。工程准备流程必须拿到完整新包及相匹配的依赖来源，不通过改写原 A ZIP 增加能力。

## 已有开发侧证据与未执行范围

后继原生截图驱动为每份原 PNG 同时保存 `*-geometry.json`，绑定实际 PNG 字节数和 SHA-256，并在抓图前后只读记录本进程窗口的外框、Win32 客户区、Tk 客户区、显示器及工作区。记录不移动或缩放窗口，不混用 DWM 坐标；前后相等只表示这两个采样点稳定。记录文件存在本身不是位置通过：审阅新原件时仍须核对客户区一致、整个外框位于工作区内，以及实际图片的固定操作和说明可读。旧截图没有这些坐标，不为旧原件补造定位结论。

本地专项使用明确 authored、不可执行的 runtime/venv 文件和 wheel；仅伪造进程效果，不放宽实际 `ManagerStorage` 注册、程序 ownership 或确认/CAS 检查。覆盖精确 host/path/flags、原文件/git_blob 改动、根目录隔离、离线安装顺序、缺包和安装中改包、pre-venv 失败事实、新旧包合同、确认后材料变化及失败不激活。它们不是 Windows 安装结果。

保留的原始反例包括：旧材料层的 `..` 词法绕过实际污染 source；旧 pip 命令没有显式 UTF-8 flag；初版 private binder 错误地只接受两个文件行字段，因而拒绝实际已批准 runtime 的 `git_blob` 行；直接 controller 入口先创建目录再检查分离，曾向 authored runtime 写入空目录，现已在创建前拒绝。修复没有重写旧冻结实现或任何原证据。

`git_blob` 问题修复后，在 Linux 被动读取第 6 轮官方 runtime 的全部 5,518 个文件、95,211,402 B，实际大小/SHA-256/Git blob 与原索引完整一致；随后由真实 `_check_host` 在 `os_name` 处拒绝。没有 mock Windows、执行 Windows 工件或把该拒绝写成 native 通过。该检查的原始 helper 快照和包外报告单独保存，后续格式调整不能冒称已经重跑了同一实际材料。

后续独立 Windows 应用门禁必须执行真正 pip/本机扩展装载、严格自有应用启停、关闭重开、维护以及 runtime 前后字节复核。托管 runner 上隐藏 PATH 仍不等于无预装 Python/Tk 的干净机器，完整原 A/B 回退、旧 base 迁移、共享 runtime 最终卸载与普通用户 D01/D10 交付继续保留原资格边界。
