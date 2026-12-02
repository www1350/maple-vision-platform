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
