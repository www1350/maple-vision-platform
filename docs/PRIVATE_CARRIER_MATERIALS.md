# 私有载体的原始材料获取合同

本增量为 `PRIVATE_PLAYER_CARRIER.md` 的被动组装器准备固定输入，为
`PRIVATE_CARRIER_ENTRY_GATE.md` 的独立原生入口门禁提供专用工作流。
它没有修改既有播放器、运行时校验器、用户验收计划或旧工作流。
材料准备成功只表示本次取得的字节与明确批准输入相符；不是应用安装、中文入口、
无预装 Python 机器、完整 D01/D10 或完整 v8 的通过凭证。用户验收保持 `not_run`，
`ready_for_user_acceptance=false`。

## 1. 批准来源

批准权来自本次经过审阅的 checkout 中
`engineering/private-carrier-materials-v1.json`。准备器不以下载包里的 `passed`、
分支最新提交、名称相似的工件、API 的 `success` 或自己生成的报告批准新字节。
完整原始 ZIP 的长度和 SHA256 是第一层字节身份；API 来源是另一项必要检查。

### 当前任务预览与历史记录应用材料

当前锁采用 [Windows 私有离线安装 run 48452715713](https://github.com/www1350/maple-vision-platform/actions/runs/48452715713)，job `148832752478`、attempt `1`、准确应用源码 `429f6e426f651c7d81c44e0dc27a79dccfa4e237`，tree `aec671155af092cc587cb29b3ad741d84897680d`。这次更新将已实现的角色键位历史、离线任务预览、明确开始记录及开始响应丢失后的原请求查询带入安装材料。原应用 ZIP 完整复制，载体提交不会改变其中的应用身份。

| 原件 | 字节数 | SHA-256 |
| --- | ---: | --- |
| artifact `16357987619` | 56,231,845 | `7a6fdb2bec4c8416b0d600511488c664727e4bcd19e186239eddf0b06f34a6ef` |
| 完整原应用 ZIP | 1,107,675 | `72ce77e21f0a7320ef3745a61b99a61993e766d0be772685d3b6e4852b7f0bc5` |
| 应用 manifest | 6,938 | `2574007de8fd1f0eb1e299ec66eb6854138f8f80d635aa67e77af3ae7cd0f5c4` |
| `0.16.0` 应用 wheel | 937,191 | `7bad9d50340d1bc1c826b1b7d54c3fb1173974d2f0a25ba0f7a37e9bfb3a314c` |
| 离线依赖 manifest | 41,917 | `445e68758968e46aac6184c9a8284f1deb68a6b23730331c5bb38c5dcea7512e` |

完整 artifact 的 4,151 个文件、68,699,180 展开字节已核对原 ZIP 长度、SHA、CRC 和成员清单。应用 wheel 的 144 个成员与完整 RECORD 均通过；139 个包文件全部绑定到冻结 Git 源码，其中 123 个原字节相同，16 个符合 Windows checkout 的 CRLF 规则。独立的 Windows installed-wheel smoke 实际完成全部 26 组，耗时 150.914 秒。

原生流程实际完成离线安装、正常停止、保留数据重开、只移除程序和同代码重装。三个正式工作台实例以及两个安装检查进程各有自然退出码 `0` 的原始收据；持有原生驱动进程的观察器在 861.656 秒后读到退出码 `0`，没有请求 terminate/kill。`unknown_descendants=true` 保留，不据此推断未知后代进程的状态。4,041 个 manager 原件逐项核验，两个 SQLite 原件的 62 条事件链及九个 completed 操作相符；数据库范围仍是逐数据库已提交快照，不声称跨数据库原子一致。

三张 964×678 原生管理器截图已检查安装确认、只卸程序保留数据、重装后的记录及停止状态。应用 ZIP 内六张 PNG 和 GIF 的五帧也按原生 manifest 核对文件及像素摘要。这些结果属于当前私有应用流程；载体中文入口、外层 EXE、向导以及激活后实际快捷方式重开仍须从各自新产物取得证据。

23 项 selected material 均从本次原 artifact 重新计算。与下述 c177 锁相比，实际改变的成员只有 `application.zip` 和 `wheelhouse-source/wheelhouse.json`；其余 21 项在新原件中逐字节相同。完整 artifact 的来源、run/job/head/tree、字节数、SHA 及全 inventory 均改为本次实际值。固定 95b runtime 的五项材料和原始 3,350 B raw source-lock 沿用已核验身份，`producer_raw_artifact_recovered=false` 保持不变。

应用准确源码的完整 CI 和原件审查见 [PR153](https://github.com/www1350/maple-vision-platform/pull/153)。材料锁与被动组装结果不能替代该源码门禁，也不能替代后续载体、EXE 和向导门禁。各最终提交的资格收据保存在对应 PR，不回写同一已冻结应用包。完整 v8 / 22 章及全部实际用户用例保持原范围，UA01–UA15 为 `not_run`，`ready_for_user_acceptance=false`。

### 历史 c177 工作区定位修复应用材料

以下保留前一批准应用及当时取得的结果。旧 c177 应用与后继 cb319 载体、f3edd EXE、34bc 向导分别保留其原身份，不作为当前应用的入口资格。

前一锁采用 [Windows 私有离线安装 run 48383922539](https://github.com/www1350/maple-vision-platform/actions/runs/48383922539)，job `148589089869`、attempt `1`、准确源提交 `c17767827d07d762e71df9b3f34086d0567edc98`，tree `c6fb87b299c657a5575c97502fa3e51688d2bae1`。原 checkout 为干净状态。该次执行实际完成离线安装、正常停止、保留数据重开、程序移除和同代码重新安装，三个工作台实例均正常退出，独立驱动退出码 `0`，未请求 terminate/kill。

| 原件 | 字节数 | SHA-256 |
| --- | ---: | --- |
| artifact `16326583032` | 56,136,826 | `48de8460e6342545be562362ed7ccb2cdbe40337242353993cc7253d9f794ae5` |
| 完整原应用 ZIP | 1,043,743 | `795cd0b893003559878dcd8639df1e7f6cd3dd184cb51f04223abd2107ff4a1f` |
| 应用 manifest | 6,938 | `e3a1c4318514648dc7e9c59c271e8f07116170f5057bf82efdf3e0f24a7e01c5` |
| `0.16.0` 应用 wheel | 874,918 | `1e4beddd452e3f44d26df61e4f6d7b2afa43abc5c1ce822a2fe5ed9594060d82` |
| 离线依赖 manifest | 41,917 | `df7feb142b58ffb5d321fcb032e0f4a5908f22f8c1f723fa3b184dce3db1c03e` |

完整 artifact 的 4,139 项、68,549,745 展开字节均读到 CRC EOF，分别复算长度、SHA 和 Git blob；4,030 项 manager evidence、应用 wheel 的 138 条 RECORD 和 16 个依赖 wheel 也经过核对。原安装报告 SHA 为 `2686e24e6abbeb1308ff0ad620cd771073e15abbba470e69d2089099a5dc75d0`，独立驱动退出收据 SHA 为 `e15f0d2123f0edeb09f1d2a192ec8d4f80a5fabf181f840b318a6b2ab9c3f681`。

三张原始截图各为 964×678。对应原始 Win32 几何收据记录当前驱动 DPI 96、工作区 `[0,0,1024,728]`；首次安装方案的外框为 `[26,11,1006,728]`，移除方案与保留重装为 `[44,11,1024,728]`。三者客户区和外框均完全在工作区内，Tk 与原生客户区相符，截图前后坐标不变，截图工具没有移动窗口。原图中方案确认和底部详情入口完整显示。这只证明本次 Windows 私有 B 场景；带页脚的载体、EXE、向导及激活后真实快捷方式重开必须各自验证，不能沿用此结果或声明其他 DPI/多显示器已实际验证。

相对下述 b153 锁，23 项材料仍只有 `application.zip` 与 `wheelhouse-source/wheelhouse.json` 改变，其他 21 项逐字节一致。运行时 `95b8707`、其 raw source-lock 来源及 `producer_raw_artifact_recovered=false` 均保留。本次原应用 ZIP 完整复制，不重新打包或改写其中的应用身份。完整 v8 与 UA01–UA15 用户验收尚未通过，`ready_for_user_acceptance=false`。

### 历史 b153 首用界面应用材料

以下保留前一批准应用和它当时取得的结果；旧 b153 原件以及后续 9cc 载体原件不作为当前工作区定位修复的凭据。

前一锁的应用来自 [Windows 私有离线安装 run 48373384411](https://github.com/www1350/maple-vision-platform/actions/runs/48373384411)，job `148551423551`、attempt `1`，准确源提交 `b15372ef2b722617ca39acde44f975073078795c`，tree `88ff114c0c66271055e4249e2be8fbaebe9eed65`。该次执行实际完成离线安装、正常停止、保留数据重开、程序移除及同代码重新安装；原驱动持有进程退出码为 `0`，没有请求 terminate/kill。

| 原件 | 字节数 | SHA-256 |
| --- | ---: | --- |
| artifact `16322650678` | 56,162,209 | `cb4e918cc194ce309e879fbcda7299f5793cc77d320266578c09a0305895c712` |
| 完整原应用 ZIP | 1,041,335 | `ed9b0001c9e48dd38d1d939ff6cfc7515c497f50eb225f99f9b985be058897d8` |
| 应用 manifest | 6,938 | `480bd356ebfdbb4f3b284df6aba2d73964a6cb431146d640f14819becaaa08d0` |
| `0.16.0` 应用 wheel | 874,918 | `2f168af2eb64e9b2ff175716600286c2c6c5dd160e6dd250cc3953ac1e6c0001` |
| 离线依赖 manifest | 41,917 | `4cec6e9b2ab9d23df3e4c9503b51faf3228560d79c1bda14740eb6ce9383edf9` |

原 artifact 的 4,136 项、68,587,752 展开字节已全部读到 CRC EOF，并复算长度、SHA 和 Git blob；原 manager evidence 的 4,030 项和 wheel 的 138 条 RECORD 也分别核对。安装报告原 SHA 为 `cbd31fff2280e394cdfae70942a855e9c40d9170d35a2c6a7eab02498d09df37`，独立驱动退出收据 SHA 为 `77f5edd933b53a9c91dfc32b2ebf2743405905418e18cb9dcc1078295f752998`。

相对前一 c8 批准锁，23 项选定输入只有 `application.zip` 和 `wheelhouse-source/wheelhouse.json` 改变；其余 21 项路径、长度和原始摘要相同。新窗口提供正式内置包入口、离线首用说明和滚动方案区域；载体必须与这份新应用配对。运行时仍为下述 `95b8707` 原件，raw source-lock 来源与边界保持不变。本节仅记录应用组件及批准输入；对应载体、EXE、向导和激活后真实快捷方式重开的新结果各自记录在 PR，不能由应用安装通过代替。

### 历史材料基线

以下保留最初 `d054605` 集成材料及当时结果；它不是当前锁中的应用身份。后继 c8 材料与激活验证记录见 [已安装档案激活](INSTALLED_PROFILE_ACTIVATION.md)，旧原件和失败仍保留。

| 角色 | 固定原始工件 | 完整 ZIP 字节 | SHA256 | 完整成员/展开字节 |
| --- | --- | ---: | --- | --- |
| 原私有应用安装材料 | run `46866294234`，job `143408450170`，artifact `15596339449` | 55,992,534 | `716df24e121bb86f7be6df61506dc1e7beaa5fea751ff5e3e5a1aa96612b5958` | 4,108 / 68,339,231 |
| 原私有 CPython 材料 | run `46675718297`，job `142742882596`，artifact `15502914063` | 38,778,546 | `67596f69dbc880909ffa45fa0dbaae80e8a46e8b6605fbc50a3d37681a9fba98` | 262 / 52,029,416 |

前者固定源为 `d05460553939fd1b7b1547e0d7a69211a2f6939c` / tree
`514177bc8aba586066e6b912ff629b3efcb1c31c`；后者为
`95b8707f44f0a3ef0751cbf5fc7719ae79f19a1f` / tree
`38363893b63e23ad7d0ba6c9ee028c0b4ada2049`。仓库及 head 仓库均为
`www1350/maple-vision-platform`，repository ID `1469916625`，两次 run attempt 均为 1。
这些是已经关闭的组件来源，不是新载体工作流的执行结果。

私有原件里只选择 23 项输入：完整原 B ZIP、完整 20 项 wheelhouse、原始
`runtime-source-lock.json`、对应 `runtime-reuse-lock.json`。选择路径、目标相对路径、
长度和 SHA 均逐项写在锁中。其他 4,085 项仍完整读到 CRC EOF、核 size/SHA/Git blob，
保留清单但不展开至新载体输入目录。运行时原始工件的 262 项同样全部复核，既有组装器
之后再从其中完整核验并展开 5,518 项、95,211,402 字节的原 Python 文件。

### 集成应用来源复验

原始应用 ZIP 内的 manifest 和专用安装报告均记录干净 checkout `d054605` 与上表 tree。该次 Windows 工程验证完成实际离线安装、程序移除、重新安装及保留数据重开。安装报告 SHA-256 为 `20aaf8a6d9200fda770bb92fbf39b32103532fa25f5578f24d98c80c803b4068`，持有进程自然退出报告为 `c05cfb98be0e5a289f3f1e20052fd3d1b7a73508d13b0f40b7a785870f89bced`。[Windows 原生安装记录](https://github.com/www1350/maple-vision-platform/actions/runs/46866294234/job/143408450170)

实际 wheel SHA-256 为 `5de72f1a40fe2452c640462d4d169ceabefc55f32d7e87cdf48a1df028901020`。相对更新前锁中的 `e9abe0a` 应用，23 项所选材料只有 `application.zip` 和 `wheelhouse-source/wheelhouse.json` 的实际字节改变，其余 21 项的路径、长度和 SHA-256 均相同。[更新前批准锁](https://github.com/www1350/maple-vision-platform/blob/d05460553939fd1b7b1547e0d7a69211a2f6939c/engineering/private-carrier-materials-v1.json)

本轮只更新外层载体的批准输入，完整复制这次原件中的应用 ZIP，不重建或重新标记应用；应用身份仍为 `d054605`。运行时来源仍为上表 `95b8707`，raw source-lock 的来源限制不变。本轮组装和外层入口属于新的工程候选，必须取得各自实际结果；此前版本的入口结果和本次应用组件安装通过都不能替代它们，也不改变完整交付与用户验收状态。

### 原始换行与 source-lock 来源

原 private artifact 中的 reuse lock 是 **1,983 字节 CRLF**，SHA256
`f645aca253e0f7e855147cc9baf0554d1178935aa515582eb55f26f7698205a5`。
它与 Linux checkout 中 1,928 字节 LF 文件 JSON 内容相同，原始字节不同。准备器原样复制
CRLF 文件，后续 builder 的批准 SHA 使用 `f645…`；不会重序列化、换行规范化，或将旧
Linux 被动载体的 ZIP SHA 当成新 Windows 构建结果。

原始 source-lock 为 3,350 字节，SHA256
`7ecc2e1e0e103e920098ef4e56f5e395ba5490e070045d2c495a4d6eaab61709`。
它来自原私有应用消费者已经保留的 checkout 字节副本，与批准 producer 的 raw identity
匹配。其来源记录为 `private_consumer_artifact_copy_matching_approved_original_producer_bytes`，
`producer_raw_artifact_recovered=false`。这不是从原 runtime producer artifact 中找到
原始 source-lock 的声明。原 canonical `material-lock.json` 仍是另一份材料，不能替换 raw 锁。

## 2. 两种明确区分的调用

默认未来 workflow 模式：

```powershell
python -I -B -X utf8 scripts/prepare_private_carrier_materials.py `
  --lock engineering/private-carrier-materials-v1.json --output <全新目录>
```

只读取 `GITHUB_TOKEN` 用于固定 GitHub API。分别核验固定 artifact、run、job 和 Git commit
资源，不使用分页列表或“最新”选择。真实整数排除 bool/float；逐项核验 repository/head
repository、run/attempt/job、head→tree、artifact ID/name/size/digest、expired=false，
以及原 run/job 的 completed/success。原 API JSON 保留，来源字段错误在下载前失败。
API 核验不替代随后对原 ZIP 的完整批准 SHA 检查。

本地被动模式必须同时提供两份明确原件：

```powershell
python -I -B -X utf8 scripts/prepare_private_carrier_materials.py `
  --lock engineering/private-carrier-materials-v1.json --output <另一全新目录> `
  --private-artifact <原私有安装artifact.zip> --runtime-artifact <原运行时artifact.zip>
```

本地模式没有 API 或下载，报告明确 `acquisition_mode=local_approved_original_bytes`、
`official_metadata_checked=false`。它以冻结批准锁和实际输入字节为依据，不能冒称本次查过
官方远端状态。两个模式都不执行包内 Python、应用、wheel、安装器或业务任务，不联网 pip
安装依赖，也不重新构建 runtime。

下载复用原 `prepare_private_player_runtime.download_artifact` 的限长/SHA 流式校验。
新层只在本工具持有的独立 helper module 中，为 storage opener 加上最多四次重定向：
每跳均须 HTTPS、无 URL 凭据、无 fragment、无非 443 端口；不转发 Authorization。
GitHub API 本身禁止重定向。包装在 finally 恢复，既有 helper 源文件不改。
报告和错误摘要不保存 signed URL 查询或 token。

## 3. 路径、配额和失败保留

所有输入和输出祖先必须是普通路径；拒绝链接、reparse、硬链接文件及 `..`。
输出须为 checkout 外的全新目录，不能覆盖输入或重用前次失败目录。文件使用独占创建，
目录身份和每个已写文件实际字节在结束前再次核对；输入在读取前后保留完整同 API stamp，
跨 path/fd 校验复用已修复的严格 reader。实际读取按已观察长度，不为每个小文件预分配
64 MiB 配额。路径换 inode、字节变化、增删或额外文件均失败。

完整 ZIP 检查保留原始 `orig_filename`，拒绝 NUL 截断、反斜杠、非 NFC、绝对/遍历路径、
大小写别名、隐含目录与文件碰撞、链接/特殊类型、加密和非支持压缩方法。Windows 设备别名
包含 COM/LPT 的 `¹²³`、`CONIN$`、`CONOUT$`、`CON .txt`，单独 `.` 也被拒绝。
这些规则作用于全部原始成员，包括未选择展开的成员。

每 ZIP 压缩字节上限 64 MiB、展开上限 160 MiB，两个 ZIP 展开合计上限 256 MiB；
每 ZIP 至多 5,000 文件，并另外强制与锁中精确 count/expanded bytes 相等。单份生成 JSON
上限 4 MiB，准备输出总量上限 144 MiB、最多 64 文件。选定成员仍有精确逐项长度和 SHA。
这些工程配额没有改变旧 CI 收件组的 192 MiB 上限。

准备输出固定布局：

```text
output/
  approved-material-lock.json
  private-artifact.zip
  runtime-artifact.zip
  inputs/application.zip
  inputs/runtime-source-lock.json
  inputs/runtime-reuse-lock.json
  inputs/wheelhouse-source/...
  official/                         # 仅实际 API 模式
  source-inventory/private-installation.json
  source-inventory/runtime-component.json
  preparation-report.json           # 完成
  preparation-failure.json          # 失败时尽力独占保存
```

失败目录、已下载原 ZIP、部分选择材料和原失败均保留；不清空后重试，不删除任何旧证据或
用户数据。保存失败报告本身失败时将错误附于原异常，不用保存错误替换原异常。不得仅取
留下的成功报告绕过本次真实非零退出码。

## 4. 专用原生入口 workflow

`private-carrier-entry.yml` 匹配分支
`feature/private-carrier-entry-*` 的 push。主机 Windows 2022，build-host Python 3.12.10；权限只读 contents/actions。
这份文件的存在不表示已执行 CI。

准备和被动组装之后，载体已经处在本次固定目录。工作流只以已知
`MapleVision-Private-Preview/runtime/python.exe -I -B -X utf8` 运行外部 observer/driver，
不从报告拿解释器或任意路径，不借 PATH/system Python 启动应用。批准组件 SHA 来自工程锁；
原始 reuse 锁使用准确 CRLF SHA。实际 manifest SHA 从已知组装路径读取，并由原生 driver
继续核验完整载体。

observer 总界 1,800 秒、退出界 120 秒、trace delay 15 秒；native step 35 分钟。
job 90 分钟，材料准备 10、组装 15、源码复读 3、always upload 10；checkout/setup/post
仍有明确余量。时间预算为有限保全窗口，不保证外部取消时完整上传，也不延长产品业务
deadline 或把强制终止当自然退出。

当前原生 driver 的合同为：

```text
verify_private_carrier_entry.py --carrier ROOT --manifest-sha256 SHA
  --forbid-checkout CHECKOUT --output FRESH_EVIDENCE
```

scope 是 `private_carrier_actual_CMD_entry_engineering_candidate`，原报告为
`private-carrier-entry-report.json`。首开、重复启动拒绝、正常重开、四个损坏档案拒绝及还原后重新打开的全部八次入口必须
由真实 Windows 执行和 held-Popen 自然退出证明。打印 true、作者 Linux fixture、准备器
通过以及原私有安装组件成功都不能替代这个结果。

always upload 只收新 carrier ZIP、组装/准备报告、完整原 ZIP 清单与官方元数据、原生和
observer 输出、源码前后收据。不会再次夹带已下载原 ZIP、展开 runtime 或整个 checkout。
未来接收这个专用工件需要独立 448 MiB 上限；不能修改旧 CI 组上限或暗中继承旧资格。
源码记录明确区分 Windows raw hash/Git blob 与 checkout 规范 Git 对象，禁止把 CRLF raw
字节冒称等于 Git blob 原文。

## 5. 验证范围

新增专项只使用作者构造的惰性 ZIP/文件和网络边界替身，检验所有成员读取、CRC、选择集合、
字节/路径替换、链接、配额、typed provenance、失败保留与重定向边界。它们不执行 Windows
runtime。若另外运行实际批准原件的本地被动准备，需给出独立新目录、实际 exit code、前后
输入身份和精确结果收据；不能将 fixture 通过填入该栏。真实新外层 Windows 门禁以及
clean-machine 资格，在取得各自实际结果前仍未验证。
