# Historical candidate diagnosis

This is a bounded, post-hoc diagnosis of the already failed PR92 candidate. It
does not replace the historical result, select another pipeline, or establish
real-domain accuracy. Only the original five train images and one validation
image were forwarded. No historical 85-frame evaluation was executed.

The frozen protocol SHA-256 is
`f04b789907f2cdd51f90049f8882466650ef12d374a93a97b8d1511ca05eb4f7`.
The executed script SHA-256 is
`1e2572e5176f9d25a274206632c6a68e2b46f581b31db7545a6c95b871add4e1`.
The script contains the exact restored workspace paths; its unchanged bytes,
prepared tensors, raw outputs, and per-forward journal are retained in the
private bundle identified by `diagnostic-artifacts.json`. The public numerical
report is an exact copy of the executed report. It contains no image pixels or
raw model tensors. The `2026-11-29` case name is inherited from the prior trial;
the execution timestamps inside the report are the actual UTC timestamps.

## Observations

| Fixed path | Five train images: matches / references | Validation: matches / references | False positives |
| --- | --- | --- | --- |
| Project PIL input, original PyTorch best | 3 / 10 | 0 / 2 | 2 |
| Same project tensor, original ONNX | 3 / 10 | 0 / 2 | 2 |
| Ultralytics direct square LetterBox, PyTorch | 3 / 10 | 0 / 2 | 2 |
| Original split loader configuration, PyTorch | 10 / 10 | 0 / 2 | 0 |

Confidence remained 0.25, class-aware NMS IoU 0.45, and reference matching IoU
0.5. The first three paths retained five detections across the six images; the
original split loader retained ten. These are already seen fitting images and
one previously used validation image, not an independent accuracy estimate.

All six same-tensor PyTorch/ONNX comparisons passed the previously frozen
`rtol=1e-4, atol=1e-4` for boxes and class scores separately. The largest absolute
box difference was `9.1552734375e-05`; the largest score difference was
`1.2069940567016602e-06`. All outputs were finite. This provides no evidence of
an export or two-class decoding failure on these six images.

The original 185 by 235 crop becomes 403 by 512 in project/PIL and direct
Ultralytics LetterBox input. The original split loader first uses a ceiling
resize to 404 by 512. Train tensors then have shape `[1,3,512,512]`; the original
validation loader uses rectangular padding and has shape `[1,3,544,448]`.
The two 403-wide paths differ by at most one 8-bit channel value and have the
same fixed-threshold match counts. The original loader has substantially
different predictions on the fitting images. A separate, forward-free check
reconstructed every original-loader tensor exactly using OpenCV's 404 by 512
resize plus the recorded padding, ruling out hidden augmentation as an
explanation of this particular input comparison.

The validation image remains a miss under every registered path. Its highest
project/PyTorch scores were approximately 0.015266 for player and 0.006415 for
caption; the original validation-loader scores were approximately 0.014191 and
0.001259. The fitting-image improvement therefore does not demonstrate that a
preprocessing change would fix the validation or historical evaluation failure.

The actual head has two classes, strides 4 and 8, and `reg_max=8`. Captions in
train frames 1995 and 2010 have no eligible anchor whose four target distances
all fit the DFL support. Nevertheless both match at IoU 0.5 with the original
train-loader input. This is a geometric limitation, not a sufficient explanation
for all missed detections or evidence of learned accuracy.

## Training budget evidence

The original checkpoint records `nbs=64`, batch 4, 200 epochs, and no warmup.
The installed Ultralytics 8.4.218 trainer sets accumulation to 16 for the two
batches per epoch, implying 25 optimizer updates over 400 batches absent a
restart. This is a source-derived count, not a historical measured counter:
checkpoint finalization removed optimizer state and EMA update counts.

The same trainer caps accumulation at the total batch budget. Consequently a
one-epoch, one-batch artificial smoke run is expected to update once, rather
than zero times. Future training receipts must capture actual optimizer calls,
EMA updates, AdamW state counters, and microbatches before those details are
lost from finalized checkpoint files.

## Primary source basis and integrity

`diagnostic-report.json` binds the original source, annotations, dataset, model,
implementation files, and the installed primary Ultralytics source files by
SHA-256. Relevant definitions are:

- Project `onnx_detector.preprocess` and `decode`: PIL resize, explicit raw
  two-class layout, fixed confidence/NMS, and source-coordinate inversion.
- Ultralytics `BaseDataset.load_image`, `set_rectangle`, `YOLODataset.build_transforms`,
  and `DetectionTrainer.build_dataset`: ceiling resize and original split shapes.
- Ultralytics `LetterBox`: the explicitly square, `auto=False` direct prediction
  input used only for this comparison.
- Ultralytics `BaseTrainer._build_train_pipeline`, `_do_train`, and
  `optimizer_step`: accumulation, actual step boundary, and EMA update location.
- Ultralytics `Detect`, `TaskAlignedAssigner.select_candidates_in_gts`, and project
  `terrain_audit.assess_box_capacity`: observed head geometry and four-side checks.

All 317 protected files had identical before/after hashes. The 24-forward cap
was exhausted exactly: 18 observed PyTorch root forwards and six ONNX session
runs, with no prediction-API warmup, retraining, checkpoint search, or threshold
changes. Later engineering changes are separate from this frozen execution.
