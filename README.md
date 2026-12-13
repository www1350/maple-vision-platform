# Maple Vision Platform v0.16.0

## Windows 源码版快速使用

双击仓库根目录的 **`Start-Maple.cmd`** 打开工作台。支持 64 位 Python 3.12 和 3.13，已有可用环境会直接复用。更新前先退出旧工作台。[启动与依赖说明](docs/QUICKSTART.md)

- **[只读跟随观察](docs/HUD_READER.md)**　从连续截图、录像或共享窗口框选目标，观察位置变化并比较地图参照。相似角色同屏时可用双框同时核对两处细节，无法可靠匹配时停止跟随。截图和录像可定位到首次有画面依据的中断。可单独读取血蓝、查看低值提示、跳到已查看的最低血量处，或导出位置与血蓝 CSV。仅读取本地画面。
- **[自有窗口练习](docs/OWNED_DESKTOP_WORKBENCH.md)**　打开已保存的练习即可慢速播放，点「查看施放」可直达双飞斩前后画面。练习在项目自己的场景内运行。
- **玩家工具**　首页直达节拍器与 BOSS 分线计时。

本次提供源码工作台功能。国服实机识别、持续任务和完整安装版的统一验收尚未完成。

**旧数据导入工程（2026-12-01）**　v0.16.0 正在增加独立的【导入旧工作台数据】目录入口。只在旧工作台停止且来源内容可核验时，把记录复制到新的受管代际；旧目录和管理器现有数据保留，不合并覆盖，不自动续跑旧任务。数据格式不能证明原生产版本，外部来源也不冒充管理器正常停机快照。实现、构造回归、真实安装与 Windows 原生证据分别报告，当前不要求用户测试中间版本。[导入合同与验证范围](docs/LEGACY_PREVIEW_IMPORT.md)

**交付安排（2026-11-30）**　按用户最新要求继续研发，暂不安排玩家测试中间预览。首条真实路线先作为内部里程碑；达到完整约定范围的统一验收门槛后，一次交付可安装版本、支持环境、中文操作步骤、验收记录和问题反馈入口。现在 `ready_for_user_acceptance=false`，整体验收尚未开始。[统一验收计划](docs/USER_ACCEPTANCE_PLAN.md) · [验收范围与状态清单](engineering/user-acceptance-v1.json)

**程序维护工程（2026-12-01）**　v0.15.0 正在加入【卸载此版本程序】和【重新安装并找回数据】。卸载范围是所选受管版本的独立应用环境，安装材料、原 ZIP、数据、快照和操作证据保留。只有安装时形成完整可信清单的程序才可移除；未知文件、程序变化、路径替换和未证实退出均阻止删除，部分完成不会在重开时自动续删。找回使用匹配原包、新安装目录及同代码正常快照，异常数据不冒称已备份。当前处于实现与验证阶段，真实 Windows 文件占用、部分失败和数据找回仍须在冻结包上留证；用户无需测试中间版本。[维护合同、操作与验证范围](docs/PLAYER_MAINTENANCE.md)

