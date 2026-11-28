# 从原录像中的固定外观线索定位人物

**实验性功能，真实连续定位未通过。** 死亡之林Ⅱ两次已登记试验都仅命中校准帧，后续分别为 0/59 与 0/48。本接口用于复现实验及失败分析，尚不能作为已验收的真实域人物识别能力。

`FrozenCueDetector` 从人工复核的一张源帧中保存一个外观线索，例如短名字或稳定标记，在后续当前画面中搜索同一块纹理。它提供一个可复验的人物位置假设，供已有只读跟踪及[独立身份评测](ACTOR_EVALUATION.md)使用。

人物身体改变姿态、两人身体接近时，名字或标记可能仍能区分目标。这个方法不读取文字内容，不确认角色所有权，也没有训练一个通用人物检测模型。人物框是起始人物框相对于线索的固定偏移；姿态改变时，实际身体边界可能与投影框不一致，应由独立标签计为定位误差。

该定位器每帧至多返回一个 `player` 框；其他玩家、怪物、绳索和平台不由它检测。全图竞争峰检查也不能替代完整的多人身体检测。

## 使用方式

先完整导入一个有界原视频窗口，复核某一帧的人物框和线索框。两种框都采用原图整数、半开区间 `x1 y1 x2 y2`；下面坐标只是命令格式示例。

```sh
python -m maple_vision recording actor-cue artifacts/recording \
  --source-frame 300 --actor-bbox 100 100 124 132 \
  --cue-bbox 96 136 130 148 --reviewer reviewer --subject target-A \
  --output artifacts/actor-cue.json

python -m maple_vision recording select-actor artifacts/recording \
  --source-frame 300 --bbox 100 100 124 132 \
  --reviewer reviewer --subject target-A \
  --output artifacts/actor-selection.json

python -m maple_vision recording track artifacts/recording \
  --actor-cue artifacts/actor-cue.json \
  --actor-selection artifacts/actor-selection.json \
  --output artifacts/cue-tracking

python -m maple_vision recording verify-tracking artifacts/recording \
  artifacts/cue-tracking --actor-cue artifacts/actor-cue.json

python -m maple_vision recording benchmark-actor artifacts/recording \
  artifacts/cue-tracking --actor-cue artifacts/actor-cue.json \
  --labels artifacts/independent-actor-labels.json \
  --output artifacts/cue-identity-score.json
```

`--actor-cue` 支持 `track`、`verify-tracking`、`benchmark-actor` 和 `benchmark-movement`，不能与 `--model` 或 `--manifest` 同时使用。加载失败会报错，不回退到颜色基线。图形选人页仍只导出原有人物选择；本增量的线索框通过 CLI 指定，没有新增实时 Windows 输入或界面上的自动跟踪按钮。

`actor-cue` 可选 `--cue-config`，完整 JSON 如下。配置一旦用于评测，应随输入冻结；改变配置后不能继续验证旧回放。

```json
{
  "schema_version": 1,
  "min_score": 0.9,
  "peak_margin": 0.05,
  "min_texture_std": 3.0
}
```

## 匹配与弃权

算法版本为 `frozen-rgb-cue-ncc-v1`。对 RGB 每个通道去均值，使用 NumPy FFT 与积分图计算归一化相关系数，全图搜索，不使用逐帧坐标表、评测标签或上一帧的预测位置。模板在整个过程中固定，不从后续画面更新。

相邻候选线索框的 IoU 至少为 0.5 时归入同一匹配峰，再将最佳峰与其他峰比较。最佳分数须达到 `min_score`，且比其他峰至少高 `peak_margin`。竞争峰即使未达到最低分数，只要差距不够，仍导致弃权。分数表示纹理相似度，不是经过标定的身份概率。

这些情况不会返回人物框：

- 尚未到达人工确认的锚点帧；不能用未来模板给更早画面计分。
- 当前没有足够相似的线索，或存在相近的独立匹配峰。
- 根据线索投影的人物框超出画面。

构造时会拒绝低纹理模板、越界框和错误源身份。画面上限为 200 万像素，线索每边为 2–128 像素且面积至少 16 像素，FFT 网格最多 8,388,608 个位置。运行时尺寸改变或锚点帧的像素／时间不符会报错，不静默缩放。

**原有目标选择器的永久失效规则保持不变。** 线索消失后再次出现，独立检测器可以重新给出位置；但已因丢失而失效的 `ActorSelector` 不会自动恢复。本增量不能作为“遮挡后自动重识别”交付。恢复需要另有明确的身份确认和状态转换设计。

## 来源与复验

线索规格绑定完整录像 manifest、源视频 SHA、源帧序号、局部序号、时间、原始 PTS、RGB 哈希、两种框、复核说明、匹配配置和模板像素哈希。规格不包含原图像素；构造或复验时从已校验的原帧重新裁剪模板。

跟踪报告保存线索规格、模板身份、算法版本、NumPy 版本和数值类型，`cue_identity_bound=true`，同时保持 `model_identity_bound=false`。它证明使用了哪一个源帧线索，不冒充 ONNX 权重或真实域模型准入。地图、HP/MP、动作授权仍保持未知。

## 死亡之林Ⅱ的限定实录案例

本轮重新取得并校验完整原片，恢复了源帧 2220–2304 的 85 帧连续窗口及其原始时钟。独立审阅者在查看预测和实现之前完成逐帧人工参考：60 帧可辨认目标，25 帧因重叠与身体归属不清保留不确定；49 帧另有部分其他玩家参考。人物框来自逐帧可见身体核心，存在约 1–3 像素人工边界误差。

第一次校准使用第 2220 帧。其后 84 帧中，可辨认目标的分母为 59，另有 25 帧不确定；初次线索位置与默认阈值在候选推理前固定。真实运行在校准后得到 **0/59**：裁剪混入独立移动的宠物、字形和背景，第 2221 帧就没有足够匹配，原选择器随之持续失效。完整失败结果保留。

观察该失败后，只登记一次依据画面语义的校准修订：改用第 2231 帧较清楚的灰色长牌，默认阈值和独立标签保持原值。修订后的后续范围为 2232–2304，共 73 帧，其中 48 帧可辨认、25 帧不确定；更早的 11 帧与新的校准帧均不混入这项后续成绩。修订仍为 **0/48**，只有校准帧产生检测；这是已知片段上的开发调整，不能作为盲测或跨会话泛化成绩。

完整数字、失败区间、冻结输入和复现命令见[本轮实录结果](../reports/recording-reviews/2026-11-28-dead-forest-ii-cue/README.md)。原片和桌面像素保留在私有输入中；公开记录保存来源、标签、配置及报告。
