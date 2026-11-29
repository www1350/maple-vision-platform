# Position candidate: saved-output failure diagnosis

**Exploratory development analysis, not an acceptance gate.** The unique v5 run is completed. This review uses its saved predictions and original saved PNGs; no model is loaded or called, no thresholds or labels change, and the closed RUN's **1071 files are unchanged**. Private contact sheets remain outside the repository. Machine-readable conclusions and evidence bindings are in [failure-diagnosis.json](failure-diagnosis.json).

## Concrete failure mechanisms

The first legacy invalidation moves from the old saved fresh case's source frame 2233 low selected confidence (**0.663876**) to source frame **2246**, `competing_player_overlap`. At 2246 the selected body track is still current/matched, `identity_uncertain=false`, confidence **0.981285**. A separate raw player hypothesis at **0.479418** lies on the upper player's caption/icon strip and overlaps the selected body by **0.602460 source pixel** vertically, IoU **0.004953824461**. The existing rule invalidates for any positive overlap with another raw player hypothesis. A separately retained stale track must not be mistaken for that new raw measurement. Selection remains invalidated at 2247 even though the measured target confidence is 0.989155. The safeguard is unchanged.

At the old failure frame 2233, the new candidate remains selected at 0.978359 on the same saved RGB pixels. Fresh anchoring still discards old history at 2231, moves epoch 1→2, consumes one ordinary frame perception call and zero extra initialization calls, and performs no action or movement restart.

All **8 validation caption FPs** were visually inspected: **6 cover purple damage numerals**, sometimes including health-bar/body pixels; **2 have top-edge caption extent/location errors**. The top-caption IoUs against original `c_top` boxes are 0.352038 at 2160 and 0.327288 at 2175, below the unchanged 0.5 threshold. Neither `c_top` was already matched, and no FP is best explained as a duplicate of an already matched caption. The highest damage-glyph confidence is 0.806472. This is a descriptive error taxonomy, not additional annotations.

## Result scope

Saved validation results remain player **12 TP / 6 FP / 8 FN**, caption **13 TP / 8 FP / 9 FN**, and **5 correct / 5 proposed / 10 reference pairs** on complete-association frames. Legacy full-window coverage is **15/60**; strictly post-anchor coverage is **14/48**, with **25 uncertain frames**. Partial pair reviews stay partial. Development screening fails; ownership/identity acceptance, independent-session accuracy and deployment promotion remain unestablished. These are previously exposed development sources. No same-implementation centered control identifies a single-factor position effect.

## Next research target

Test semantic separation of body/caption from damage/interface glyphs and visible bounds of clipped top-edge text. First audit confusing regions already present in the fixed training group; comparable white climbing poses, multiple players and damage numerals already exist. A next bounded experiment may add explicitly reviewed complete-class semantic counterexamples and clipped-caption coverage from the authorized train group, under a registered policy and fixed comparison budget/thresholds. Do not upgrade partial reviews or present exposed validation frames as a new holdout. An independent session remains necessary before acceptance. Relaxing this run's confidence or overlap safeguards is not the proposed success criterion.

## Evidence hashes

Original RUN summary SHA256: `e55d45a813c0af7d911acbe7c2cb78e57c630ef0630ae7bdc013a6d35f63db2b`. Relative evidence paths are supplied in the JSON; images are private and are not copied into this repository.

| Private artifact | SHA256 |
|---|---|
| `summary.json` | `425e5487172dc6592800bee7a463af3bf98e265ee4348a2f12dcd85d05dd044a` |
| `NOTES.md` | `201509360df4cddfb97e564315ab5c7c66b0f004a5f6e28b9fb7ff835d751568` |
| `caption-fp-observations.json` | `259fabf74c0c34545be5c34c73726e356cef292df038c52d8ddc9f7461e1a9e1` |
| `legacy-boundary-observations.json` | `76ef8a587e1fdf88f63adf3498a403c86852acb92a4d31be46b10df7c0838397` |
| `caption-fp-contact-1.png` | `ceb11efadfbc83f21e9e0c9aaf35d165bde87f88c3c903a69111482fde20ba54` |
| `caption-fp-contact-2.png` | `594b3990d88ff2c36efb38f23ea31aedb8341686a23ab6a75ae6a571ac2dfeac` |
| `legacy-first-invalidation.png` | `fa24f436396f818e2c62a8c502e0ba7698dcd8dd63ec5961e44686fc825f65e4` |
| `run-before.json` | `a90877ff2d8d72c4a62125c6d379fcf2fe5f28ea8262ebcfd7a3fa8340529f52` |
| `run-after.json` | `52cf15defe7edbac58ade99f6781f33bf68e3dda786123961fd6f60bf38139bc` |
| `artifacts.json` | `820f56df956f0d6c7ba172c415e2500b4c59a5f650f75b7490b42aa4fd2e1d15` |
