# Semantic candidate v6: exploratory saved-output diagnosis

The unique v6 run is closed. This analysis reads saved predictions and source PNGs only. It loads no model, performs no inference, changes no threshold or annotation, and establishes no new acceptance gate.

## Saved comparison on the unchanged development views

| Measure | v5 | v6 |
|---|---:|---:|
| Player tp | 12 | 10 |
| Player fp | 6 | 1 |
| Player fn | 8 | 10 |
| Player precision | 66.67% | 90.91% |
| Player recall | 60.00% | 50.00% |
| Caption tp | 13 | 14 |
| Caption fp | 8 | 8 |
| Caption fn | 9 | 8 |
| Caption precision | 61.90% | 63.64% |
| Caption recall | 59.09% | 63.64% |
| Complete pair correct | 5 | 3 |
| Complete pair proposed_pairs | 5 | 3 |
| Complete pair reference_pairs | 10 | 10 |
| Complete pair precision | 100.00% | 100.00% |
| Complete pair recall | 50.00% | 30.00% |
| Actor full visible window | 15/60 | 1/60 |
| Actor strictly after anchor | 14/48 | 0/48 |
| Actor uncertain frames retained | 25 | 25 |

Primary scoring keeps the original 25 reference windows and original 22-view train diagnostic. The 10 added train views are not extra evaluation views. Validation remains 10 views, 20 reviewed player bodies, 22 captions, and 10 reference pairs on 7 complete-association frames; the other 3 frames retain partial associations.

## Caption false-positive attribution

The saved v6 reports contain 8 caption false positives. Visual subtype counts: {'extra_caption_extent': 3, 'top_caption_boundary_error': 1, 'effect_hud_confusion': 1, 'damage_glyph_confusion': 3}. The frozen v5 diagnosis recorded 6 damage-glyph confusions and 2 top-caption boundary errors, for 8 total.

| ID | Source frame | Visual subtype | Observation |
|---|---:|---|---|
| FP1 | 2145 | extra_caption_extent | An additional vertically displaced hypothesis spans the lower green-player body and upper c_green text area. The complete c_green reference was already matched by prediction 0 at confidence 0.9960237145423889. This extra box has IoU 0.22509479880690828 with c_green; it is an extra body/text extent hypothesis, not another reference caption. |
| FP2 | 2160 | extra_caption_extent | An additional upward-shifted extent overlaps the left player caption c_left and includes lower-body/upper-text pixels while omitting lower caption extent. c_left was already matched by prediction 0 at confidence 0.9977086186408997. This extra box has IoU 0.49097650115792923, below the unchanged 0.5 threshold. |
| FP3 | 2160 | top_caption_boundary_error | The box spans the top-edge text/body/interface row, shifted upward and right relative to the retained c_top visible extent. Its IoU with c_top is 0.354804367785046; c_top remains unmatched. This is the same top-caption failure location that remained below 0.5 in v5. |
| FP4 | 2160 | extra_caption_extent | An additional lower text/banner fragment extends to the right of c_left. The same c_left reference was already matched by prediction 0. This fragment has IoU 0.3693558709358708; it is a second extra extent around that already detected caption, not a newly matched caption. |
| FP5 | 2190 | effect_hud_confusion | The predicted caption box covers the cyan vertical effect and red health-bar area near the top ROI boundary, above the separately retained visible caption. It has zero overlap with every reviewed caption. The hidden body and ambiguous association remain unannotated and partial as in the original review. |
| FP6 | 1995 | damage_glyph_confusion | The box covers the purple 15 damage numeral above the reviewed green/orange player. The original review explicitly excludes that damage numeral, and the actual c1 caption is already matched. This is also a v5 damage-confusion location. |
| FP7 | 2000 | damage_glyph_confusion | The box covers the purple 15 damage numeral and part of the player body. Its IoU with the already matched below-body c1 caption is only 0.004063604583111622. This saved damage-caption false positive was not present among the v5 caption false positives. |
| FP8 | 2010 | damage_glyph_confusion | The box covers the purple 15 damage numeral and adjacent dark effect to the right of the player/caption, with zero caption-reference overlap and confidence 0.88108229637146. This saved damage-caption false positive was not present among the v5 caption false positives. |

The frozen v5 diagnosis had six damage-glyph FPs at source2160 (two),2190 (two),1995 and2100. V6 has three damage-glyph FPs at1995,2000 and2010: the1995 location persists, two damage locations appear at2000/2010, and the five previous damage-region FPs at2160/2190/2100 are absent as false positives. This is a changed error distribution, not merely a fixed subset of the previous errors. Of the two v5 top-caption extent failures, source2160 persists with IoU0.354804367785046 (v5:0.3520377353813005). At2175 the erroneous box disappears because no v6 prediction covers c_top; c_top remains unmatched, so disappearance is not a corrected localization. V6 also has three extra body/text or partial-caption extent hypotheses around already matched captions and one cyan-effect/health-bar confusion. Total caption FPs remain8 despite the change in descriptive subtypes. All source pixels and original reviews match v5 exactly; partial associations remain partial.

## First actor invalidation and retained denominator

