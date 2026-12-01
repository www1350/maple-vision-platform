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

运行时直接解包到含中文和空格的最终实验路径。后续 venv 从此处创建，整个实验期间不再移动基座、不移动已建 venv，也不重写 `pyvenv.cfg` 来接纳其他 base 的环境。

## 材料获取与安装分别记录

`scripts/collect_player_wheelhouse.py` 在明确的 Windows x64 CPython 3.12.16 基座中使用随包 pip 25.0.1 解析原包的精确 pin 和 `workbench` extra。解析采用 `--dry-run --ignore-installed --only-binary=:all:`，保存原始 report 和日志，不安装应用或依赖。

pip 的 [installation report](https://pip.pypa.io/en/stable/reference/installation-report/) 是获取计划，本身不是最终锁文件。因此采集器只按 report 中的 `files.pythonhosted.org` 完整文件 URL 和 SHA-256 下载，再记录实际字节数，并交给独立材料模块核验全部 wheel、RECORD、Windows tags、版本、markers、extras 和传递闭包，生成安装使用的哈希要求锁。来源 URL 是材料来源记录，不是发布者签名。

同一原包的本地 `file:` URL 使用与固定 pip 相同的 `normpath/abspath` 和 `urljoin/pathname2url` 规则，避免将 Windows 小写盘符错误地视为另一个包。非本地原包、错误摘要、源码包、直接 URL 依赖、其他源站、错误解析器或其他目标环境均拒绝。

进入应用安装后只使用完整核验的本地 wheelhouse。所有 pip 调用显式采用 UTF-8、隔离配置和固定目录，依赖安装含 `--no-index --require-hashes --only-binary=:all:`；没有失败后的联网补齐。`PIP_CONFIG_FILE` 指向 `os.devnull`，因为 [pip 配置文档](https://pip.pypa.io/en/stable/topics/configuration/) 明确将其定义为关闭配置文件加载，而单独 `--isolated` 不等于关闭全部 global/site 配置。固定 pip 版本的实际配置反例另有保留。

这证明的是明确的离线安装路径。运行机器在前面的材料获取阶段使用网络，不能据此声称整台机器从始至终断网。

## 实际 Windows 门禁

工作流 `.github/workflows/private-player-installation.yml` 在 `feature/private-player-installation-*` 分支上执行，可手动触发同一门禁。它保留独立的 90 分钟上限；这个上限不是实测耗时或成功证明。普通全量 CI 继续独立运行。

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

每个阶段都保留实际失败，成功字段只在全部实际流程与证据收集完成后写入。受管子进程的失败清理放在 `finally` 中，保存失败收据本身出错也必须释放本次持有的 Popen；它不能被记为正常业务退出。

工件包含原始 wheel smoke、精确 B 包、组件复用锁、准备收据、完整运行时 manifest、实际获取的 wheel/锁/report、管理记录、原生依赖 ready/exit 和界面图片。运行时组件完整原 ZIP 由明确的外部工件身份引用，不复制为新源码的运行时构建成果。包含 venv 的 `temporary` 目录不上传；必要的管理事件、程序所有权与卸载收据已由现有保留器复制到正式证据目录。

主要结果在 `private-installation-report.json`。`passed=true` 仍只表示本文件定义的工程候选通过；`clean_machine_verified`、`full_a_b_matrix_verified`、`outer_installer_verified` 和 `ready_for_user_acceptance` 保持 false。最终外层安装入口、共享运行时卸载责任、旧系统 base 的明确迁移和没有预装 Python/Tk 的 Windows 实测仍需后续工程结果。
