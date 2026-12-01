# Windows 玩家预览包

玩家预览包把已经存在的合成练习、工作台和回放放在一个可安装目录里。默认入口直接提供无影人 `throwing_star`、死亡之林练习图 `dead-forest-drill` 和双图换层任务 `dead-forest-layered-hunt`。

本包的交付范围是 **Windows 自有合成练习与本机工作台**。现有跨窗口工具可只读观察玩家明确选择的窗口；实际国服多人识别质量、客户端输入和连续任务各有自己的验收。本包不把模拟任务结果登记为正式客户端成绩。

**当前研发安排：用户无需安装或测试中间预览。** 本文保留开发侧安装与交付说明；完整约定范围满足门槛后再统一提供普通用户验收。新加入的[本次验收与本地反馈](ACCEPTANCE_WORKBENCH.md)使用包内完整计划，工程包仍显示“统一验收尚未开放”。

## 1. 下载与安装

在目标提交对应的成功 Windows CI 作业中下载名为 `maple-player-preview-windows-attempt-N` 的 artifact，其中 `N` 是该次 CI 尝试编号；旧运行的名称为 `maple-player-preview-windows`。重跑会保留各次独立证据，应选择完整通过的那次。解压外层 artifact，再解压其中的玩家预览 ZIP。文件名带版本和实际构建提交的短哈希。正式发布时应使用已合并 main 构建对应的包；PR 构建会分别记录实际检出提交和可取得的 PR 头信息。

准备 **64 位 Python 3.12，包含 Tcl/Tk 和 `py` 启动器**。这是当前预览的运行前提。安装阶段需要联网取得固定版本的 NumPy、Pillow 和工作台依赖；包中不包含 Python 本体、训练框架或训练模型。

v0.14.0 的管理入口是 `Manage-Versions.cmd`。它使用基础 Python/Tk，独立于任何应用版本的安装环境。当前流程仍由开发方验证，尚不邀请用户执行。

1. 将完整的新包解压后，双击 `Manage-Versions.cmd`，打开【备份与版本】。入口核验完整包与管理器合同，缺文件时明确报错。
2. 点击【选择安装包（ZIP）】，选择提供的原始 ZIP。界面显示实际版本、数据代际和本次方案；核对后点击明确的安装／切换确认。
3. 安装结束后点击【启动工作台】并确认。管理器核对本次实际进程、安装环境和工作目录，随后可通过【打开当前工作台】进入浏览器。
4. 结束任务后点击【正常停止】并确认。存在运行中任务时不能把强制结束伪装为正常停止。升级与恢复仍从同一窗口选择具体版本、查看方案、明确确认；切换完成后另行启动，旧任务不自动恢复。
5. 安装失败保留原失败目录和日志；需重装时，明确点击【重新安装同一版本到新目录】。这不算一次新版本升级。

管理器维护独立版本与数据目录，并在窗口中显示实际位置。既有 `%LOCALAPPDATA%\MapleVision\preview` 工作区不被自动收养或覆盖；此前浏览器另存的文件和外部录像路径也不因此自动进入备份。具体范围及真实 A→B→A→B 检查见[版本管理说明](PLAYER_VERSION_MANAGER.md)。

既有 `Install-Maple.cmd`、`Start-Workbench.cmd` 和 `Start-Practice.cmd` 继续保留为独立的直接安装／启动入口。直接入口须先在该解压目录安装，使用自己的环境；不能把“管理器已在另一个固定目录安装”当作本目录已有 `.venv`。原生练习窗口仍从已完成直接安装的包打开。原直接工作台默认数据目录仍是 `%LOCALAPPDATA%\MapleVision\preview`，控制台按 Ctrl+C 结束；它与管理器数据代际分开。

## 2. 第一次练习

### 工作台中的双图任务

选择职业 `throwing_star`、地图包 `dead-forest-drill`、任务 `dead-forest-layered-hunt`。在角色键位页填写一个练习角色，将 `lucky_seven` 绑定到 J，核对并确认。在任务页选用这个已确认的角色配置，然后运行任务。

任务记录保存确认凭证、实际解析的技能键、源帧序号和模拟效果。可从任务页查看回放并执行动作重放验证。固定的安装验收用 seed 17 验证这条包内路线，两图合计完成 266 步、4 次 J 键双飞斩；这些数值属于合成样例。

### 原生窗口中的接管

在原生练习窗口把技能键改成 J，核对显示的字母后点击「识别并确认键位」，再点击「施放一次」。可以在派发前切换焦点，或在持键时使用接管按钮；恢复操作需要重新确认。

确认键位后点击「执行双图离线路线」，每个计时步会根据当时的合成画面重新决定并执行一个动作。Esc、点击画面和失焦均会停止后续执行。不可变 `player-review.json` 与 `trace.jsonl` 定位实际执行前缀；`derived/player-playback.json` 和其中声明的 GIF 定位已经显示的换层、出手与接管。

