# 本地验收记录（D07）

这是 [统一验收计划](USER_ACCEPTANCE_PLAN.md) 中 D07 的记录后端，供后续工作流调用。它读取现有 [v1 机器计划](../engineering/user-acceptance-v1.json)，保存计划、版本与环境绑定、开发方评估和用户原文选择，并可导出本地 JSON。

**当前不邀请用户验收，也不要求用户操作。** 后端已有下述开发 CLI，后续增量已接通[中文验收界面、HTTP 服务及有界本地反馈预览](ACCEPTANCE_WORKBENCH.md)。完整发布资格验证器和实际任务的完整自动素材接线尚未完成。账本自身没有模型、游戏输入或网络调用。所有返回和导出中的 `ready_for_user_acceptance` 始终为 false；登记齐全不能打开用户验收。

## 记录什么

每个账本固定保存完整计划的原始 UTF-8 内容、解析值与原始字节 SHA-256，以及不可变的 `binding`。计划的 D01—D10、G01—G10、V01—V10 和 UA01—UA15 全部保留，创建时均为 `not_run`，没有自动填写的实际结果。

绑定包括以下五项：

| 字段 | 内容 |
|---|---|
| `release_configuration` | 完整保留机器计划同名对象的每个字段，包括 release_id、source_commit、package_identity、模型/内容/运行时、支持矩阵和协议身份；未知值保持 null 或空列表。 |
| `environment` | 调用方实际采集的环境快照；底层默认草稿为 null，工作台采集本机事实，不虚构支持的 Windows、客户端或硬件。 |
| `support_combination` | 本次实际使用的支持组合快照，尚未确定时为 null。 |
| `window_identity` | 相应窗口身份快照，尚未确定时为 null。 |
| `key_profile` | 相应确认键位档案，尚未确定时为 null。 |

`package_identity` 在有实际包时使用 `{"name": "...", "sha256": "...", "bytes": 123}` 的结构。SHA、字节数和源提交由开发工作流自动取得，普通用户不负责核算。该后端验证字段和文件关联，不验证包是否真正通过发布测试。

绑定创建后没有修改接口。换包、换环境或换计划须创建新的账本，不继承旧通过记录。返回值是独立快照，修改返回字典不会改写已保存的计划、绑定或历史。

## 开发结果与用户选择分开

| 记录类型 | 接受的值 | 语义 |
|---|---|---|
| D/G/V 开发评估 | `not_run`、`passed`、`failed`、`blocked` | 调用方记录的评估结论；不是经过本模块验证的发布准入。 |
| UA 用户选择 | 符合、不符合、无法判断、未执行 | 只接受这四个中文原文，分别保存为 passed、failed、unknown、not_run。 |

机器测试或 CI 结果不能写入 UA 条目；开发记录也不能使用 UA 编号。“无法判断”不会转换成通过。

非“未执行”的用户记录要求调用方明确传入 `user_confirmed=True`，且绑定已有 release_id、源提交、包身份和环境。布尔值必须真实为 true，不能用数字 1 或字符串代替。这是调用接口的明确确认合同，**不是人类身份认证**；后续界面只能在用户主动提交选择时调用，不能由自动任务代填。当前实现测试使用明确标注的人工构造数据，没有登记本用户的验收成绩。

记录 passed 至少需要一份本地证据。failed、blocked 或 unknown 要求说明文字或失败详情；没有日志的早期失败仍能保存。失败详情结构为 `code`、`message`、`blocking`。新一轮复验只会追加记录；旧失败及其绑定保留，不因后来通过而被删除或自动认定已关闭。

## 接口

入口为 `maple_vision.acceptance_ledger.AcceptanceLedger`：

| 方法 | 用途 |
|---|---|
| `AcceptanceLedger(root, plan_path)` | 使用独立的 `root/acceptance.sqlite`，加载并校验现有 v1 计划结构。 |
| `create(binding=None)` | 创建未执行账本；省略 binding 时保持计划中的全部未知值。返回完整快照。 |
| `get(ledger_id)` | 读取一致的数据库快照，检查历史链和证据当前身份。 |
| `record_developer_result(ledger_id, item_id, status, *, expected_revision, evidence=(), note="", failure=None)` | 追加一个 D/G/V 评估。 |
| `record_user_result(ledger_id, case_id, choice, *, user_confirmed, expected_revision, evidence=(), note="", failure=None)` | 追加一个明确的 UA 选择。 |
| `export(ledger_id, output, *, expected_revision=None)` | 以不覆盖方式原子写出本地 JSON；可限定 revision，返回路径、SHA、字节数和快照 revision。 |

结果包含 `ledger_id`、`revision`、完整 `plan_snapshot`/`plan_raw_json`、`binding`、`history`、分开的 `developer` 与 `user_cases`、`recorded_failures`、`evidence_issues` 和 `readiness`。更新必须提供上次读取的 `expected_revision`；两个调用方基于同一版本提交时，只有一个能成功，另一个收到 `AcceptanceConflict`，须重读后决定是否再提交。

每次追加和 revision 更新在同一个 SQLite 事务中完成。中途存储失败会同时回滚两者；读取使用一致的事务快照，不会拼接两个数据库版本。没有删除或覆盖历史记录的公开接口。

### 已实现的开发 CLI

以下四个命令供开发者与后续工作流使用，**不是当前用户需要执行的操作**。每个命令都显式指定工作目录 `WORKSPACE` 和机器计划 `--plan PLAN`；`PLAN` 可使用仓库的 `engineering/user-acceptance-v1.json`。