The first saved v6 invalidation is at source 2232, reason `selected_actor_low_confidence`. The frozen v5 run first invalidated at 2246 for `competing_player_overlap`.

Both runs successfully initialize from the same source2231 RGB and fresh-current-observation anchor. V6 retains anchor track track-2-2 at confidence0.8327318429946899 there, versus v5 track-2-3 at0.9892427921295166. At source2232, the next frame, v6 anchor track remains association=matched, observed_this_frame=true and identity_uncertain=false, with box[449.95740699768066,223.63151359558105,473.33400535583496,250.9192066192627]. Its saved confidence0.6705886721611023 falls below the fixed selected-actor threshold0.7. The selector invalidates with selected_actor_low_confidence and clears actor_track_id; the retained geometric track is not an active selected actor. The only other current player detection is the upper player and has IoU0 with the anchor track. This first failure is not competing-player overlap or a missing current track. At the same2232 frame v5 remains selected with confidence0.9895100593566895. At2233 the v6 retained track confidence is0.6365541219711304 versus v5 selected0.978359043598175. At the old v5 boundary2246, v6 has a current matched anchor track with confidence0.857667088508606 and no raw player hypothesis in the old caption-strip location; its only other current player has IoU0 with the anchor. Selection nevertheless stays invalidated from2232, as required by the unchanged terminal rule. At2245/2247 retained confidences are0.8006592988967896/0.7969385385513306. No policy reset, relaxed threshold, or counterfactual tracking replay was performed. V6 therefore has only the anchor frame correct:1/60 full-window visible references and0/48 strictly after the anchor; all25 uncertain reference frames and all waiting/missing visible outcomes remain in their original denominators. V5 had15/60 and14/48 and first invalidated at2246 through competing_player_overlap.

## Interpretation and limits

The semantic data increment changes the saved error distribution but fails to improve the complete task. Body precision improves from12/(12+6)=66.67% to10/(10+1)=90.91%, while body recall declines from12/20=60% to10/20=50%. Caption TP rises13 to14 and FN falls9 to8, but FP remains8; caption precision is14/22=63.64% and recall14/22=63.64%. Complete-pair recall declines5/10 to3/10. The original22 train diagnostic views remain27/27 bodies and25/25 captions without FP or FN; complete train pairs are21/21 (v5:20/21). Those training results do not establish development generalization. The decisive legacy regression is an immediately subthreshold current body measurement after a valid anchor, not recurrence of the former2246 overlap trigger. Fewer damage-glyph FPs and the absence of the old2246 caption-strip body hypothesis cannot offset this0/48 result or the lower body/pair recall. The experiment also increased optimizer updates and train exposures; no isolated causal benefit or harm can be assigned to the added semantic examples. V6 remains a failed, unpromoted research candidate with unchanged original metrics. Neither v5 nor v6 establishes identity ownership, independent-session accuracy or real-client task acceptance.

The larger dataset also raises the compute budget: v6 uses 32 train bases, 1600 optimizer updates and 6400 train exposures, versus v5 with 22, 1200 and 4400. Both use 200 epochs; the unchanged 10 validation bases produce 2000 epoch-validation images plus 10 final-validation images. This is not a matched-compute or isolated single-factor causal comparison.

Both source sessions are exposed development material. The evidence does not establish unseen-session accuracy, ownership identity, actual client task success or production acceptance.

## Next research hypothesis

Preserve the v6 failure and use the saved v5 result as the prior stronger tracking comparison, without promoting either candidate. A future bounded study should investigate whole-caption extent consistency and duplicate/fragment suppression together with current-visible body confidence, using explicit complete-class training reviews and a pre-registered, matched-update comparison. Comparable white climbing bodies and damage text were already present in source-I training; do not describe these poses or glyphs as absent. Keep the selected-actor0.7 threshold, overlap rule and fixed scoring unchanged unless a separately justified future protocol explicitly studies a different system. Obtain and identify a genuinely separate authorized recording session before any independent-session acceptance evaluation. The scoped filename inventory currently verifies only the exposed I and II MP4 sources; it does not prove that no differently named file exists. This is a research proposal, not a new model run or evidence that another data increment will succeed.

## Evidence integrity

All 1230 RUN files retain identical before/after SHA-256 values. The completed summary SHA-256 is `e410c838786607d462b6921391904d4b6873043301a7ae5408d875c80ac5591c`. The private full diagnosis JSON SHA-256 is `64310995a29830bc2a2cedfc22dc04e72763dc9cda374ead53be7df1de4c7486`.

Images named in visual-review.json were actually inspected. Raw source pixels remain in the private evidence directory. Contact sheets use exact saved pixels enlarged with nearest-neighbor sampling, with separate original and annotated panels.

## Public evidence

The [saved result](summary.json), [independent numeric audit](independent-audit.json), and [sanitized diagnosis JSON](failure-diagnosis.json) preserve the original metrics and this descriptive attribution. Contact-sheet pixels and complete source-bound observations are retained in the private result package.

Sanitized diagnosis JSON SHA-256: `9c9cdada4fdb5bb53add3a49d4d4a76b16198aadb98fc1e698ea93fd8eef0ae6`.
