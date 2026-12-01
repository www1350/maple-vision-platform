# 私有应用离线依赖材料与安装适配层

这是私有 Python/Tk 接入真实应用之前的一个独立工程增量。它把完整应用原包的要求、目标平台、固定解析器和已有依赖 wheel 绑定为可复查的闭包，并准备严格离线的 pip 调用。构建与验证不联网、不安装应用，不导入任何待安装 wheel 中的代码。

原 A/B schema-1 ZIP、应用版本、运行时构建器、默认管理器安装模式和用户验收计划保持原样。明确 opt-in 的私有运行时接入另见 [PRIVATE_PLAYER_INSTALLATION.md](PRIVATE_PLAYER_INSTALLATION.md)。材料层本身不替代真实 Windows 应用安装、A→B→A→B、共享运行时卸载或无预装 Python/Tk 的干净 Windows 验收。所有相关输出明确保留 `native_runtime_verified=false`、`clean_machine_verified=false` 或相应的未知范围；`ready_for_user_acceptance=false`。

## 两种材料角色

应用依赖来自完整原包中的 `requirements-player.txt`、`requirements-runtime.txt`、`requirements-workbench.txt` 和实际应用 wheel 的 METADATA。三个要求文件必须全部可达，只接受精确 `package==version` 和固定的内部 `-r` 引用；拒绝索引选项、URL、任意路径、版本冲突和模型/训练包。应用的 `workbench` extra 是此交付范围唯一主动启用的应用 extra。传递依赖自身声明的 extras 按固定点展开，不能默默忽略缺失的 extra 或包。

解析器材料是另一种角色：使用 CPython 3.12.16 官方来源内的原样 `pip-25.0.1-py3-none-any.whl`，大小 1,841,526 B，SHA-256 为 `c46efd13b6aa8279f33f2864459c8ce587ea6a1a59ee20de055868d8f7688f7f`，其中 vendored packaging 为 24.2。它只用于解析标准；不会被加入应用依赖锁、复制到应用安装 wheel 目录或安装为应用依赖。同版本、不同字节的宿主 wheel 也拒绝。测试 fixture 保留完整 wheel 及其原许可证，来源说明在 `tests/fixtures/dependencies/README.md`。

每次完整复核只启动一个有界的 `-I -S -B -X utf8` 解析子进程。子进程再次核对固定 pip 原字节，从内存 ZIP 的精确 packaging 路径加载解析代码，使用独立模块命名空间，不添加宿主 site-packages 或待安装 wheel 到模块路径。元数据批次与输出各限制 8 MiB，执行限制 30 秒。清单同时绑定这段解析适配代码的实际 SHA-256。目标环境由调用方明确给定，不从解析器运行的 Linux/Windows 主机推断。

## 当前支持与拒绝范围

- 目标是一个精确的正式 CPython `3.12.<patch>`、Windows `win_amd64`；固定 marker 环境包含 CPython、`nt`、`win32`、`Windows`、`AMD64`、Python 完整版本与 `3.12`。该目标声明不是实际运行时身份证据。
- 使用固定 packaging 的 PEP 440、508 和 wheel tag 解释。支持相容的 `cp312`、较旧 `abi3`、纯 Python 通用 tags；WHEEL 中展开后的 Tag 集合必须与 wheel 文件名相同，并有真实目标交集。
- wheel METADATA 的 Name、Version、dist-info 和文件名必须一致。精确 pin 保留版本表示区分，不把 `1.0` 自动当成已锁的 `1.0.0`。Requires-Python 必须包含完整目标版本。
- 支持规范化的 Provides-Extra、已声明的依赖 extra、标准 marker 与版本范围。活动依赖必须存在且版本符合全部上游约束；未被根或活动依赖触达的额外 wheel 拒绝。循环依赖只按闭包求值，不执行包。
- 不猜测 Windows release/build。引用 `platform_release` 或 `platform_version` 的要求目前拒绝；未知 marker、URL requirement、任意字符串相等 `===`、未声明 extra 或不支持的格式也拒绝，等待独立明确的合同扩展。
- 只支持 wheel 1.0、core metadata 2.1—2.5。不接受 sdist、执行型 `.pth`、分离 RECORD 签名、链接/重解析点、硬链接文件、重复/大小写别名路径、Windows 保留路径、加密 ZIP 或其他压缩算法。
- 每个 wheel 的 RECORD 必须覆盖全部实际文件，逐成员读取并核大小、CRC 和 SHA-256/384/512；不能只核 METADATA。读取 METADATA/WHEEL/RECORD 和包代码字节不代表执行包代码。
- 输入最多 128 个 wheel、每个 64 MiB、wheel 总压缩字节 256 MiB；整个应用与依赖的已声明展开字节最多 512 MiB。JSON、元数据、成员数量也有独立上限。