| 命令格式 | 行为 |
|---|---|
| `maple-vision acceptance create WORKSPACE --plan PLAN [--binding BINDING_JSON]` | 创建未执行账本并返回 JSON。省略 binding 时保留计划全部未知值；指定时读取完整绑定对象。 |
| `maple-vision acceptance show WORKSPACE LEDGER_ID --plan PLAN` | 读取完整快照、当前 revision、历史和证据状态。 |
| `maple-vision acceptance record-developer WORKSPACE LEDGER_ID ITEM_ID STATUS --plan PLAN --expected-revision N` | 追加 D/G/V 开发记录。STATUS 仅为 not_run、passed、failed、blocked；N 使用最近读取的 revision。 |
| `maple-vision acceptance export WORKSPACE LEDGER_ID OUTPUT_JSON --plan PLAN` | 原子创建本地 JSON 导出，不覆盖既有输出；返回文件 SHA、字节数与 revision。 |

`record-developer` 可重复使用 `--evidence 相对文件名`，并接受 `--note 说明`、`--failure FAILURE_JSON`；证据相对于 WORKSPACE，失败 JSON 使用 code/message/blocking 结构。命令没有 `record-user` 或签发 ready 的入口，不允许开发命令替用户填写“符合”。遇到 revision 冲突须先重新 show，不能自动重试覆盖别人的记录。

### 开发侧最短示例

以下示例从仓库目录运行，只创建未执行草稿并登记目前真实存在的界面阻塞。它不是用户需要执行的命令，也不会生成用户成绩。

```python
from pathlib import Path
from maple_vision.acceptance_ledger import AcceptanceLedger

ledger = AcceptanceLedger(
    Path("workspace/acceptance"),
    Path("engineering/user-acceptance-v1.json"),
)
draft = ledger.create()
assert draft["binding"]["release_configuration"]["package_identity"] is None
assert draft["binding"]["environment"] is None

updated = ledger.record_developer_result(
    draft["ledger_id"],
    "G08",
    "blocked",
    expected_revision=draft["revision"],
    note="完整发布资格和实际任务自动证据接线尚未完成。",
)
receipt = ledger.export(updated["ledger_id"], Path("workspace/acceptance-draft.json"))
assert updated["ready_for_user_acceptance"] is False
```

未来对实际包建立新账本时，调用方从 `draft["binding"]` 的独立副本出发，在 `release_configuration` 内填入真实 release_id、source_commit 以及包的 name/sha256/bytes，填入实际采集的 environment 等，再调用 `create(binding)`。其余机器计划字段必须保留，不能用精简对象替换完整的 release_configuration。没有实际值时继续保留未知，不能为通过结构检查而编造环境或参数。

## 证据与导出边界

`evidence` 是相对于账本 root 的本地文件名列表。调用方先保存真实证据，再登记；本模块记录每份文件的路径、字节数和 SHA-256。禁止绝对路径、`..`、反斜杠/驱动或 ADS 写法、目录符号链接和文件符号链接，以及把可变数据库本身当作证据。每次记录最多 16 份文件，单份最多 16 MiB、总计最多 64 MiB；这些是记录接口的资源限制，不是产品硬件或质量门槛。

证据应使用不会覆盖旧内容的独立文件名。若同一路径的内容后来被替换或删除：

- 原始 verdict 和失败历史仍可读取，不删掉旧记录。
- 受影响记录的 `effective_status` 为 `evidence_unverified`，不再计为有效登记通过。
- `evidence_issues` 指明受影响的 revision 和文件；导出会拒绝，避免把缺失或变化的证据标成已核验。

一次读取按每个相对路径取得一个字节快照，并与全部历史引用比较，不能用同一路径在不同时间的两个内容同时满足旧记录和新记录。

导出的 JSON 包含完整计划原文、绑定、全部记录和证据清单，以及快照内容摘要。文件先写临时文件，再以不覆盖方式发布；已有输出保持原样。**该 JSON 不复制证据原始字节，不是 D08 失败素材 ZIP**，也不会上传或自动分享。[独立反馈流程](ACCEPTANCE_WORKBENCH.md)已能处理选定的已登记图片／文字，完整实际任务和录像素材接线仍待完成。

记录 SHA 链用于发现不一致、意外改写、删行和错误关联，不提供外部签名或可信时间戳。能够修改数据库并重算全部内容的人仍可伪造一套自洽记录；本模块不把这种本地一致性当作真实用户身份、真实效果或发布证明。

## 就绪账目

`readiness.developer_records_complete` 仅表示 D/G/V 最新记录全部登记为 passed，且对应文件当前匹配。它不检查这些证据是否足以证明真实模型、实际客户端、全部支持组合、控制权或完整 v8 能力。

`readiness` 会列出尚未完成的开发项、尚缺的绑定字段及变化的证据。它始终保留阻塞 `release_qualification_validator_not_implemented`，同时返回：

- `ready_for_user_acceptance=false`
- `user_action_required_now=false`
- `release_qualification_validated=false`
- `default_invitation_scope="full_v8"`

即使开发记录全部 passed、CI 成功、首条路线成功，甚至所有 UA 都被记录为“符合”，这个后端也不能签发 ready。真正发布资格必须由另一个有实际证据校验的流程接入；本增量没有实现那个流程，也没有改变统一交付时机或原验收计划状态。

## 验证范围

聚焦测试使用实际机器计划及临时文本证据，验证默认状态、显式确认、失败与复验历史、完整字段绑定、跨进程保存、并发冲突、事务中断、计划删节/漂移、记录和证据变化、路径约束及不覆盖导出。它们是 D07 工程验证，不是用户验收、Windows 安装验收、模型准入或真实客户端任务结果。