J 是这里的演练键。实际角色继续使用该角色自己的确认凭证。

### 查看已有真实录像分析

收到完整私有分析结果包后，将其中 `recording-results` 文件夹放到当前工作台显示的实际结果目录中。原直接 `Start-Workbench.cmd` 入口默认父目录为 `%LOCALAPPDATA%\MapleVision\preview`；管理器使用窗口中显示的当前数据代际。进入「真实录像复核 → 已有分析结果」，点击「重新读取结果」。

2026-11-29 分散参考结果包包含 18 个窗口，需要 **v0.10.1 或之后支持 32 条结果的版本**；v0.10.0 的上限是 16，不能载入该完整包。18 个窗口合计 405 个帧视图、19 份保存报告，其中存在重叠源帧。包内中文说明和 summary 保留训练、验证与连续身份的不同分母。

通过源像素与文件绑定检查后，可以选择录像、逐帧查看保存的轨迹与独立参考框、跳到漏检或目标失效的位置，并阅读原评分。用户不需要运行推理命令或安装训练模型。无效或不完整的结果包会显示错误，不会阻断合成练习。

这里展示的是已经生成的结果；页面会明确区分原评分记录和本次只读检查。查看不会重新推理、启用候选或把未知状态记成成功。目录格式、支持报告和完整边界见 [已有录像结果查看器](RECORDING_RESULT_VIEWER.md)。

## 3. 安装包证明了什么

预览包内的 `manifest.json` 逐项绑定 wheel、固定依赖文件、安装／启动脚本、说明和验收证据的 SHA-256。清单用于检查内部一致性；发布来源通过对应仓库、提交和 CI 记录核对。

打包必须使用同一 wheel 的通过报告，不能用另一个构建的测试结果代替。Windows CI 中的安装验收包含：

| 检查 | 实际执行 |
|---|---|
| 干净安装 | 在源码目录之外创建环境，只安装固定运行依赖及待交付 wheel；核对模块实际来自该环境 |
| 正常工作台入口 | 不传 `--examples`，通过真实本机 HTTP 服务加载包内职业、双图和换层任务，确认 J 后执行并复验完整路线 |
| Windows 原生首用 | 在安装后的环境中实际创建 Tk 练习窗口，检查一次施放、焦点转移、持键释放、重新确认和人工接管 |
| 可看与可复核证据 | 保存五个关键画面、确认键图块和 GIF；独立校验其文件哈希、像素哈希、尺寸、帧数与事件 |
| 安装后的验收与反馈服务 | 从 wheel 读取完整计划与本机环境；默认拦截未准入用户结果；对明确标注的已保存开发素材生成预览与本地反馈，核对下载字节和隐私字段排除 |

HTTP 验收和原生 Tk 验收分别记录；HTTP 验收不宣称浏览器点击已经测过。现有完整浏览器交互检查仍由独立 CI 步骤执行。Linux 可运行安装与 HTTP 检查，原生 Windows 字段保持 `not_run`；这样的报告不能生成已验收的 Windows 玩家包。

v0.14.0 还要求在冻结完整 B ZIP 后，使用真实旧 A 和该 B，在源码目录之外加载已打包管理器并验证 Windows 控件、独立安装和 A→B→A→B。其结果保存在独立 CI 证据中，验证后不能重新修改被测 ZIP 来塞入自身收据。构造存储／界面测试不替代这一真实运行门禁。当前准确版本的通过情况以对应 PR 为准。

## 4. 已有 Python 环境的用法

如果使用源码或自行安装 wheel，可安装 `requirements-player.txt` 指定的依赖，再使用普通入口：

```powershell
python -m maple_vision workbench --workspace C:\MapleVisionData\workbench
maple-vision-practice
```

需要自己的内容目录时显式传入 `--examples C:\MyMapleContent`。它覆盖默认包内内容；路径无效会报错。底层 `Workbench(root, None)` API 保留原有只载入内置内容的行为。

## 5. 开发者制作交付包

在 Windows 的干净、已提交源码上执行：

```powershell
python -m build --wheel --no-isolation
python scripts/wheel_smoke.py --output artifacts/wheel-smoke.json
python scripts/build_player_bundle.py --output-dir dist/player-preview
python scripts/verify_player_version_manager_native.py --previous-bundle tests/fixtures/releases/MapleVision-0.13.0-A.zip --candidate-dir dist/player-preview --output artifacts/player-version-manager --forbid-checkout .
```

构建器核对 wheel 内容、版本、源码提交与 tree、依赖哈希、安装验收报告、原生窗口证据和完整管理器文件，然后产生 ZIP 与单独的哈希收据。CI 在真实版本往返检查成功后才将原 ZIP 作为玩家下载 artifact 保留；失败日志仍单独保存。实际对外发布仍由最终提交的全部检查与发布审查决定。
