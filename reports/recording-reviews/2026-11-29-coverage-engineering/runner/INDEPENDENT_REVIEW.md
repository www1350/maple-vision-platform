# v4 Runner 独立只读审查

**审查通过，当前稳定快照无剩余具体阻断。** 独立只执行了 `tests/test_recording_coverage_case.py`：**61 passed、0 failed/error/skipped，pytest 报时 2.58 秒**。没有执行 native 空目标训练测试、真实视频评分或任何模型加载/训练/推理，也没有修改实现、旧 v3 或本轮协议。

本轮代码尚未提交，基线 Git commit 为 `02be17fa1507d7cedaed0af35c82111dcf1a932b`。接受对象由如下两个实际文件 SHA 标识；执行前后均匹配作者稳定快照：

- `scripts/verify_recording_coverage_case.py`：`819741c0c142cd13da4208208a60ec7f3886d0c69a575a9c7640fd64866be314`。
- `tests/test_recording_coverage_case.py`：`11c7f4d77736456a0e2d5bbe49af0dcfb16ef6a817a0b8e248ce780c623e9014`。

## 关键结论

| 范围 | 审查结果与实现位置 |
| --- | --- |
| 原 17 条选中参考 | `derive_contract`（207 行）逐字段保留旧来源、标注文件及 SHA、选中帧、ROI 和源窗口数；仅允许因新集合身份产生不同 projection SHA。 |
| II 验证分母 | 仍严格为 5 references、10 views、20 body + 22 caption、7 complete pair frames + 3 partial、10 reference pairs；旧阈值与配对范围不变。 |
| 旧 omitted 2 条 | `baseline_omissions`（375 行）和 `retained_omissions`（435 行）通过冻结 assignment 找到 `forest_i_000480`、`forest_i_001200`，保留原完整 metadata/specification、空 selection、reason、omitted frames 状态及 annotation/source-manifest 原 SHA。两条不进入训练、评分或 detect 阶段。 |
| 新参考及别名 | 仅限整个原来源 I/train；duplicate ID、同原片/帧/ROI 的选中别名、legacy 保留名与未知 omitted alias 均拒绝。生产 collection 验证还覆盖同源几何、PTS、RGB 声明一致性与 ROI 别名。 |
| 负例与 body-only | `reference_counts`（157 行）从实际选中 annotations 派生两类计数、empty/body-only/caption-only/both 状态及配对覆盖；两类均须 complete。`verify_report_denominators`（910 行）再检查保存报告分母。空指标保持 null，train diagnostics 不会成为验证通过依据。 |
| 训练与推理计数 | 预算为 `200 × ceil(train_views / 4)`；复用的严格 training validator 会核实际微批、optimizer、EMA、AdamW steps 与三阶段输入观察数。每条选中 reference 有 track/benchmark 两阶段，另加 3 个 legacy 阶段；调用预算按整个绑定源窗口计数。 |
| Legacy | ` _validate_legacy`（566 行）保留源 2220 开始的 85 帧与原标签/selection SHA，锚点 2231 后仍 48 visible + 25 uncertain。冻结 actor labels 也保留全窗 60 visible + 25 uncertain；没有把两套分母混写。 |
| 一次性执行 | 注册/检查不训练，实际 run 要求精确 protocol SHA 与唯一尚不存在输出目录。失败保留 attempt 并拒绝复用；唯一训练、一次 export、逐阶段计数及最后输入/训练文件重验保持。 |

根代理通过真实旧 collection 发现的初稿问题——误将 selected refs 与所有 metadata refs 强制等同——已经窄修。修订不是删除 omitted 参考或自动补 complete，而是对它们做精确保留；合同测试包含删除、改 annotation/source hash、选入训练、改 reason、补 complete、未知 omitted alias 等拒绝情况。

## 证据与限制

[review.json](review.json) 保存范围、来源哈希、实现定位和完整结论；[contract-tests.xml](contract-tests.xml) 是这次独立 pytest 实际生成的报告。测试启用 `PYTHONDONTWRITEBYTECODE=1` 和 `-p no:cacheprovider`，临时纯 fixture 放在本审查目录并在完成后移除，没有写仓库缓存。

61 个 pure 合同测试不证明真实 v4 输入已经通过，更不代表模型质量。实际 collection/canvas inputs、真实 zero-tensor 架构审查和 protocol 仍需分别核对。本审查没有读取或冻结尚未通知完成的 v4 输入/协议。

`review_files` 的 SHA 绑定不能由程序证明人工确实看过像素；根代理真实 final-ROI review 是事实基础，runner 不替人工完成 pending 标注。两个原视频均已被反复用于开发，不是独立留出。
