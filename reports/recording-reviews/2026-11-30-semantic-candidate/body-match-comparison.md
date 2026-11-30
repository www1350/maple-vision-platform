# Saved validation body comparison: v5 → v6

Across the unchanged 10 validation views and 20 reviewed body objects: **10 retained, 2 lost, 0 newly recovered, 8 missed in both.**
v5 is 12 TP / 6 FP / 8 FN; v6 is 10 TP / 1 FP / 10 FN. These counts reproduce the saved reports at confidence 0.25 and IoU 0.5.

## Previously matched objects lost

| Reference | Source frame | Object | v5 confidence / IoU | v6 confidence / IoU |
|---|---:|---|---:|---:|
| forest_ii_002160 | 2160 | p_green | 0.769468 / 0.812026 | missing |
| forest_ii_complete | 2010 | p1 | 0.781232 / 0.719075 | missing |

The source-2010 view has no saved v6 body detections. In source 2160, every saved v6 body detection has IoU 0 with p_green. This describes the saved outputs after the fixed confidence gate; it does not describe unretained lower-confidence model outputs.

## Retained matches

| Reference | Source frame | Object | v5 confidence / IoU | v6 confidence / IoU |
|---|---:|---|---:|---:|
| forest_ii_002145 | 2145 | p_green | 0.936139 / 0.760537 | 0.784823 / 0.695353 |
| forest_ii_002145 | 2145 | p_upper | 0.800139 / 0.798430 | 0.745069 / 0.838150 |
| forest_ii_002160 | 2160 | p_upper | 0.874484 / 0.807119 | 0.860102 / 0.856070 |
| forest_ii_002175 | 2175 | p_green | 0.636198 / 0.650041 | 0.558865 / 0.681810 |
| forest_ii_002175 | 2175 | p_upper | 0.845813 / 0.889516 | 0.423873 / 0.858376 |
| forest_ii_002190 | 2190 | p_green | 0.996024 / 0.704089 | 0.831066 / 0.696549 |
| forest_ii_002190 | 2190 | p_upper | 0.962284 / 0.897124 | 0.956910 / 0.912314 |
| forest_ii_complete | 1995 | p1 | 0.937567 / 0.632024 | 0.561693 / 0.718389 |
| forest_ii_complete | 2015 | p1 | 0.806340 / 0.756550 | 0.650703 / 0.725094 |
| forest_ii_complete | 2100 | p1 | 0.862421 / 0.826616 | 0.526230 / 0.794599 |

## Newly recovered and persistently missed

No reviewed body object was newly recovered. The eight objects missed in both are:

- forest_ii_002145 / source 2145 / p_left
- forest_ii_002160 / source 2160 / p_left
- forest_ii_002160 / source 2160 / p_top_visible
- forest_ii_002175 / source 2175 / p_left
- forest_ii_002175 / source 2175 / p_top_visible
- forest_ii_002190 / source 2190 / p_left
- forest_ii_complete / source 2000 / p1
- forest_ii_complete / source 2130 / p1

## Current body false positive

The sole unmatched v6 body prediction is **forest_ii_002160 / source 2160 / detection index 6**. Confidence: 0.475240468979. Box: `[471.30760192871094, 247.61055755615234, 489.35638427734375, 277.4967269897461]`. Its IoU is 0 with every reviewed body and caption in that view.
The saved box covers a small orange-capped, pale-yellow mushroom-like sprite and part of the yellow label directly below it. A small green-and-white marker appears above the sprite in the wider context.
This is an exploratory appearance description. The single frame does not establish whether the sprite is a pet, monster or decorative object, or who owns it.
The full saved frame and an exact nearest-neighbor enlargement were inspected. This observation adds no reference class, ownership identity or acceptance rule.

## Concrete stability target and limits

For a future separately registered detector iteration, preserve the two exact previously matched references listed above while retaining the ten current matches and avoiding the source-2160 false positive. Keep all twenty reviewed objects in the comparison; do not discard the eight persistent misses.
This localizes the observed stability loss; it does not attribute the loss to the added semantic views, optimization budget, or any individual training example. v6 changed both data and compute. Both sessions are exposed development sources, and object IDs are local annotation labels rather than cross-frame person identities.

## Evidence integrity

v5 summary SHA-256: `e55d45a813c0af7d911acbe7c2cb78e57c630ef0630ae7bdc013a6d35f63db2b`.
v6 summary SHA-256: `e410c838786607d462b6921391904d4b6873043301a7ae5408d875c80ac5591c`.
Private comparison JSON SHA-256: `2086278467956333b0cfb593bc158ffdb331dc00b3ef7b1e926d2467a18283b3`.
Both complete RUN inventories were hashed before and after: v5 1071 files; v6 1230 files; all unchanged. The private integrity receipt contains the full maps; the JSON binds all ten benchmark files, original/projected annotation files, summaries and passed audits.
No model was loaded or executed. No threshold, reference, saved result, or acceptance gate was changed.

Public structured comparison: [body-match-comparison.json](body-match-comparison.json).
