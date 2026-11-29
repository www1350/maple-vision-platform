# Spread recording references — new development candidate

The registered attempt has now completed and **failed development screening**.
The frozen protocol and references remain unchanged. See the
[actual result and independent audit](../../recording-reviews/2026-11-29-spread-candidate/README.md).

This is a separately registered experiment after the closed source-groups-v1
candidate failed development validation. It changes the available appearance,
temporal distribution, position, ROI scale and sample weighting together. It is
not a one-variable causal comparison and does not resume the old attempt.

## Frozen data

| Split | Original video | Selected views | Player boxes | Caption boxes | Complete pair frames / pairs |
| --- | --- | ---: | ---: | ---: | ---: |
| Train | Forest I | 14 | 21 | 21 | 14 / 21 |
| Development val | Forest II | 10 | 20 | 22 | 7 / 10 |

The inventory has 19 references, of which 17 have selections. The original
30-frame I review is retained byte for byte; this assignment selects source
frames 705, 720 and 734. Eleven newly reviewed I targets span source frames 120
through 1920 (4 to 64 seconds at the source presentation clock). Two other I
targets, 480 and 1200, remain partial and have empty selections. Unknown regions
are not treated as labelled background.

All six original II complete references are preserved. Four new wider-ROI II
references, 2145, 2160, 2175 and 2190, include multiple visible people. Both
classes have complete coverage in each selected ROI. Only 2160 has complete
association coverage; the other three references retain their unknown pairs.
Their eight provided pairs do not enter the complete-pair denominator.

Every reference has two original-pixel reviews. Current visible body cores and
text groups are annotated; neighbouring frames only inform interpretation and
do not supply hidden current pixels. The reference-review record documents the
1444 body/name-row correction, top-edge body fragments, pet exclusions and
overlapping captions. Readable names, OCR and identity ownership are not claimed.

One original video SHA stays in one split. Import windows, aliases and ROIs do
not create new source groups. Both videos were already exposed in development,
including historical II training use, so no independent holdout is claimed.

## Fixed execution and screening

`candidate-protocol.json` binds the exact runner, all production module bytes,
the original model configuration, package versions, source manifests, annotations,
assignment, canonical inputs, architecture audit and per-reference projections.

The single candidate uses 200 epochs, image size 512, batch = nominal batch = 4,
seed 20261129, CPU with two threads, AdamW at 0.001, no warmup and no augmentation.
The expected optimizer, EMA and AdamW update count is 800. Measured observations
must cover 2,800 training images, 2,000 epoch-validation images and 10 final
validation images. The unchanged reg_max16 head has strides 4/8 and 20,480 anchors.

All 84 selected objects have at least one native training-unclipped eligible
anchor. This is a geometry check before task-aligned selection, not evidence of
learned accuracy. The structural audit uses no real-image model forwards and
saves no model weights.

Each of the 17 selected references is replayed and scored separately using its
own ROI and exact assigned projection. The unchanged legacy 85-frame window is
also replayed and scored for candidate compatibility and provisional actor
continuity. The registered total is 895 completed post-export detector calls in
37 stages; it is not a global count of all native model forwards.

At fixed confidence 0.25, NMS IoU 0.45 and match IoU 0.5:

- Every val reference must pass player and caption precision/recall at 0.90.
- The aggregate val must pass those four checks and complete-pair
  precision/recall at 0.90. Counts are summed after the original matching; no
  second matching or pooled AP is introduced.
- Pair metrics use only the seven complete-association frames and ten reference
  pairs. The three partial-association frames remain outside that denominator.
- Original per-reference six-check results, including pair `null`/failed on
  partial-only references, remain in the report. Unknown pairs are never success.
  Aggregate zero denominators stay null and cannot pass screening.

The development screen does not establish full-scene accuracy, self identity,
official-client execution, route completion or the v8 product release gate.
The legacy anchor and its 48 visible / 25 uncertain post-anchor references are
unchanged and remain provisional compatibility evidence.

## Reproduction and preservation

The runner is `scripts/verify_recording_spread_case.py`. Its arguments are the
private collection, canonical project inputs, local candidate bindings and the
sole registered output `collection-work/spread-candidate-v2-run`. `--check`
validates the complete frozen inputs without a model constructor, training or
real-frame inference. The local bindings contain private source locations and
are represented publicly by their SHA-256.

Original MP4s, decoded source pixels, crops, models and visual reviews remain
private. Public files contain the unchanged annotation/reference metadata and
auditable numeric evidence. No original reference is overwritten. A started
attempt is never reused: failures and partial outputs are retained, with no
retry, resume, threshold search or post-result relabelling under this protocol.

At registration, no real candidate training or prediction had started. Actual
results and their limitations will be recorded separately after the one attempt.