**版本管理基线（2026-12-01）**　v0.14.0 接通独立的【备份与版本】窗口。每个实际版本使用固定安装目录与独立环境；切换保留旧数据快照，恢复生成新的可写副本，旧版不直接打开新版数据库，旧任务不会自动启动。真实旧 A 为保留原字节的 0.13.0 包，基线 B 是真实 0.14.0 构建；准确版本的安装、A→B→A→B、失败保留和 Windows 原生结果以 [PR115](https://github.com/www1350/maple-vision-platform/pull/115) 为准。v0.15.0 使用另行构建的新 B 验证维护能力。它仍需要 Python 3.12／Tcl/Tk 和首次依赖下载，独立安装器、产品级卸载及完整发布门禁继续保留。[管理器合同、操作与验证范围](docs/PLAYER_VERSION_MANAGER.md)

**本次工作台与交付工程（2026-12-01）**　已把完整验收计划、持久记录与历史、明确确认和本地 JSON 导出接入中文工作台；安装版自动观察环境并校验本地包身份。新增已登记素材的图片像素遮挡、逐项文字选择、实际预览和本地反馈 ZIP，保存版本／来源变化会阻止旧预览导出。完整实际任务素材接线与最终发布资格仍未完成，当前不要求用户操作。继续由开发方完成实现、自测、修复、回归和下一项工程，完整范围达到门槛后统一验收。[实现与边界](docs/ACCEPTANCE_WORKBENCH.md)

**原生路线证据工程（2026-12-01）**　自有逐步双图路线在首次决策前固定 attempt ID，完成或接管后封存全部执行配置、状态、trace、实际帧、摘要与 review；时间轴和抽样 GIF 存入独立 `derived/`，不会改写封存执行。被动复核不运行模拟器、模型、回放或输入。该生产者已通过明确导入接入 D07/D08，只引用原封存字节；登记失败、缺失截图和原执行终态分别保留。它仍是项目自有合成路线，不代表国服实机或玩家验收。[生产者合同](docs/OWNED_ROUTE_EVIDENCE.md)

**录像原帧反馈工程（2026-12-01）**　已经配置的规范化录像可固定连续 1–16 张原帧，保留源窗口偏移、原会话时间原点以及精确 PTS 或名义 FPS 的区别。逐帧遮挡和检查后，导出 PNG 序列与同包时间／处理清单；只导出所选帧，明确当前已导入会话中的遗漏范围。普通证据、任务与录像共同使用原有容量限制，固定副本不重新解码原视频、不运行模型，也不增加任务次数或填写用户结果。长视频、跨窗口拼接、真实客户端与完整交付门禁仍未完成。[实现与验证边界](docs/SAVED_RECORDING_FEEDBACK.md)

**随包反馈演练（2026-12-01）**　普通入口可使用一个公开自制样例，查看开始／示例等待画面及对应事件，实际遮挡演练昵称和聊天，逐份检查后保存本地 ZIP。样例随 wheel 提供，以独立演练会话保存和恢复；不需要真实录像或运行任务，不创建验收账本或用户结果。输出明确区分演示情景与实际本机软件环境，并保留所选／未选素材关系。该工程子集服务于后续 UA12 统一验收，整体发布资格继续保持未通过。[范围、步骤与验证](docs/FEEDBACK_PRACTICE.md)

**UA02 本机环境记录（2026-12-10）**　在【本次验收】明确建立 UA02 步骤会话并点击记录后，保存一次真实主机、软件包和资源读数。刷新与重开读取原快照，失败／中断不自动重采；原请求可明确核对已登记结果。该记录只覆盖主机部分，实际客户端、角色、地图、显示及支持组合仍未核验；不增加任务尝试，不填写用户结果，不改变统一交付状态。原 UA12 记录及 ZIP 保持兼容，备份恢复保留新记录原件。[范围与边界](docs/UA02_ENVIRONMENT_EVIDENCE.md)

**验收观察与步骤证据（2026-12-01）**　新记录允许四种结果都留空说明，软件在 UA12 操作前建立步骤会话，关联实际预览、输出和本地 ZIP 的固定证据；无需手工挑选证明文件。“用户观察符合”与技术通过分别显示，证据失效不会抹去原报告。跨记录、跨步骤、过期确认和中断恢复均有独立约束；旧数据库只读或明确复制迁移，不在启动时改写。该轮只实现 UA12 步骤适配器，真实跨版本更新／回滚与完整范围仍在研发，暂不安排用户测试。[记录合同与后续步骤](docs/ACCEPTANCE_OBSERVATIONS.md)

**此前文字与交付工程（2026-11-30）**　新增保留行结构的本地 OCR 与源绑定录像复核入口，完整保留原始候选、低置信度竞争、原文及真实行框；文字分数不当作姓名正确率，所有权身份和动作资格仍未通过。另实现 D07 验收记录后端：完整计划、发布配置、环境、失败与复验历史可持久保存，开发结果与用户确认分开，导出保持本地且不覆盖旧记录。真实诊断的 8 帧原模型文字框中，5 个通过解析、5 个被当前行／词几何检查拒绝，新实例重算一致；46 行人工参考没有可靠转写，姓名准确率仍未验证。该轮尚未包含验收界面和反馈素材；随后已接通的有界流程见上文，完整发布资格仍未完成。[本轮结果](reports/recording-reviews/2026-11-30-actor-text-evidence/README.md) · [文字接口](docs/ACTOR_TEXT_EVIDENCE.md) · [验收记录后端](docs/ACCEPTANCE_LEDGER.md)

**上一轮跟踪策略研发**　新增独立的置信度暂停、连续确认和冻结身体外观复核。首个全场外观候选在锚点失败，0/60、0/48 原样保留；另立协议只把外观竞争限制到原 48 像素关联门禁内，其他阈值不变。同一 v6 保存观测的全窗正确目标由 1/60 到 **12/60**、严格锚点后由 0/48 到 **11/48**，两次短暂低置信度后重新确认，最长连续正确 9 帧；2249 遇到门禁内相似人物后按原 0.05 差距要求停止。25 帧不确定及全部漏选分母保留，未重跑检测、未启用模型。新增 105 项专项测试通过；该已知窗口的局部改善仍不满足真实任务交付。[策略合同](docs/ACTOR_CONTINUITY.md) · [固定对照与原失败](reports/recording-reviews/2026-11-30-actor-continuity/README.md)

**此前语义反例研发（2026-11-30）**　候选 v6 已完成：从现有来源Ⅰ增加 10 个逐张复核的训练裁片，保留原验证与选人规则，沿用 `project_canvas320_position_v1`。唯一实际训练完成 200 轮、1600 次更新及 6400 次训练曝光，导出后完成 53 阶段、911 次登记检测。[数据与冻结协议](reports/recording-collections/2026-11-30-semantic-counterexamples/README.md) · [本轮完整结果](reports/recording-reviews/2026-11-30-semantic-candidate/README.md)

**此前 v6 模型验证**　整体仍在真实画面感知与持续定位阶段。v6 相比 v5 的身体误检 **6→1**，但身体匹配 **12/20→10/20**；文字匹配 **13/22→14/22**，误检仍为 8；完整配对 **5/10→3/10**。同一 fresh-B 策略的严格锚点后匹配 **14/48→0/48**，全窗 1/60，25 帧 uncertain 保留。第 2232 帧主角仍被观测，但置信度 0.670589 低于原 0.7 门槛，提前失效。六项汇总门槛仅身体 precision 和配对 precision 通过，候选未启用。独立 **24,230 项**复核通过只确认保存证据与算术一致。冻结训练实现本地回归 3544 通过、40 跳过；随后 [PR #103](https://github.com/www1350/maple-vision-platform/pull/103) 的 Windows、Ubuntu、原生模型 CI 已通过并合并，关闭的是该轮工程交付，真实模型质量和整体研发仍未完成。[整体目标与阶段缺口](docs/LIVE_PRODUCT_PLAN.md)

**此前有限位置候选 v5**　原 22/10 视图、200 轮和 1200 次更新的结果保留：身体 12/20（6 FP）、文字 13/22（8 FP）、完整配对 5/10，严格锚后主角 14/48、全窗 15/60。其开发门槛也未通过，模型同样未启用。v6 增加了数据和计算量，不能把差异归为单一因素。[v5 历史结果](reports/recording-reviews/2026-11-29-position-candidate/README.md) · [位置输入合同](docs/RECORDING_POSITION_CONTRACT.md) · [PR #103](https://github.com/www1350/maple-vision-platform/pull/103)

**此前模型候选 v4**　源Ⅰ覆盖扩充候选 v4 已完成唯一一次 200-epoch 训练、1,200 次实际更新及 911 次登记检测，使用现有两段原片的 22 个训练视图、10 个开发验证视图。保持同一验证范围后，身体匹配由 5/20 升至 **8/20**，但误检由 4 增至 **7**；文字组由 8/22 升至 **11/22**，误检由 3 增至 **4**；完整配对由 0/10 变为 **2/10**（3 次提出、1 次错误）。该模型原策略的主角锚点后为 **0/48**。六项汇总开发门槛均未通过，模型未启用。独立数值复核 26,369 项通过只证明保存结果一致；实际 v0.11.0 安装版 HTTP 查看已通过 26 个窗口、413 个帧视图及 27 份报告，帧视图含重叠。查看、工程与真实识别验收分开记录。[v4 历史结果](reports/recording-reviews/2026-11-29-coverage-candidate/README.md) · [整体目标与阶段缺口](docs/LIVE_PRODUCT_PLAN.md) · [本轮源码与交付检查](https://github.com/www1350/maple-vision-platform/pull/101)

**此前初始化工程**　v0.12.0 增加显式选人模式 [从当前帧开始新观察段](docs/FRESH_ACTOR_ANCHOR.md)。源绑定的人工锚点可明确放弃此前轨迹，复用该帧完整观测建立新 epoch；所有人物、地形、速度、缓存和运动历史重新开始，其他玩家及低置信度竞争框保留。默认 schema 1 不变，新的 schema 2 进入 CLI、工作台、选择身份、初始化事件、完整复验和只读查看器。起始帧选中与后续持续跟踪分别验收，原 v4 失败结果和严格的失联后终止规则保持。整套真实游戏任务仍未完成。

**已有输入工程**　v0.11.0 新增显式 `project_canvas320_v1`：审核区域按原像素 1:1 放入固定 320 画布，再一次缩放到 512，让不同裁剪范围使用相同的原像素比例。训练、两种验证、ONNX 导出和源绑定跟踪均已接通；独立自绘样本工程验收与上述真实候选分别留证。相同 24 个真实视图的派生像素、原标注坐标和结构容量已在训练前审核；原协议、旧失败实验和全部阈值保持原样。Windows checkout 的换行转换导致注册提交的 14 项原字节检查失败，交付增量通过限定路径的 LF 规则保留原始字节，不降低哈希校验；修复后准确提交的 CI 与合并状态见 [PR #100](https://github.com/www1350/maple-vision-platform/pull/100)。[输入合同与边界](docs/RECORDING_CANVAS_CONTRACT.md) · [工程证据](reports/recording-inputs/2026-11-29-canvas-contract/README.md) · [固定预算 v3 登记](reports/recording-collections/2026-11-29-fixed-source-canvas-v3/README.md)

**此前覆盖扩充**　在现有原片Ⅰ新增 8 个独立复核的 ROI 视图，来自 7 个原始帧：5 个阳性视图含 6 个身体和 4 个文字组，另有 3 个完整空视图；阳性视图中 2 个只有身体。旧 19 条参考元数据、两条未选中参考、全部旧标注及源Ⅱ验证分母保持。新增关联仍为 partial，不推定未知配对；空分母保留 null。模型和输入合同保持，样本增加同时使更新数从 800 变为 1,200，因此不是单因素因果对照，也不是独立会话泛化。[冻结 v4 协议](reports/recording-collections/2026-11-29-coverage-expansion-v4/README.md) · [负例工程证据](reports/recording-reviews/2026-11-29-coverage-engineering/README.md) · [原始输入独立核对](reports/recording-reviews/2026-11-29-coverage-input-review/README.md)

**Windows 玩家预览包**　Windows CI 在同一 wheel 的独立安装和原生练习窗口验收通过后，生成带文件哈希、固定依赖和安装／启动脚本的 `maple-player-preview-windows-attempt-N` 下载包。安装需要带 Tcl/Tk 的 Python 3.12，首次安装依赖需要联网。普通工作台入口已随包提供无影人、死亡之林双图和换层任务，无需源码目录。预览范围是自有合成练习和现有只读工具，真实多人识别和客户端连续任务仍按独立门禁验收。[下载、安装与验收范围](docs/PLAYER_INSTALL.md)

**在自己的 Windows 练习窗口试双飞斩和双图路线**　用带 Tcl/Tk 的 Python 3.12 安装项目（源码目录内运行 `python -m pip install .`，或安装构建出的 wheel）。在同一 Python 环境的任意目录启动：把技能键改成 J，核对显示的字母，点击「识别并确认键位」和「施放一次」。窗口将显示技能结果及模拟飞镖数量。完成或接管后，点击「保存本次回放」可导出本轮关键画面的 GIF。重新确认或编辑键位会开始新一轮。点击施放后立即切换焦点或按 Esc，可以试人工接管；再次开始需要重新确认。确认键位后也可点击「执行双图离线路线」，用同一枚已确认按键运行死亡之林Ⅰ、Ⅱ合成任务。窗口每个计时步都从当时画面重新观察、更新状态、决定一个意图、派发并核对效果，不再预先生成完整动作表；按 Esc、点击画面或切走焦点会停止后续决策和动作并要求重新确认。`trace.jsonl` 持久记录已经执行的闭环前缀，不可变 `player-review.json` 绑定该执行；`derived/route-takeover.gif` 与 `derived/player-playback.json` 在展示时间轴标出换层、双飞斩和接管。

```powershell
maple-vision-practice
```

Windows 上也可先做跨窗口只读检查：列出当前可见窗口，按精确标题或 HWND 选中一个窗口；倒计时内把它切到前台后，工具绑定 HWND、进程创建时间、窗口类、标题、客户区、DPI 与焦点，截取一帧屏幕像素并保存 `capture.png` 和 `evidence.json`。这条入口不发送任何按键；窗口身份变化、标题/尺寸/DPI 变化或失焦都会使派发门禁失效，恢复必须显式确认。

```powershell
maple-vision-window-check --list
maple-vision-window-check --title-exact "Maple Vision Capture Target" --output artifacts\window-check
```

对项目自有的 320×192 合成目标，还可把同一张跨窗口截图接入像素基线与时序状态估计，并导出原图、`recognized-overlay.png` 和哈希绑定的 `evidence.json`。必须显式声明 `synthetic-fixture`，因为这条命令只验收“外部窗口像素→识别→状态→玩家可见证据”的接线，不代表能识别国服画面。

```powershell
maple-vision-window-observe --title-exact "Maple Vision Fixture Observation" --perception synthetic-fixture --output artifacts\window-observation
```

安装 `inference` 依赖后，也可显式选择本地、哈希绑定的 ONNX 检测器。该模式只把模型框画到同一张跨窗口截图上；在独立地图/HUD 识别器通过前，地图、HP、MP 和动作授权固定保持未知。证据保存模型 manifest、实际加载哈希、阈值与 ONNX Runtime 设置。

```powershell
maple-vision-window-observe --title-exact "Authorized Recording Window" --perception onnx-detector --model model.onnx --manifest manifest.json --output artifacts\window-model-observation
```

也可把工作台「角色键位」页导出的确认凭证直接带入练习窗口；窗口会预填该 profile 中唯一的 `lucky_seven` 字母键，玩家仍须看清图块并点击确认。改成与凭证不同的键会被阻断，施放回执保存角色 profile 和收据哈希。

```powershell
python -m maple_vision.owned_window --input-confirmation input-binding-confirmation.json
```

练习使用项目自绘 A–Z 图块和本窗口内的 Tk 键盘事件。图块识别、目标画布、模拟技能和持键状态都在本机。要生成可看的回放，在桌面会话运行 `python scripts/verify_owned_window.py --output artifacts/owned-window-demo`，打开输出目录里的 `replay.gif`；`evidence.json` 保存测试环境、确认收据摘要、观测结果，以及每张 PNG 和 GIF 的文件/解码像素哈希。可在另一进程运行 `python scripts/verify_owned_window_evidence.py artifacts/owned-window-demo`，重新打开全部媒体并拒绝替换、软链接、路径跳转或未声明文件。跨窗口检查捕获的是当前桌面上可见的客户区，遮挡或最小化不是后台无损采集。两类清单都只检查本机工程流程，不是签名、正式客户端许可或国服实机凭证。

**产品路线更新（2026-11-26）**　最终目标是玩家登录国服、确认角色键位并选定任务后，由平台在获准的实际游戏窗口完成任务并支持人工接管。当前发行版交付离线平台；国服正式服执行仍待适用许可和实机验收。[完整产品与验收方案](docs/LIVE_PRODUCT_PLAN.md)

可通过任务 JSON 和工作台「任务流程」编排每张地图上的战斗、拾取、对话。报告逐项记录实际完成顺序，并支持独立重放。[任务配置与运行](docs/MISSION_PROGRAMS.md)

标飞合成样例现已把平台路径接入同一任务链：在两张死亡之林练习图分别走到梯子、接绳换层、视觉确认到达，再重新识别目标并执行地面或空中双飞斩。键位、耗镖、两段命中、动作回放和完整重推理分别留证。[复现与边界](docs/THROWING_STAR_TRIAL.md)

本地录像现可逐帧标注，按地图、会话、遮挡和目标大小统计漏检。评测报告记录原始像素、标注与检测器身份，可检查与指定训练集的像素重合。[录像评测用法](docs/RECORDINGS.md#逐帧标注与评测)

多人录像可在工作台原画面上框选观察目标，确认后导出源绑定的选择文件。独立身份评测分别记录选对目标、错跟他人、目标丢失和弃权，按已复核的连续帧查看身份变化；运动是否可判另行评分。[图形选人](docs/ACTOR_SELECTION.md) · [目标身份评测](docs/ACTOR_EVALUATION.md)

原录像中的短名字或稳定标记现可作为一个冻结的外观线索，接入同一只读跟踪与复验。死亡之林Ⅱ的连续 85 帧已从完整原片恢复并建立独立身份参考；校准帧、可辨认帧与不确定帧分别报告。[固定线索定位](docs/ACTOR_CUES.md) · [实录案例与复现](reports/recording-reviews/2026-11-28-dead-forest-ii-cue/README.md)

新增的原始特征光流可在同一人物框内初始化特征并逐帧追踪，首次质量失败后停止且不自动换人。每次重放必须新建检测器，校准、种子、参数与运行环境均进入完整复验。沿用上一轮的第 2231 帧人物框实测，下一帧仅 10/27 特征通过，校准后正确跟踪仍为 **0/48**；这是保留的失败候选，尚未改善真实人物持续定位。[光流合同](docs/ACTOR_FLOW.md) · [实际结果与失效诊断](reports/recording-reviews/2026-11-28-dead-forest-ii-flow/README.md)

真实录像现已增加独立的**人物身体 `player`／人物下方文字组 `actor_caption`** 数据集与训练入口：原图、固定裁剪区域、人工框及 YOLO 标签逐项绑定，可独立重建校验；CPU 训练保留私有输入、best/last 权重和失败尝试，导出的 ONNX 在绑定区域内推理并返回原图坐标。身体与文字组只有相互唯一几何关系时才提出配对，文字组不等于姓名识别，配对不授予人物身份。[数据、训练、区域推理及评测合同](docs/RECORDING_CANDIDATES.md)

这条链路的首轮已使用玩家现有死亡之林Ⅱ录像完成**一次固定预算训练及真实复验**：5 张训练图、1 张 checkpoint 选择图，200 epochs、512 像素输入。85 帧在冻结的 0.25 候选门槛下全部没有输出框；新参考中的身体覆盖为 **0/3**、文字组覆盖为 **0/7**，沿用旧参考的视觉范围重叠和选人匹配均为 **0/48**。选择在锚点 2231 因没有可用观测直接失效，25 帧身份不确定仍保留。本次训练、导出和复验完成，候选检测质量没有改善；没有追加训练或调低门槛。[实际结果与完整预算](reports/recording-reviews/2026-11-29-dead-forest-ii-candidates/README.md)

本次只观察原图区域 `[350,105,535,340]`，训练与评测来自同一已知录像的不同时间窗口。11 帧新评测参考均为 partial，3 个身体和 7 个文字组只是已提供的明确正参考；完整检测与配对 precision/recall 均为 `null`，不能写成全屏准确率为零，也没有独立会话或跨遮挡身份验收结论。

一个可在本机运行、训练和验证的**离线视觉研究平台与独立模拟器**。它包含本地知识目录、素材登记、合成数据集、YOLO 训练与 ONNX 推理、多职业/多地图任务，以及可重放的验证证据。

支持从明确获准的 HTTPS JSON 导出预取静态知识，审查后离线应用至 SQLite。[知识同步](docs/KNOWLEDGE_SYNC.md)

**时限技能**增加火毒、冰雷两个合成职业样例，支持按模拟时钟结算持续伤害、按目标暂停接触伤害，均可保存和复验。[职业包规则](docs/CLASS_PACKAGES.md)

**本机工作台支持创建视觉闭环任务、查看故障回放和逐步操作独立模拟器。** 在仓库根目录用 Python 3.12 启动，打开 [本机工作台](http://127.0.0.1:8765)。

```bash
python -m pip install -e ".[workbench]"
python -m maple_vision workbench --workspace artifacts/workbench --examples examples
```

工作台列出实际加载的职业和地图。安装 inference 扩展且提供已验收的模型文件时，还可选择 ONNX 感知。地图图工具可以独立验证分支路线、跳跃和梯子路径。[工作台与导航](docs/WORKBENCH_NAVIGATION.md)

**v0.6 增加领域表、动画内容、外部职业编译与分层回放报告。** 弓手、刀飞和血骑样例由同一任务运行时加载；素材、地图和规则完整随运行保存，独立复验不依赖原文件。运行只使用本机计算，默认不调用 LLM。[执行方案](docs/V0_6_PLAN.md) · [可执行合同](engineering/v06-contract.yaml) · [职业包](docs/CLASS_PACKAGES.md) · [动画](docs/ANIMATION_ASSETS.md) · [领域数据库](docs/CATALOG_DOMAINS.md) · [分层报告](docs/FAILURE_BUNDLES.md)

```bash
python -m maple_vision lab run --class-pack examples/classes/bandit.json --output artifacts/bandit
python -m maple_vision lab reinfer artifacts/bandit
python -m maple_vision lab export-bundle artifacts/bandit artifacts/bandit-replay
python -m maple_vision lab verify-bundle artifacts/bandit-replay --reinfer
python scripts/verify_content_platform.py --output artifacts/content-acceptance
```

`--class-pack` 自动选用 structured 任务链。实际技能规则为自写的合成测试规则；v0.6 的三份职业包覆盖直接伤害、治疗和 Buff。动画数据使用 schema4，旧数据格式保持兼容。分层报告中的 MP4 是可选展示，权威像素来自逐步重放和全帧 PNG。本地完整 **1582 项通过、0 跳过**，6 条实际跨图任务、两组 13 场景、108 帧动画数据与干净安装均通过。短时实际 60.64 秒、29 轮；完整 24 小时仍开放。[v0.6 实际验收](docs/RELEASE_0_6_ACCEPTANCE.md) 保存明细，准确 head 的远端检查与合并由 PR 记录。

**原始整体方案：[Maple Vision Platform v8.0 — 最终工程实施总纲](MASTER_SPEC.md)**。这是用户指定的[共享方案](https://chatgpt.com/s/t_6b05d66c4fac81918da3094a5f80f7dc)的完整 22 章 Markdown 正文，逐字保留；图表和交互原型的[完整源文本](docs/source-plan/shared-plan-v8.source.txt)及[来源与校验值](docs/source-plan/shared-plan-v8.metadata.json)一并归档。GitHub 不执行这些交互组件，产品原型不代表管理界面已经实现。

**进度对齐：[原方案逐章对照](docs/PLAN_ALIGNMENT.md)**；**当前执行指南：[实现状态与 AI 落地指南](docs/FINAL_PLAN.md)**。原方案定义最终目标，执行指南说明现有接口与步骤，各版本验收记录实际成绩。此前仓库中的 `MASTER_SPEC.md` 是压缩摘要，本次已补回原文；现有三职业、有限地图和固定任务链是阶段性实现，不能替代完整 v8 目标。

**v0.4 新增外部地图包。** 同一份严格校验的 JSON 可用于模拟、渲染、三职业任务、生命周期数据和独立重放；示例已扩展为 `grove → quarry → ruins` 三图。地图内容、来源与摘要随数据和运行保存，删除原文件后可以复验。固定画布下支持 2–8 图单出口循环路线，地图格式有效不等于任意布局都能完成。[地图包使用](docs/MAP_PACKS.md) · [本轮执行方案](docs/V0_4_PLAN.md) · [本轮实际验收](docs/RELEASE_0_4_ACCEPTANCE.md)

本地完整**1011项通过、0跳过**，三职业与13场景通过，486帧数据复核通过；60秒请求实际61.05秒、53轮。修复实现`8a649f8`的[Ubuntu、Windows和原生CI](https://github.com/www1350/maple-vision-platform/actions/runs/45455031462)全部成功，两平台隔离安装也通过。首次Windows的测试名称超限失败与修复保留；最终归档检查与合并见[PR #5](https://github.com/www1350/maple-vision-platform/pull/5)。像素val仍有40个误检与12个漏检，新地图学习模型准确率未验收。

**v0.3 工具工程验收已通过，地形实验已完成并保留失败候选。** 新增训练前的检测头/锚点检查、全宽地板召回与边缘误差、显式模型地形模式，以及训练前冻结的单候选实验。候选虽检出192/192条整幅地板，但总平台召回只有81.94%，未达到98%门槛，已明确拒绝推广；test保持未评分。本地完整回归 **834 项通过、0 跳过**，隔离安装包验证也已通过；日志流生命周期问题已修复；实现提交 `3340d8f` 的[Ubuntu、Windows及原生CI](https://github.com/www1350/maple-vision-platform/actions/runs/45421893081)全部通过，最终归档检查与合并记录见 [PR #4](https://github.com/www1350/maple-vision-platform/pull/4)。完整状态见 [v0.3 发布验收](docs/RELEASE_0_3_ACCEPTANCE.md) 和 [执行方案](docs/V0_3_PLAN.md)。

v0.2 已验收的模型继续保存在 `examples/lifecycle-model/`，其范围是 YOLO 动态对象加像素地形/HUD；生命周期数据、知识增量计划和实际感知/策略重新执行也继续兼容。[v0.2 历史验收](docs/RELEASE_0_2_ACCEPTANCE.md) · [PR #3](https://github.com/www1350/maple-vision-platform/pull/3) · [v0.1 历史验收](docs/RELEASE_ACCEPTANCE.md)。

默认任务使用可解释的像素颜色基线，便于独立检查工程闭环。可选的 tiny YOLO 从本地配置随机初始化训练；训练完成、导出成功、检测效果、任务完成是四项不同的验收，不会互相冒充。当前规则和画面都是项目自行构造的 `synthetic_fixture`，不代表已经核实的国服数据或正式游戏操作。

## v0.5 时序状态与结构化任务

显式选择 `--runtime structured` 后，观测进入有界 Tracker/BeliefState，再由任务候选、仲裁、计划、复合动作顺序、Intent 授权、实际回执及效果验证驱动模拟器。紧急任务可以抢占，过期、取消、重复或错序的意图不会执行；保存的旧框只表示假设。默认 `legacy` 继续兼容旧运行包。

```bash
python -m maple_vision lab run --runtime structured --output artifacts/structured-run
python -m maple_vision lab replay artifacts/structured-run
python -m maple_vision lab reinfer artifacts/structured-run
python scripts/verify_structured_runtime.py --output artifacts/structured-acceptance
```

schema2 运行包完整保存状态与任务配置。`reinfer` 从证据恢复模式，并重建包含终止帧的全部 N+1 次状态更新及任务决定。最后一条验收命令还需要 inference 依赖及仓库内已准入的 v0.2 ONNX；只做工程集成回归，不训练或推广新模型。详见 [状态估计](docs/STATE_ESTIMATION.md)、[任务运行时](docs/TASK_RUNTIME.md)、[本轮合同](engineering/v05-contract.yaml)与[验收记录](docs/RELEASE_0_5_ACCEPTANCE.md)。

v0.5 最终源码本地 **1187 项通过、0 跳过**，9条实际任务及两组各13个预期场景通过；全部逐帧复验，隔离安装通过。短时请求60秒实际62.29秒、28轮，完整24小时仍开放。快照隔离缺陷、修复前记录及修复后的完整重测均保留；[PR #7](https://github.com/www1350/maple-vision-platform/pull/7) 已通过准确 head 的全部 CI 并合并。这些成绩属于 v0.5；v0.6 另行验收。

## 先跑一个完整任务

需要 Python 3.12。在仓库根目录安装固定版本的开发环境；日常运行不需要 GPU、Redis、云服务或 LLM API。

**Linux：**

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pip install --no-build-isolation --no-deps -e .
.venv/bin/python -m maple_vision lab run --output artifacts/first-run --job assassin --seed 0
.venv/bin/python -m maple_vision lab replay artifacts/first-run
```

**Windows PowerShell：**

```powershell
py -3.12 -m venv .venv
$maplePython = ".\.venv\Scripts\python.exe"
& $maplePython -m pip install -r requirements-dev.txt
& $maplePython -m pip install --no-build-isolation --no-deps -e .
& $maplePython -m maple_vision lab run --output artifacts/first-run --job assassin --seed 0
& $maplePython -m maple_vision lab replay artifacts/first-run
```

运行目录包含 JSON 摘要、完整动作轨迹、初始/最终状态、采样 PNG、预览 GIF 和哈希清单。正常任务依次完成两张地图的战斗、拾取、NPC 对话与切图；独立验证器检查实际环境结果。输出目录必须是新路径，重跑请换名。

更多命令见 [快速开始](docs/QUICKSTART.md)。安装包源需要网络；上述模拟器、知识查询、素材处理与验证流程在依赖安装后本地运行，**不消耗 LLM token**。

## 加载三张外部地图

```bash
python -m maple_vision maps check examples/maps/three-map-fixture.json
python -m maple_vision lab run --map-pack examples/maps/three-map-fixture.json --output artifacts/three-map-run
python -m maple_vision lab replay artifacts/three-map-run
python -m maple_vision lab reinfer artifacts/three-map-run
python scripts/verify_external_maps.py --output artifacts/three-map-acceptance
```

最后一条独立验收包含三职业、13 个正常/故障场景、486 帧数据与像素 val 分组、实际 60 秒短时运行，保留完整报告和原始证据。它不训练或推广学习模型；新地图上的 YOLO 准确率需要另外取得证据。省略 `--map-pack` 时继续使用原有两张地图。

## 已实现的能力

| 模块 | 当前实现 |
|---|---|
| 知识目录 | SQLite v2，版本与来源追溯、冲突保留、快照验证；本地导出可生成自包含差异计划，在同一写事务中核对基线、导入和结果；已核实的合成职业参数可注入运行 |
| 素材登记与渲染 | 本地授权 PNG/JPEG/WEBP 解码、内容寻址、哈希与来源记录；显式 SpritePack 接入渲染、数据集和可重放任务 |
| 地图与数据集 | 两张内置地图继续兼容，外部 MapPack 支持 2–8 图循环；lifecycle schema3 完整嵌入地图并复核每图六阶段、动作、像素、标签和覆盖；旧数据 v1/v2 保留 |
| 模拟器 | 固定步长、确定性种子、保存恢复、平台与梯子、单段跳跃、战斗/冷却/Buff/资源/拾取/药品/NPC/切图 |
| 职业样例 | 标飞的弹药与跳标、龙骑的近身/范围技能、牧师的治疗与 MP 差异 |
| 视觉 | 像素基线、哈希绑定的 ONNX；分组指标及全宽地板召回/边缘误差；显式选择模型地形时七类对象全部来自检测器，HUD仍是合成像素，策略只接收观测 |
| YOLO 工具 | 本地配置、真实 CPU 训练、独立输入副本与 ONNX；训练前核对实际 DFL/stride/正样本候选和四边范围，分别测结构与实际部署成本 |
| 任务与监督 | 有界任务与恢复、观测新鲜度、重复帧/时钟回退/未知状态处理、独立目标核验 |
| 验证实验 | 短暂/持续黑屏、重复帧、输入冻结；指定模型参与 suite/soak，采样进程资源；reinfer 实际重新运行每帧感知、监督与策略；预检/文件变化与保留原始失败轮次已通过本地回归 |
| 本地录像与 OCR | PNG 帧目录/MP4 导入、完整性检查与感知回放；通过已安装的 Tesseract 识别文本 |
| 真实录像候选 | 独立双类标注、固定 ROI 数据集与校验、有限 CPU 训练及 ONNX；源绑定区域推理、身体/文字组几何配对、部分正参考覆盖与完整参考评分分开报告；本次实录候选保留失败结果 |
| 回话 | 模拟器 NPC 对话；人工确认的本地玩家回复草稿，不含发送后端 |

知识目录中的三个现有职业可通过 `--knowledge-db` 与 `--game-version` 显式加载完整 `ClassSpec`。加载器要求所有候选均为 VERIFIED、无冲突、`synthetic_fixture`；职业参数、哈希与来源进入运行证据，重放无需原数据库。地图布局可以通过 `--map-pack` 注入，通用药品/Buff 等规则仍为样例常量。注册素材可通过成对的 `--asset-registry` 与 `--sprite-map` 参数接入渲染、数据集和任务，运行包内嵌素材后可独立重放。

本地录像已有导入、完整性验证和感知回放合同；固定录像不提供反事实动作验证。真实素材的识别效果、真实规则、新职业，以及超出当前地图 schema 的内容仍需各自的适配与验收。

## 地形研究与模型对象模式

`--terrain-source model` 可用于 `lab run/suite/soak/reinfer` 和 `vision observe`，必须提供本地 `--model` 与 `--manifest`。此模式不会补回漏检地形；所有对象来自模型，HP/MP、地图和对话标记仍来自 fixture UI。省略开关时，旧像素/混合模式行为和运行包身份保持兼容。[完整模式合同](docs/MODEL_TERRAIN.md)

模型应先做结构预检和独立检测评估，再进入任务验证。下面使用自行准备的本地数据与导出模型，输出路径必须不存在：

```bash
python -m maple_vision model audit-terrain artifacts/terrain-data --config configs/terrain-yolo.yaml --output artifacts/terrain-audit.json --split val --iterations 0
python -m maple_vision vision benchmark artifacts/terrain-data --split val --model local-model/model.onnx --manifest local-model/manifest.json --terrain-metrics --output artifacts/terrain-validation.json
python -m maple_vision lab run --output artifacts/model-terrain-run --model local-model/model.onnx --manifest local-model/manifest.json --terrain-source model
python -m maple_vision lab reinfer artifacts/model-terrain-run --model local-model/model.onnx --manifest local-model/manifest.json --terrain-source model
```

`audit-terrain` 需要训练依赖，`--iterations 0` 省略随机权重延迟测量；它只读取 train/val 几何做结构分析。`--terrain-metrics` 的 schema3 报告复用同批预测，分别报告漏检和匹配框误差；“通过 IoU50”不代表地板端点已经准确。[指标定义与反例](docs/TERRAIN_EVALUATION.md) · [本轮冻结门禁](reports/release-0.3.0/preregistration.json)

本轮失败候选以 [examples/terrain-candidate](examples/terrain-candidate/) 单独保留，包含实际 ONNX、manifest 和复现方法。标准库脚本可独立核对保存的报告：

```bash
python scripts/check_terrain_experiment.py --preregistration reports/release-0.3.0/preregistration.json --candidate reports/release-0.3.0/terrain-model-validation.json --baseline reports/release-0.3.0/lifecycle-baseline-validation.json --output artifacts/rechecked-terrain-gates.json
```

预期退出码为 **1**，表示有效报告有质量门禁未通过，不是脚本崩溃。14项中仅 `platform_recall` 未达标；模型和原始结果保留，未改标签、阈值或及格线，也未追加第二次候选训练。[实际决定](reports/release-0.3.0/model-decision.json)

## 生命周期数据与知识增量

在已安装环境中，使用全新的输出路径生成生命周期数据，并计划/应用一份合成知识导出：

```bash
python -m maple_vision dataset create artifacts/lifecycle-data --profile lifecycle --sessions 18 --frames 48 --seed 20261125
python -m maple_vision dataset check artifacts/lifecycle-data
python -m maple_vision knowledge init artifacts/sync-knowledge.sqlite
python -m maple_vision knowledge plan-sync artifacts/sync-knowledge.sqlite fixtures/knowledge-demo.json artifacts/knowledge-plan.json
python -m maple_vision knowledge apply-sync artifacts/sync-knowledge.sqlite artifacts/knowledge-plan.json
```

知识计划捕获源文件原字节和完整目录基线；查看计划后应用的是同一份证据。源文件变化需要新建计划，数据库变化会使旧计划失败；缺失条目保留、冲突不自动解除、未知不自动核实。当前只实现本地导出适配器，没有自动获取最新小册子资料。[知识同步合同](docs/KNOWLEDGE_SYNC.md)

显式使用同一 ONNX 与 manifest 完成运行、重新推理验证和模型测试。下面使用已通过本地混合管线门禁的 v0.2 lifecycle 模型；旧模型继续保存在 `examples/fixture-model/`：

```bash
python -m maple_vision lab run --output artifacts/v02-model-run --model examples/lifecycle-model/model.onnx --manifest examples/lifecycle-model/manifest.json
python -m maple_vision lab reinfer artifacts/v02-model-run --model examples/lifecycle-model/model.onnx --manifest examples/lifecycle-model/manifest.json
python -m maple_vision lab suite --output artifacts/v02-model-suite --seeds 3 --model examples/lifecycle-model/model.onnx --manifest examples/lifecycle-model/manifest.json
python -m maple_vision lab soak --output artifacts/v02-model-soak --seconds 60 --resource-interval 1 --max-resource-samples 1024 --model examples/lifecycle-model/model.onnx --manifest examples/lifecycle-model/manifest.json
```

`lab replay` 保持动作与环境重放语义；`lab reinfer` 额外执行真实感知与策略，只支持包含新版证据的运行包，旧包继续使用 replay。预检/文件变化边界和保留实际失败轮次一次已有本地审查与回归证据；实现和限制见 [模型验证](docs/MODEL_VALIDATION.md)。源代码、模型及测试提交 `f17e7487f5938acfaf312e05b8eecb242f06a492` 的[跨平台 CI](https://github.com/www1350/maple-vision-platform/actions/runs/45394348732)已通过；后续文档归档提交在 [PR #3](https://github.com/www1350/maple-vision-platform/pull/3) 执行同一套检查。60 秒长稳是短时验证，不是 24 小时验收。

## 模型与发布证据

- [v0.4 发布验收记录](docs/RELEASE_0_4_ACCEPTANCE.md) · [v0.4 执行计划](docs/V0_4_PLAN.md)：外部地图、兼容、独立重放、安装与准确提交 CI。
- [v0.3 发布验收记录](docs/RELEASE_0_3_ACCEPTANCE.md) · [v0.3 有界实验计划](docs/V0_3_PLAN.md)：已完成的历史研究与拒绝候选，推广分支保持关闭。
- [v0.3 地形实验与漏检诊断](docs/YOLO_TERRAIN_EXPERIMENT.md)：同集比较、全部104个遗漏的逐真值账本、原始检测框检查与实际对照图。
- [v0.2 发布验收记录](docs/RELEASE_0_2_ACCEPTANCE.md)：上一版本准确提交、测试、操作系统和实测结果。
- [v0.2 lifecycle 模型实验](docs/YOLO_LIFECYCLE_EXPERIMENT.md)：选模时序、检测指标、三职业实际重新推理、短时长稳与架构限制。
- [v0.1 发布验收](docs/RELEASE_ACCEPTANCE.md) · [v0.1 YOLO 实验](docs/YOLO_EXPERIMENT.md)：历史模型、原数据划分和原环境结果。
- [生命周期数据与分组评估](docs/DATASET_LIFECYCLE.md)：v0.2 数据合同、冻结输入及验证范围。
- [阶段状态与后续工作](docs/IMPLEMENTATION_PLAN.md)：区分已实现、已验证与需要外部素材的项目。

v0.2 模型在冻结后的保留 test 上测得 AP50 **0.944822**、micro precision **0.997818**、recall **0.872774**：192 帧、1572 个真值目标，TP/FP/FN 为 **1372/3/200**。三职业任务和实际 reinfer 全部通过，模型 suite 的 **13/13** 场景符合预期。60 秒请求实际运行 **61.510525 秒**、完成 **10 轮**，记录 **63** 个资源样本，最大采样当前 RSS 为 **90.09375 MiB**；24 小时门禁未完成。指标和运行证据见[本轮实验](docs/YOLO_LIFECYCLE_EXPERIMENT.md)。

上述 v0.2 模型的地形验收未通过：其实际 `reg_max=8`、stride4/8，单框最大宽度 112px，无法在 IoU=0.5 下匹配 320px 全宽地板。它仍按原混合管线使用；v0.3 新结构与新模式的实际结果单独验收。原模型和报告保留，默认像素基线继续可用。所有成绩来自自绘合成场景，没有真实游戏识别效果结论；工具不会按模型名自动下载权重。

```bash
python -m maple_vision lab run --output artifacts/shipped-model-run --model examples/lifecycle-model/model.onnx --manifest examples/lifecycle-model/manifest.json
```

## 开发与自动验收

```bash
python -m ruff format --check .
python -m ruff check .
python -m mypy
python -m pytest -q
python -m build --wheel --no-isolation
python scripts/wheel_smoke.py --wheel dist/maple_vision_platform-0.5.0-py3-none-any.whl
```

这里的 `python` 应为上面虚拟环境的解释器。CI 配置同时检查 Ubuntu、Windows 的 Python 3.12，并在仓库之外新建仅含基础运行依赖的环境验证 wheel；另设 Ubuntu CPU 训练、ONNX 导出与推理检查。CI 成绩及版本见验收记录，不能从工作流文件存在推断已经通过。

依赖分为 `requirements-runtime.txt`、`requirements-dev.txt` 与 `requirements-training.txt`。训练环境的安装和可选测试开关见快速开始。已有 P0 的 `demo`、`db`、`run_once` 与 NoOp 合同保持兼容。

## 文档导航与范围

- [整体设计](MASTER_SPEC.md)
- [v0.3 执行计划](docs/V0_3_PLAN.md) · [v0.3 机器可读门禁](engineering/v03-contract.yaml)
- [模型地形模式](docs/MODEL_TERRAIN.md) · [地形专项评估](docs/TERRAIN_EVALUATION.md)
- [v0.2 执行计划](docs/V0_2_PLAN.md) · [v0.2 机器可读门禁](engineering/v02-contract.yaml)
- [接口合同](docs/API_CONTRACTS.md) · [数据与来源](docs/CATALOG.md)
- [原子知识增量计划](docs/KNOWLEDGE_SYNC.md) · [生命周期数据](docs/DATASET_LIFECYCLE.md) · [模型套件与重新推理](docs/MODEL_VALIDATION.md)
- [知识目录到运行职业参数](docs/CLASS_PROFILES.md)
- [注册素材接入渲染与数据集](docs/SPRITE_PACK.md) · [本地录像与 OCR](docs/RECORDINGS.md)
- [模拟器实际行为](docs/SIMULATOR_IMPLEMENTATION.md)
- [P0 历史验收](docs/P0_ACCEPTANCE.md) · [开发约束](AGENTS.md)

项目不包含正式客户端控制、系统按键注入、封包/内存修改或反作弊绕过。自建样例测试不能保证真实账号不被封禁。尚未核实的游戏素材、规则、真实录像泛化和完整 24 小时墙钟长稳，均须在验收记录中单独说明。
