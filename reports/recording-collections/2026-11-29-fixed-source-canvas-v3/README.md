# Fixed source canvas — development candidate v3

This case compares one fixed source-pixel input contract with the closed
[spread-reference v2 result](../../recording-reviews/2026-11-29-spread-candidate/README.md).
At registration the real candidate has not trained, exported, inferred or scored.
Engineering acceptance and geometry checks below are preparation, not accuracy.
The exact candidate protocol is frozen before execution; actual results will be
recorded separately without changing this registration or the older experiments.

## Hypothesis and controlled inputs

The v2 candidate fit the selected training views but failed development screening
on the other original video. Its ROI-dependent resize factor varied with crop
size. The new `project_canvas320_v1` contract places original ROI pixels 1:1 in a
320 × 320 constant RGB(114,114,114) canvas, centers with integer left/top padding,
and performs one Pillow bilinear resize to 512 × 512. Every source pixel has the
same nominal scale 8/5. This is a testable input-scale hypothesis, not a claim
that scale explains all detection or identity failures.

The original references, integer annotations, assignment, source split, selected
frames, model topology, seed, optimizer, epoch budget, checkpoint selection and
project thresholds are unchanged from v2. The collection manifest remains
`6979015820a29041dcdd14d30485429967adb3753721ba0b27e44c90eceb17d0`.
The new derived-input manifest is
`bddc3478217db07c7893edb195e316d0bc2ce1f39f7f0ef09b6fc5edae8e5e3f`.

| Split | Original video | Selected views | Player boxes | Caption boxes | Complete pair frames / pairs |
| --- | --- | ---: | ---: | ---: | ---: |
| Train | Forest I | 14 | 21 | 21 | 14 / 21 |
| Development val | Forest II | 10 | 20 | 22 | 7 / 10 |

Both original videos have already been seen during development; historical II
training exposure remains disclosed in the unchanged reference inventory.
This is not an untouched or independent-session holdout. The 24 views are
correlated observations, not 24 independent scenes or identified characters.
Three II views have partial association coverage; their eight provided pairs
remain outside complete-pair denominators. Unknown pairs are never success.

The new canvas also changes object size, relative placement, padding fraction and
interpolation phase for some crops. It cannot isolate those effects from one
another or establish that appearance, occlusion or caption semantics are solved.
ROIs larger than 320 in either dimension are rejected before model loading; the
new contract does not silently resize large regions or become a full-scene model.

## Actual preparation evidence

[canonical-input-validation.json](canonical-input-validation.json) binds every
derived PNG, original RGB/source frame/annotation, float target and canvas spec.
Training labels come directly from original integer annotations rather than the
rounded labels of an older materialization. Model-space padding stays continuous
(for example 107.2), and inference clips to the reviewed ROI before NMS.

[candidate-architecture.json](candidate-architecture.json) records one fixed
reg_max16, stride4/8 topology: 254,884 parameters and 20,480 raw anchors. Its two
observed model forwards contain only zeros (constructor 256, explicit probe 512).
All 84 annotated objects have at least one eligible training-unclipped anchor;
the minimum is 16. Native float32 formatting/loss geometry agrees with independent
numeric calculations. No real-image model forward, optimizer update, trained
weight, ONNX export, detection score or identity result is produced by this audit.
Eligibility precedes task-aligned top-k and competition, so it does not measure
actual positive assignment or learned accuracy.

The [engineering acceptance](../../recording-inputs/2026-11-29-canvas-contract/README.md)
separately checks real native training/validation inputs, the saved model envelope,
ONNX export, region decoding, tracking and reinference on self-drawn test data.
It does not promote a model trained on these recordings.

[independent-input-review.json](independent-input-review.json) is the unchanged
independent receipt: 6,802 input checks and 1,961 saved-architecture checks passed.
It independently rebuilds all 24 PNGs and 84 targets, decodes the selected RGB/PTS
directly from the two original videos, and recomputes all geometry masks and
unclamped distance hashes without a model call. Its explicit receipt gap is
retained: the outer architecture execution wrapper did not capture a valid
manifest before/after SHA. The primary audit's bound before/after validation and
the independent input audit bind that actual manifest; no historical hash was
added and no model audit was rerun.

## Frozen execution and screening

[candidate-protocol.json](candidate-protocol.json) was frozen at
2026-11-29T08:40:31.853523+00:00, SHA-256
`6cf09476f4281c6090c807441361868531e3b8d067e29eda50a4affe5e70f725`.
The actual [preflight](preflight.json) and [execution witness](preflight-execution.json)
passed against 17 references and 84 implementation files. Native model imports
were explicitly blocked: none were attempted or loaded, and the registered
candidate directory remained absent. This is input acceptance before training.

The sole candidate uses 200 epochs, batch = nominal batch = 4, seed 20261129,
CPU with two threads, AdamW at 0.001, no warmup and no augmentation. It must prove
800 optimizer/EMA/AdamW updates and 2,800 train, 2,000 epoch-validation and 10
final-validation image observations, including actual network and target batches.
Checkpoint selection remains best native validation fitness within the fixed
budget; no extra checkpoint search follows project results.

Each of 17 selected references is replayed and scored in its original ROI using
the same assignment projection. The legacy 85-frame window uses its unchanged
provisional anchor and 48 visible / 25 uncertain post-anchor references. The
registered 37 post-export stages total 895 completed detector calls; this count
does not include all forwards during training, native validation or export.

Confidence 0.25, NMS IoU 0.45, match IoU 0.5 and candidate pairing stay fixed.
Every val reference must pass player and caption precision/recall at 0.90.
Aggregate val must pass those four metrics plus complete-pair precision/recall
at 0.90. Zero denominators remain null and fail the gate. Partial association
frames retain their original individual null/failed results without contributing
unknown pairs to aggregate success. Native validation metrics and project
fixed-threshold screening are reported separately.

`scripts/verify_recording_canvas_case.py --check` validates all frozen public and
private bindings without creating an attempt directory or constructing a model.
The sole registered output is `collection-work/canvas-candidate-v3-run`. A started
directory is never reused: retain partial failures; no retry, resume, extra seed,
threshold change, label change or budget extension is allowed by this registration.

Original videos, derived pixels, models and visual reviews remain private.
Public metadata contains file hashes, reference coordinates and numeric evidence.
Neither this screen nor a future passing result establishes self identity,
automatic recovery, official-client operation or the final product release gate.