### Core metadata 2.5 的声明字段

实际 Windows 候选 [46707056857](https://github.com/www1350/maple-vision-platform/actions/runs/46707056857) 在独立材料闭包检查处拒绝了 `idna==3.20` 的 Metadata 2.5，应用安装尚未开始。原 wheel、失败收据和旧 helper 的真实字节校验反例保留；后继代码不把旧运行改记为成功。

本次依据 [PyPA core metadata](https://packaging.python.org/en/latest/specifications/core-metadata/#import-name-multiple-use) 和 [PEP 794](https://peps.python.org/pep-0794/) 增加 2.5 的 `Import-Name` / `Import-Namespace` 声明校验。名称允许合法标识符组成的 dotted name，以及可选的 `; private`。单份 wheel 中两字段声明同名时拒绝；同一次安装集合（包括应用 wheel）中，声明的独占名称与另一项目独占名称或 namespace 同名也拒绝。不同项目共享 namespace 允许。

这是对明确声明的同名冲突进行检查。名称保持大小写和 Unicode 原值，不由发行项目名、文件路径或 dotted 前缀推断额外名称；同项目的 `Import-Name: spam` 与 `Import-Namespace: spam.bacon` 允许。缺字段保存为 `null`，表示未知；唯一空 `Import-Name` 保存为空列表，表示明确无导入名称。空 namespace、空声明与有名声明混用、重复名称或不支持的修饰符拒绝。这里不执行 wheel 代码，不证明声明的可导入性或所有平台产物的一致性。

已有 2.1—2.4 的清单形态不变；在这些旧格式中提前声明新字段会被明确拒绝。2.5 清单新增 `core_metadata_version`、`import_names`、`import_namespaces`，每个已声明名称保留 `private` 标记。已公布的 2.6 以及其他未支持版本仍拒绝，诊断包含实际 Name、Version 和格式版本。固定 pip/packaging 解析材料、RECORD、批准 SHA、目标 tags、markers 和依赖闭包检查保持原合同。

## 构建输入与输出

`scripts/build_player_wheelhouse.py` 只消费已经取得并锁定的本地 wheel。在线下载、包的发布方身份和原始获取收据由单独的材料收集步骤负责；本脚本不会自动补包、选择另一个版本或访问索引。

输入 lock 是严格 JSON 对象：`schema_version` 为整数 1，`kind` 为 `maple_player_wheel_inputs`，`wheels` 为完整数组。每项恰有 `filename`、真实正整数 `bytes`、64 位小写 `sha256` 和 `source_url`。文件名必须是普通 wheel 名，URL 必须是该文件在 `https://files.pythonhosted.org/packages/…` 下的精确 HTTPS 地址，无凭据、query 或 fragment。这是待独立材料收据支持的来源声明，URL 文本和自报哈希本身不是发布方签名。

wheel 输入目录必须恰好包含该 lock 列出的文件，不允许额外文件或目录。所有输入只读。输出必须是全新、与原包/输入分离的目录；失败保留部分输出，不覆盖旧尝试。构建报告必须位于输出和原输入目录之外，并使用全新文件名。外部路径先拒绝任何 `..` 分量，再逐级拒绝链接/重解析点，不用 `resolve()` 消解风险后继续写入。这里保留了实际复现：`other/../wheels/new` 可绕过仅基于 `Path.absolute()` 的词法分离检查，旧构建与暂存入口因此写入原来源；新入口在创建任何输出前拒绝该路径。

工程调用示例，参数均为研发已准备的本地绝对路径：

```text
python -I -B -X utf8 scripts/build_player_wheelhouse.py
  --bundle <完整已解压原包>
  --wheels <已锁wheel输入目录>
  --input-lock <原始输入lock.json>
  --parser-wheel <固定官方pip原wheel>
  --python-full-version 3.12.16
  --output <不存在的新wheelhouse目录>
  --report <包外全新build-report.json>
```

输出包含 `wheelhouse.json`、原字节 `materials-lock.json`、完整 `requirements-lock.txt`、`wheels/` 和 `parser/`。清单绑定原包 manifest、来源身份、应用 wheel、三个要求文件的原字节、每份 wheel 元数据与完整字节、目标、解析代码、活动/非活动依赖边及完整闭包。要求文件中的注释或换行变化也会改变绑定，不能借“语义一样”复用先前确认。

成功报告只表示材料验证成功；其中 `download_performed=false`、`application_installed=false`、`native_runtime_verified=false`、`clean_machine_verified=false`。失败报告保存实际异常和已分配的输出位置，不伪造已完成的安装阶段。

### Windows 文件身份读取

原 [Windows 应用候选 run 46689413951](https://github.com/www1350/maple-vision-platform/actions/runs/46689413951) 在 runtime 准备器读取材料时失败，原报告保留 `input identity changed before reading`，`runtime_executed=false`、`application_installed=false`。尚未进入应用安装，不能把此 run 写成安装、原生依赖或维护通过。依赖模块的读取器也有相同的跨 API 时间字段比较问题。

[CPython issue 157671](https://github.com/python/cpython/issues/157671) 记录了 Windows 路径 `stat` 的 `ctime` 可能仍是创建时间，而同一文件的 `fstat` 返回元数据 ChangeTime。读取器现在将两种检查分开：路径与持有 fd 的交叉核对严格比较 dev、ino、mode、nlink、size、mtime，并核对双方都有的 birthtime；路径前后及持有 fd 前后则各自继续严格比较 ctime 和其余身份字段。没有去掉同 API 的中途变更检查，也没有放宽链接、重解析点、硬链接、大小限制或批准 SHA。

原 helper 上的作者反例使用同一真实文件、稳定的两套 stat 视图，仅让跨 API ctime 含义不同，已实际失败并留证。修复回归还包含真正改写后关闭的文件读取、同 API ctime 中途变化、birthtime 不一致、打开另一真实 fd 以及句柄关闭后替换路径。Linux 本地反例与 Windows 下一次实际候选结果分开记录；通过这些构造检查不提前关闭原生安装门禁。

进一步核对固定 CPython 3.12.16 源码发现独立的 mode 差异：[posixmodule.c](https://github.com/python/cpython/blob/2c2462afc5d978d31f3d073001fc202d269917ff/Modules/posixmodule.c) 的 `update_st_mode_from_path` 会给 `.exe`、`.bat`、`.cmd`、`.com`（忽略这些后缀的大小写）额外加 `0111`；[fileutils.c](https://github.com/python/cpython/blob/2c2462afc5d978d31f3d073001fc202d269917ff/Python/fileutils.c) 的 fd 路径按文件属性构造普通文件的 `0444/0666`，没有该合成步骤。因此仅修复 ctime 的冻结源 `947133d` 仍会拒绝同一普通 `.exe` 文件；此结论先由明确的作者 API 语义反例验证，不记作已运行 Windows。

交叉核对现在仅在实际 Windows、上述四种后缀、普通文件路径 mode 完整包含 `0111` 且 fd 不含执行位时，去除路径侧这一次合成的执行位。文件类型、读写权限及其余身份字段严格相等；其他后缀、非 Windows、部分执行位或反向差异不适用。文件名判断与官方最后一个点后的扩展名行为一致，包括只名为 `.exe` 的文件。同 API 前后仍逐位比较完整 mode/ctime，不能把执行位中途变化隐藏掉。

回归保留原 mode 误拒，覆盖四后缀及大小写、只读文件、真实改写后的 `.exe` 文件读取，以及其他平台/后缀、文件类型或读写权限不符和两种 API 各自 mode 中途变化的拒绝。模拟平台只替换读取模块自己的 `os` 引用，不改变共享 `os.name` 或让 `pathlib` 切换平台。原 Windows run 和第一轮 ctime 修复证据保持原样，后继源码仍需实际 Windows 门禁。

## 管理器接口

`WindowsCP312Target("3.12.16")` 是明确的分析目标。`build_dependency_source(...)` 返回 `VerifiedDependencySource`。独立消费者调用：

```python
source = verify_dependency_source(
    root,
    bundle=complete_bundle,
    target=WindowsCP312Target("3.12.16"),
    expected_manifest_sha256=approved_carrier_manifest_hash,
)
```

外层 carrier 必须提供已批准的清单摘要；验证器不把目录自己的清单当成发布方授权。对象冻结字节身份，返回的 summary 为分离副本。`revalidate(bundle=...)` 重新计算全部内容和依赖语义，拒绝 extra、missing、modified、目标或原包不符。

安装适配器为：

```python
with source.installation(
    bundle=complete_bundle,
    python=already_owned_environment_python,
    staging=brand_new_operation_directory,
) as invocation:
    # 调用方在这里执行 invocation.args / invocation.environment，
    # 再安装精确应用 wheel 并执行依赖一致性检查。
    # 此层本身不执行 pip，也不宣称解释器拥有权或实际安装成功。
    ...
# 只有上下文正常退出后，才进行应用 probe、快照或激活。
```

入口会先重新核验来源，再把完整锁和 wheel 原字节复制到全新暂存目录，记录原始准备收据，且在调用方操作前后核对全部暂存材料、准备收据、原来源及原包。退出时发现变化必须使调用方失败；失败暂存与实际阶段记录保留，不能自动重放。目录必须独立于原来源、原包及解释器路径。

返回的 pip 参数固定包含 `-I -B -X utf8 -m pip --isolated install --no-index --find-links <暂存wheels> --only-binary=:all: --require-hashes -r <完整锁>`，关闭输入提示、版本检查和缓存。环境移除全部继承 `PIP_*`、Python 搜索/配置、Tcl/Tk 注入和 venv launcher 变量，只设置受控 `PIP_CONFIG_FILE=os.devnull` 等必要选项。`-X utf8` 必须直接传入每次 Python 命令；本地真实子进程反例确认仅有 `-I -B` 时 `sys.flags.utf8_mode` 为 0，修复后同一探针为 1，不能靠宿主编码或继承的 `PYTHONUTF8` 代替。

这是一个实际需要保留的负例：固定官方 pip 25.0.1 的 `Configuration(isolated=True)` 仍会读取 global/site 配置，单有 `--isolated` 不足以隔离宿主 `index-url` 或 `install.target`。本地专项通过受控临时 global/site 文件实际重现这两个配置被读取，然后用 `PIP_CONFIG_FILE=os.devnull` 得到空配置；没有网络或安装操作。[官方配置实现](https://github.com/pypa/pip/blob/25.0.1/src/pip/_internal/configuration.py)

## 接入边界

本层不替代调用方的真实私有 base/venv 身份、持有 Popen、完整解释器路径保护、应用包身份和实际正常退出。它也不建立针对恶意同用户进程的独占文件锁；前后原字节复核不能证明两个检查之间没有短暂修改再恢复。外层产品安装仍应在自身受控的新目录中执行，并按其既有进程/路径合同运行。

`PrivateInstallation` 已为 `RuntimeController.install` 提供显式注入接口，并在进入应用探针前复核原来源、暂存材料和私有 runtime；具体合同及本地测试范围见 [PRIVATE_PLAYER_INSTALLATION.md](PRIVATE_PLAYER_INSTALLATION.md)。Windows wheel 本机装载及 DLL 来源、真实离线应用启停/重开、完整原 A/B 门禁、无预装环境、旧系统 base 迁移、最终安装器和完整卸载均需要各自的实际证据。本地 authored wheel 闭包测试不能替代这些结果。
