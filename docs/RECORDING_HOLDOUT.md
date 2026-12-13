# 录像留出集隔离预检

此开发入口对应统一验收计划的 B03 与 G02。在运行模型之前，用已冻结的分组清单核对本地**已导入录像**。程序校验全部规范 PNG 和原图 RGB，不读取人工答案、不运行模型、不回放任务、不写验收记录。输出只覆盖清单内的窗口。

## 准备清单

逐项登记本次训练、开发验证及留出测试涉及的所有导入窗口。按实际拍摄会话填写 `capture_session`，给相关场景统一分配 `scene_group`。同次拍摄切出的不同文件要共享会话标识。相关的重复录制、导出、转码及相邻片段要在冻结前人工核对、合并分组。导入目录的 `session_id` 是窗口清单哈希，不能用它自动划分拍摄会话。

以下示例仅展示字段。将四个哈希占位符换成实际的 64 位小写十六进制值。使用与本机路径、角色名无关的代号，限 1–64 个小写英文字母、数字、下划线和连字符，首字符为字母或数字。

```json
{
  "schema_version": 1,
  "kind": "recording_holdout_plan",
  "domain": "authored_fixture",
  "windows": [
    {
      "window_id": "dev1",
      "split": "val",
      "capture_session": "capture1",
      "scene_group": "scene1",
      "source_sha256": "<来源一>",
      "manifest_file_sha256": "<清单一>",
      "development_exposed": true
    },
    {
      "window_id": "future1",
      "split": "test",
      "capture_session": "capture2",
      "scene_group": "scene2",
      "source_sha256": "<来源二>",
      "manifest_file_sha256": "<清单二>",
      "development_exposed": false
    }
  ]
}
```

- `source_sha256` 原样取自各目录的 `manifest.json`。真实录像声明 `game_recording` 仅接受完整 MP4 文件指纹。自制工程样本声明 `authored_fixture`，允许 PNG 目录，其来源指纹只绑定本次选取的文件。
- `manifest_file_sha256` 是该 `manifest.json` 原始字节的 SHA-256，包含换行。冻结整个计划文件后，将其原始字节 SHA-256 另行登记，复核时传入登记值。
- `development_exposed` 表示原片是否已用于开发、训练、选模或调参。有过使用或历史不明的来源不能进入 test。程序另行拒绝[已知开发原片Ⅰ、Ⅱ](../reports/recording-collections/2026-11-30-semantic-counterexamples/assignment.json)的 SHA-256 进入 test，即使声明未使用或仅截取了新窗口。

## 执行与判断

在安装包或源码环境中，从开发终端执行。每个窗口绑定一次，实际目录路径不写入冻结计划。以下为自制样本的最短调用。

```sh
python -m maple_vision.recording_holdout plan.json --plan-sha256 REGISTERED_SHA256 --window dev1 recordings/a --window future1 recordings/b
```

真实录像 `game_recording` 必须按完整原片的 SHA-256 逐一提供本地文件。同一原片的多个窗口只传一份原片。自制样本可省略原片，也可显式核对其中的全部 MP4。以下为两份不同原片的调用示例，将摘要占位符替换为预先登记的值。

```sh
python -m maple_vision.recording_holdout plan.json --plan-sha256 REGISTERED_SHA256 --window dev1 recordings/a --window future1 recordings/b --video SHA256_A originals/a.mp4 --video SHA256_B originals/b.mp4
```

核验时按最多 1 MiB 一块流式读取每份完整 MP4，单份上限 2 GiB。程序拒绝缺失、额外或重复的绑定、链接、目录联接、哈希错配及检测到的文件变动。核验不解码原片。回执的 `verified_video_hashes` 记录实际核验的文件摘要及字节数，不含路径。即使 `source_videos_reverified=true`，也仅表示原片文件哈希一致，`video_pixels_compared_to_import=false` 表示未核对原片解码结果与导入帧的逐像素对应关系。

接受 2–32 个窗口，须含 test 和至少一个 train 或 val 窗口。任意两个分组跨 train、val、test 复用同一来源、拍摄会话、场景组或同尺寸同 RGB 的完整帧均会报错。相同原片在同一分组内可用多个窗口，必须给出一致的拍摄会话，且绝对源帧号不得重叠。原片不同但帧号相同允许通过。程序在返回前再次核对输入。

成功时标准输出为 JSON，包含计划指纹、各窗口的来源和起始帧、每组的来源数、拍摄会话数、场景组数及帧数。缺失组显示零。失败时进程以非零状态退出，不输出成功回执。保留原失败后另行登记改动。

`declared_split_checks_passed=true` 仅说明本次列出的数据没有命中上述冲突。程序没有验证人工声明，也不能自动发现未登记来源、近重复、裁剪、重编码与不同场景标签下的相关片段。后续仍需独立复核历史使用、授权和场景分组，冻结标注、模型、指标及预算后再做独立评测。当前 `independent_holdout_claimed=false`，G02 与用户验收状态保持不变。
