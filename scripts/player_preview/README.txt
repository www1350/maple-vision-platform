Maple Vision Windows 玩家预览包

本包提供项目自有合成练习窗口和本机工作台。死亡之林Ⅰ、Ⅱ练习地图、无影人双飞斩职业包及换层任务已随安装包提供。真实录像模型质量、实际客户端任务和正式服发布仍需分别验收。本包不会启动或操作真实游戏客户端。

安装条件
1. 使用 Windows，并安装带 Tcl/Tk 和 Python 启动器的 64 位 Python 3.12。
2. 将整个 ZIP 解压到一个新的普通目录。首次安装需要联网下载已固定版本的 Python 依赖；Python 本身和依赖二进制没有包含在 ZIP 中。
3. 双击 Install-Maple.cmd。它先核对包内文件哈希，再检查 Tk、建立本目录的 .venv、安装固定依赖和经过验证的 wheel。安装成功后生成 installation.json。

打开工作台
双击 Start-Workbench.cmd。控制台出现服务器启动完成的提示后，在浏览器打开 http://127.0.0.1:8765 。选择 throwing_star、dead-forest-drill 和 dead-forest-layered-hunt，可使用随包提供的合成双图路线。角色键位仍须逐项人工核对、确认。
控制台应保持打开；按 Ctrl+C 停止本次服务。若端口已被使用，启动器会报错，不会关闭现有程序或冒称已经启动。

查看已有录像分析结果
将提供的完整私有 recording-results 文件夹复制到 %LOCALAPPDATA%\MapleVision\preview；文件夹内直接保留 index.json、源录制及分析子目录。打开同一个 Start-Workbench.cmd，在“真实录像复核 → 已有分析结果”点击“重新读取结果”。若使用其他工作目录，以页面显示的结果目录为准。
通过源像素与文件绑定检查后，可浏览保存的检测/轨迹叠加和评分，用原片源帧号定位漏检、错人、未知或目标失效。放大后在画面内滚动，保存的采样 GIF 可单独打开。用户不需要安装训练模型或运行推理命令。
该入口显示已有报告，不重新推理或启用候选。保存报告中的原验证记录与本次文件检查分开标示；无效或不完整结果包会显示错误，其他练习仍可使用。私有录像与模型不随本公开安装包分发。

打开练习窗口
双击 Start-Practice.cmd。将技能键改成 J，核对显示字母并确认，再试单次施放、双图路线和中途接管。按 Esc、点击接管或切走焦点会停止后续动作，重新开始需再次确认。窗口中的技能、伤害、耗镖和地图均为项目自有合成场景。

保存与再次安装
工作台数据默认保存到 %LOCALAPPDATA%\MapleVision\preview，与应用目录分开。练习回放保存位置由窗口中的保存对话框选择。
需要另选工作目录或端口时，在预览包目录运行：
  .venv\Scripts\python.exe start.py workbench --workspace D:\MapleVisionData --port 8766
安装器不覆盖或删除已有 .venv。install.log 保留实际安装命令的标准输出和错误信息；安装失败时另存 install-failure.txt，并保留未完成环境。请将同一个经过核对的 ZIP 解压到新目录再安装。新版本也应使用新应用目录，保留原配置和回放。

验收与来源
manifest.json 记录源码提交和 tree、wheel、固定依赖及每个文件的 SHA-256。acceptance\wheel-smoke.json 记录该 wheel 的隔离安装验收；acceptance\installed-player\owned-window-first-use\replay.gif 是实际 Windows 自有 Tk 窗口首用检查的可看回放，同目录保存原始截图和证据 JSON。
这些哈希证明包内内容与验收记录一致，不是发布者数字签名。请使用项目提供的下载地址，并核对发布说明给出的整个 ZIP 的 SHA-256。
