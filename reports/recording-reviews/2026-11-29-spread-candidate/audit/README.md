# Spread v2 独立数值审计

该目录的结果审计只在根代理明确通知本轮唯一候选已完成后执行。脚本先检查 `--completed-result-notification-received` 门闩，再访问 RUN；必须指定一个尚不存在且位于仓库及 RUN 之外的输出文件。

准备期间的 `audit_protocol.py` 已独立核对冻结协议、预检回执、原始参考、集合、规范输入及 17 份投影。其 `protocol-binding-audit-final.json` 回执含私有读取路径，单独保留，不属于这份公开数值审计归档；结果审计不依赖该回执。第一次协议核对的脚本与回执亦单独保留；最终版本增加了明确的 24 个规范输入分母核对并通过仓库 Ruff 配置。

结果审计入口是 `audit_spread_candidate_result.py`，须与 `stored_metric_helpers.py` 放在同一目录。两者只使用 Python 标准库与 Pillow；不导入项目模块、不加载 ONNX 或 checkpoint、不调用模型、不调用生产评分或回放验证入口。权重、模型与预览仅核对文件字节哈希；源 PNG 与规范输入 PNG 会解码以核对 RGB/浮点规范输入身份。

## 审计范围

- 冻结协议、预检、79 份实现、原始参考和 RUN 的全部文件清单及 SHA；末尾重新核对全部读取文件、RUN 清单、协议、summary 和审计自身源码。
- 200 轮 CSV、每轮 4 次更新、总 800 次 optimizer/EMA 更新及原生保存回执；训练 2,800、逐轮验证 2,000、最终验证 10 次规范输入观察及每张输入的 RGB/float32 CHW 哈希。
- 17 份已存 benchmark 的逐帧预测与 tracking 绑定，独立以固定置信度 0.25、IoU 0.5 进行一对一匹配，重算 TP/FP/FN 和完整关联帧的空间配对结果。
- 训练 14 帧、21 个身体及 21 个文字组；开发验证 10 帧、20 个身体及 22 个文字组。验证配对分母固定为 7 张 complete 帧、10 对；3 张 partial 帧不被当作配对成功，也不因其单独配对指标为 null 而直接否定四项检测 gate。
- 37 个检测阶段的完整序列、源 RGB 与预测数量绑定，总 895 次已存完成调用；它不是全局底层 forward 计数。
- 六项聚合 gate，以及每个验证参考的身体/文字 precision/recall 四项 gate。
- 历史 85 帧保留全窗 60 张 visible 与 25 张 uncertain，以及 2231 锚点之后 48 张 visible 与 25 张 uncertain 的两个分母。审计直接重算可见范围兼容结果，不将其称为新身份真值。

## 完成通知之后的命令

以下各路径参数必须指向本轮已冻结的实际资料。`--repository` 需要含冻结协议及全部冻结实现/公开参考的仓库快照；仅有结果 ZIP 不等于该仓库，也不等于可训练资料包。`--preflight` 需要原始预检 JSON。`--run` 必须是本轮原始完成结果的完整、未改字节目录。可选的 `--notified-summary-sha256` 将显式通知中的 summary SHA 再绑定一次。

```bash
PYTHONDONTWRITEBYTECODE=1 python audit_spread_candidate_result.py \
  --repository "$AUDIT_REPOSITORY" \
  --run "$AUDIT_RUN" \
  --preflight "$AUDIT_PREFLIGHT" \
  --output "$AUDIT_NEW_OUTPUT" \
  --notified-summary-sha256 "$AUDIT_NOTIFIED_SUMMARY_SHA256" \
  --completed-result-notification-received
```

执行前已经按本仓库 `pyproject.toml` 运行 Ruff format/check；最终回执记录实际执行的两个源文件 SHA，不需执行后再格式化。审计输出是纯数值/身份记录，不含原始图像、权重、私有绝对路径或未来展示 catalog 声明。

## 回执契约与边界

顶层 `kind` 为 `independent_saved_spread_candidate_result_audit`。严格通过条件是 `audit_passed` 为布尔 `true`、`failures` 为空数组，并且 `provenance.protocol_sha256` 与 `provenance.summary_sha256` 分别精确匹配本轮原始协议和 summary。`development_screening.passed` 单独表示模型开发筛选是否通过，不能与数值/身份审计通过混用。回执不含 `index_sha256`。

原生训练计数依赖已保存的真实事件回执与 CSV；本次审计没有现场重新观察训练。AP 与原生 best checkpoint 指标仅原样保存并校验一致性；固定阈值的项目检测/配对指标由本审计独立重算。没有记录在现有回执中的精确 best epoch 不通过加载权重或猜测补出。两份原片均已反复用于开发，任何开发筛选结果都不能证明独立会话泛化、全场景识别、主角身份、动作效果或正式客户端可用。
