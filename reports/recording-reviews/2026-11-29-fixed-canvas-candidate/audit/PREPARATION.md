# 固定来源画布 v3：保存结果独立数值审计

当前目录已准备审计源码，尚未执行实际候选结果审计。准备阶段没有读取候选 RUN，没有模型加载、训练、推理、生产评分或旧试验重评分。`preparation.json` 只证明源码与静态输入核对通过，不是结果验收回执，也不表示模型通过开发门槛。

## 冻结身份

- 实验实现提交：`b1a5bbe8ccc504756d7f3ac976460e86b3c0d259`。
- 实验树：`b036df14b26b5fec2015204785aa54b8405c3071`。
- 协议相对路径：`reports/recording-collections/2026-11-29-fixed-source-canvas-v3/candidate-protocol.json`。
- 协议 SHA-256：`6cf09476f4281c6090c807441361868531e3b8d067e29eda50a4affe5e70f725`。
- 启动前 preflight SHA-256：`310299816e876b667b2e675a41957bc6076545fa9b096e06d623e527fcde85d6`。

审计使用上述冻结 checkout 的 84 项登记源码与原参考文件。不得用之后修改过的交付源码替代。原始两段视频来源分组、24 张选中视图、84 个框、17 份参考、原标签与阈值保持冻结。输入契约为 `project_canvas320_v1`：原 ROI 像素以 1:1 放入居中的 320 方形常量画布，只做一次 Pillow BILINEAR 到 512 的缩放。

## 审计实现

- `audit_canvas_candidate_result.py`：完成通知门闩、原始文件哈希与清单、17 份保存基准报告重算、37 阶段调用记录、六项总门槛及每验证参考四项检测门槛。
- `stored_metric_helpers.py`：独立 IoU 匹配、空间配对、完整/部分参考分母和 legacy 保存轨迹兼容性计数。匹配、配对、评分与 legacy 算法 AST 已与上一轮审计比对，不读取上一轮结果作为预期分数。
- `canvas_input_audit.py`：从原整数框和原 PNG 重建画布、512 RGB、float32 CHW、原精度标签；核预处理、实际网络入口和指标目标保存记录，以及五文件模型封装。模型入口为 `model/recording-model.json`，原 ONNX 元数据为 `model/onnx-manifest.json`。
- `prepare_audit.py`：只读源码与已存在的冻结输入，核语法/导入边界、24 张画布与 84 个目标，并验证缺少完成通知时在读取 RUN 之前退出。

实际数值审计必须等待负责运行的根代理明确通知唯一 RUN 已完成，并提供原 `summary.json` 的 SHA-256。完成通知 CLI 门闩在 RUN 路径解析、检查或读取之前生效；输出必须是仓库和 RUN 以外的新文件，拒绝覆盖已有文件。

## 完成通知后的单次运行

以下变量由执行者设置为实际冻结 checkout、原始已完成结果、启动前 preflight 和全新输出文件；没有提供真实通知 SHA 时不得执行。

```bash
PYTHONDONTWRITEBYTECODE=1 python audit_canvas_candidate_result.py \
  --repository "$FROZEN_REPOSITORY" \
  --run "$COMPLETED_RUN" \
  --preflight "$FROZEN_PREFLIGHT" \
  --output "$NEW_AUDIT_OUTPUT" \
  --notified-summary-sha256 "$NOTIFIED_SUMMARY_SHA256" \
  --completed-result-notification-received
```

只有标准库、Pillow 和 NumPy 是审计依赖。审计不导入项目模块、Torch、Ultralytics、ONNX 或 ONNX Runtime。权重和 ONNX 文件仅读取字节哈希，不反序列化；不重新运行导出 smoke、检测、跟踪或项目评分命令。

## 数值分母与成功字段

训练 14 张视图包含 21 个人体、21 个文字组和 21 个完整配对。开发验证 10 张视图包含 20 个人体、22 个文字组，其中 7 张具备完整配对覆盖，共 10 对；另 3 张配对部分覆盖。部分配对不记成功，也不因配对分母为零而让其四项检测指标自动失败。六项聚合指标和每个验证参考的四项检测指标均使用冻结的 0.9 门槛，precision 没有预测时保持 `null`，不替换为零或一。

200 轮训练应保存 800 次实际优化器更新，训练、逐轮验证、最终验证分别观察 2,800、2,000、10 张次。37 个导出后检测阶段共 895 次 `RecordingCanvasDetector.detect` 已完成调用；这不是全局模型 forward 次数。所有值均由保存记录与逐帧数据核对，不预设模型分数或门槛结果。

legacy 窗口保持 85 帧：全窗 60 帧可见、25 帧不确定；锚点 2231 之后为 48 帧可见、25 帧不确定。两套可见分母分别报告。不确定帧不会计入目标召回。它们只是旧的可见范围兼容性参考，不建立新身份真值。

结果 schema：

| 字段 | 含义 |
| --- | --- |
| `kind` | `independent_saved_canvas_candidate_result_audit` |
| `audit_passed` | 原文件、逐帧数值与保存回执一致性审计是否通过 |
| `development_screening.passed` | 模型是否通过冻结的开发筛选门槛，与审计一致性分开 |
| `provenance.protocol_sha256` | 本次原协议真实 SHA-256 |
| `provenance.summary_sha256` | 通知后的原完成结果真实 SHA-256 |
| `run_files_sha256` | 全部原 RUN 文件，包括 `summary.json`；相对路径到 SHA-256 字符串的映射 |
| `run_files_sha256_digest` | 上述完整映射的规范 JSON 哈希 |
| `audit_code_sha256` | 实际执行的三份审计源码哈希 |

报告不声明查看器 index/catalog 已验收。数据清单与所有读取文件在结尾重新核对，并检查脚本执行中未变化。

## 证据边界

审计独立重算保存检测的 TP/FP/FN、完整配对及门槛，不重新观察模型。训练步数与实际输入入口来自冻结实现保存的事件记录，不能等同审计现场目击了训练。目标张量的原始字节没有另行保存；审计核原整数目标、派生标签和所有样本/观察计数绑定，并保留原生目标检查的测量声明，不夸大为重新读取了那些未保存的张量。

两段原片此前都已被观察，开发筛选即使通过也不构成独立会话留出、全画面识别、多人主角身份、动作效果、游戏客户端任务或产品发布验收。输入改动后的分数差异本身不能独立证明失败或改进的因果来源。
