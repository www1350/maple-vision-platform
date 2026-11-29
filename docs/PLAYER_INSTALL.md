# Windows 玩家预览包

玩家预览包把已经存在的合成练习、工作台和回放放在一个可安装目录里。默认入口直接提供无影人 `throwing_star`、死亡之林练习图 `dead-forest-drill` 和双图换层任务 `dead-forest-layered-hunt`。

本包的交付范围是 **Windows 自有合成练习与本机工作台**。现有跨窗口工具可只读观察玩家明确选择的窗口；实际国服多人识别质量、客户端输入和连续任务各有自己的验收。本包不把模拟任务结果登记为正式客户端成绩。

## 1. 下载与安装

在目标提交对应的成功 Windows CI 作业中下载名为 `maple-player-preview-windows` 的 artifact，解压外层 artifact，再解压其中的玩家预览 ZIP。文件名带版本和实际构建提交的短哈希。正式发布时应使用已合并 main 构建对应的包；PR 构建会分别记录实际检出提交和可取得的 PR 头信息。

准备 **64 位 Python 3.12，包含 Tcl/Tk 和 `py` 启动器**。这是当前预览的运行前提。安装阶段需要联网取得固定版本的 NumPy、Pillow 和工作台依赖；包中不包含 Python 本体、训练框架或训练模型。

1. 双击 `Install-Maple.cmd`。安装器先核对包内文件与清单，检查 Python/Tk，再在当前包目录创建独立环境并安装对应 wheel。
2. 等待安装完成。安装日志和收据保存在包目录，失败时保留具体错误。
3. 双击 `Start-Workbench.cmd`。控制台显示本机地址；服务启动后用浏览器打开该地址。关闭工作台服务可在控制台按 Ctrl+C。
4. 双击 `Start-Practice.cmd` 可打开原生练习窗口，直接练习键位确认、双飞斩、双图逐步执行和接管。

安装器保留已有环境。重装或更换构建时，解压到新目录后重新安装；用户工作目录单独保存，默认位于 `%LOCALAPPDATA%\MapleVision\preview`。显式工作目录参数、日志位置和命令行用法以包内 README 为准。

## 2. 第一次练习

### 工作台中的双图任务

选择职业 `throwing_star`、地图包 `dead-forest-drill`、任务 `dead-forest-layered-hunt`。在角色键位页填写一个练习角色，将 `lucky_seven` 绑定到 J，核对并确认。在任务页选用这个已确认的角色配置，然后运行任务。

任务记录保存确认凭证、实际解析的技能键、源帧序号和模拟效果。可从任务页查看回放并执行动作重放验证。固定的安装验收用 seed 17 验证这条包内路线，两图合计完成 266 步、4 次 J 键双飞斩；这些数值属于合成样例。

### 原生窗口中的接管

在原生练习窗口把技能键改成 J，核对显示的字母后点击「识别并确认键位」，再点击「施放一次」。可以在派发前切换焦点，或在持键时使用接管按钮；恢复操作需要重新确认。

确认键位后点击「执行双图离线路线」，每个计时步会根据当时的合成画面重新决定并执行一个动作。Esc、点击画面和失焦均会停止后续执行。保存后的 GIF、`player-review.json` 和 `trace.jsonl` 可定位已经发生的换层、出手与接管。

J 是这里的演练键。实际角色继续使用该角色自己的确认凭证。

### 查看已有真实录像分析

收到完整私有分析结果包后，将其中 `recording-results` 文件夹放到 `%LOCALAPPDATA%\MapleVision\preview`。打开普通 `Start-Workbench.cmd`，进入「真实录像复核 → 已有分析结果」，点击「重新读取结果」。如果你使用其他工作目录，页面会显示实际放置位置。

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

HTTP 验收和原生 Tk 验收分别记录；HTTP 验收不宣称浏览器点击已经测过。现有完整浏览器交互检查仍由独立 CI 步骤执行。Linux 可运行安装与 HTTP 检查，原生 Windows 字段保持 `not_run`；这样的报告不能生成已验收的 Windows 玩家包。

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
```

构建器核对 wheel 内容、版本、源码提交与 tree、依赖哈希、安装验收报告和原生窗口证据，然后产生 ZIP 与单独的哈希收据。CI 将该目录作为下载 artifact 保留。实际对外发布仍由最终提交的全部检查与发布审查决定。

升级采用新的解压目录，原工作目录和旧包保留。需要回退时使用与旧构建配套的工作目录备份。
