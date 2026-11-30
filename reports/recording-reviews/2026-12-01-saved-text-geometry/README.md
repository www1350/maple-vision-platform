# Saved actor-text geometry audit — closed result

Date: **2026-12-01 (Asia/Shanghai)**. The execution occurred on 2026-11-30 UTC.

The single registered saved-data audit completed with all source and record
bindings intact and **zero new OCR, model, state, selector, observation-replay or
native-version calls**. It independently recovered the original **22 native
word/line geometry conflicts** without changing a box, adding a tolerance,
calling the production parser, or rerunning the closed recognition candidate.

The original parser rejections remain failures of that frozen contract. This
audit does not establish recognized text, native producer semantics, owner
identity, independent-session accuracy, model promotion or real-client
readiness. All 46 manual exact-text values remain null, and the small saved
archive contains no image members from which to verify pixels.

## Scope and provenance

The separately frozen scope is
[actor-text-saved-geometry-audit-v1](../../../engineering/actor-text-saved-geometry-audit-v1.json).
It retains the development-exposed eight source frames and the previous
[actor-text result](../2026-11-30-actor-text-evidence/README.md). No new source
recording or larger video archive was requested.

| Stage | Identity / evidence |
| --- | --- |
| Original local preregistration, before archive restoration | `f2da1ab4199b3dd0d8c70a9bcf3c9461f7957d84`; original Git commit object retained privately |
| Identical protocol tree published after schema-only preflight, before the audit | [27e8cec9](https://github.com/www1350/maple-vision-platform/commit/27e8cec9f79d91ae106853ca2e0ab0a1156c180b), tree `c8775242aa31fe85bf71b5bf4a06c24037b0a6f3` |
| Reviewed implementation published before the audit | [d328ae41](https://github.com/www1350/maple-vision-platform/commit/d328ae4119cf63563040ae8fafb61f2add1c7e27), tree `98c22870a1de3b6e19945834f6f679931bc689cc` |
| Actual saved-data execution | Exactly one, 2026-11-30 18:20:21 UTC; completion receipt retained |
| Original input archive | 439,952 bytes; SHA-256 `81a0761e7e436b16ead71bc0d8108dc88814fa6e9ebb80a25e04b969780ab0e6` |
| Inventory | 176 regular members, 2,020,028 uncompressed bytes, 0 image members |

The remote protocol commit did **not** precede restoration. The original local
commit did. The two protocol commits have the same tree; the exact chronology
is recorded in [provenance.json](provenance.json). No private paths, Library
identifiers, original text, TSV rows or nickname-bearing filenames are included
in this report.

The implementation's 180 authored tests passed, and a separate read-only agent
review ran the same 180 tests with unchanged source hashes. These are overlapping
checks, not 360 independent test cases. Ruff, formatting and targeted strict
typing checks also passed before the actual audit. The final report head still
requires its own remote CI and merge gate; that receipt belongs in its PR.
The coordinator also checked the complete frozen repository: Ruff passed,
415 files passed the formatting check, and strict typing passed for 93 source
files. These are static checks, not additional private-data experiments.

The first exact-head Windows report job later revealed a platform-only capture
guard defect: hosted NTFS changed the `st_ctime_ns` value while a freshly checked
out file was first read, so the runner rejected unchanged authored fixtures before
their intended assertions. A narrow post-run repair excludes that unstable field
from Windows identity comparison while preserving device/file ID, size and mtime;
the original POSIX ctime guard remains. This engineering repair did not rerun the
audit and does not replace the frozen `d328ae41` implementation or its receipts.
A subsequent exact-head Windows check retained one separate failure because Python
had normalized a raw ZIP backslash before `ZipInfo.filename` validation. The reader
now validates `orig_filename`, and the authored test constructs identical hostile
archive bytes on both operating systems. The closed Linux audit already applied the
same POSIX member-name rule and its registered archive contained no such member.

A separate post-run read-only review found zero discrepancies in 2,754 saved
diagnostic arithmetic/coverage checks and 534 source/inventory/status checks.
These are recorded reviewer-attestation categories, not additional test-case
counts or a second audit execution. The reviewer also approved the public
wording and privacy projection. This is an attestation recorded from the review
message; the reviewer did not produce a standalone machine receipt.

## Complete accounting and preserved failures

| Saved evidence | Primary channel | Manual-line oracle channel |
| --- | ---: | ---: |
| Crop records inspected | 10 | 46 |
| Historical parser accepted | 5 | 41 |
| Historical parser rejected | 5 | 5 |
| Native rows retained | 90 | 190 |
| Native line rows | 20 | 34 |
| Native word rows | 40 | 44 |
| Crops containing native word/line conflicts | 5 | 5 |
| Conflicting word rows | 15 | 7 |
| Maximum positive native overhang | 12 processed pixels | 10 processed pixels |
| Missing or duplicate hierarchy rows | 0 | 0 |
| Native rows outside the processed image | 0 | 0 |

The additional **10 recomputation crops were used only for saved identity**: all
three primary reports are byte-identical to their already saved recomputation
reports, and the recorded native calls match their respective source frames and
caption order. They were not processed by the geometry classifier again or
counted as another ten samples.

All eight frames remain in the result, including source frame 1980 with no
primary caption crop. Native start/completion order, input PNG hash, output TSV
bytes and frame identity agree. Every native-output member is accounted for.
The archive records 10 primary OCR calls, 10 old recomputation OCR calls, 46
oracle OCR calls and 22 old metadata/version queries, for 88 old native
invocations. **This audit performed none of those operations.** Normal native
process completion is kept separate from parser rejection and unknown text
accuracy.

No identical input groups were found under the registered exact key of source
video hash, frame, crop bbox and processed-input hash. This is a duplicate-key
check. It does not make these crops independent: the two channels reuse the
same eight development-exposed frames and partial manual references.

## What the padding and coordinate checks show

The following table classifies the **conflicting word box**, not the parent line
box and not an unspecified union of both:

| Position of conflicting word box | Primary | Oracle | Combined |
| --- | ---: | ---: | ---: |
| Inside the complete processed image | 15 | 7 | 22 |
| Entirely inside content excluding padding | 2 | 0 | 2 |
| Inside the image but overlapping its padding region | 13 | 7 | 20 |
| Outside the complete processed image | 0 | 0 | 0 |
| Native containment relation preserved by exact affine inverse | 15 | 7 | 22 |

Thus 20 of the 22 conflicting word boxes overlap the recorded padding region,
while two do not. Across **all** word rows, padding overlap occurs 13 times in
the primary channel and eight times in the oracle channel: one additional
oracle word overlaps padding without violating its parent-line containment.
Padding overlap is therefore neither necessary nor sufficient for the observed
native word/line conflict in these saved records. These are coordinate
relations, not evidence that padding caused an OCR error.

All four signed overhangs are preserved privately. The counts of positive sides
are:

| Positive overhang side | Primary conflict words | Oracle conflict words |
| --- | ---: | ---: |
| Left | 3 | 3 |
| Top | 14 | 7 |
| Right | 2 | 1 |
| Bottom | 14 | 7 |

A word can overhang more than one side; these columns must not be added as if
they counted different words. The upper and lower side pattern warrants
preserving the native coordinate evidence for a future, separately scoped
producer-contract or pixel-backed investigation. It does not supply that
contract here.

The recorded scale is 4 with padding of 10 processed pixels. The exact rational
inverse is `source = crop_origin + (processed - 10) / 4`. It preserves all 22
native containment conflicts. No source rounding, clipping, expanded parent
line or fitted 12-pixel tolerance was used. Theoretical source coordinates for
padding and out-of-content rows are retained explicitly as unclipped and
unverified; they are not presented as measured original-pixel geometry.

## Existing manual regions and remaining unknowns

The saved primary crop rectangles were compared with all 46 existing manual
line rectangles:

| Relation of an existing manual line bbox to saved primary crops | Count |
| --- | ---: |
| Fully contained by at least one primary crop | 20 |
| Intersects a primary crop, but none fully contains it | 4 |
| No intersection with any primary crop | 22 |
| Total existing manual line records | 46 |

This is a partial-reference **bbox coverage description**, not a detector
precision/recall score. It preserves the no-primary-crop frame, does not mark
unreviewed background as negative, and does not infer that pixel content inside
any rectangle is readable. Native word counts and these manual line counts
describe different units and must not be used as a text-accuracy denominator.

The manual references still contain 35 unreadable and 11 occluded lines, with
**46 null exact-text values**. Text accuracy and its denominator remain null.
There are no bound source/crop/processed image bytes in this small archive;
pixel verification and geometry overlays are unavailable. The reader preserves
the old pixel hashes as archived claims, without treating hash agreement alone
as verification of pixels that were not present. Native TSV producer semantics
remain `unsupported_or_unknown`.

## Product implication and closure

This audit narrows the next investigation: the saved hierarchy and invocation
links are complete, and the native conflicts survive the recorded affine
transform. It also makes incomplete primary crop coverage and the strong
padding-overlap pattern visible without inventing source text. A fresh training
run would not, by itself, resolve which native geometry contract is appropriate
or supply the missing pixel evidence.

Any next experiment needs its own scope and must preserve these records,
unknowns and original parser failures. This audit is closed and must not be
rerun as an unfinished task. It changes no production parser, selector, model,
UI default, action policy or release gate. `owner_identity_verified`,
`actionable`, `model_promoted` and `ready_for_user_acceptance` all remain false;
action execution remains `none`.

The original private input archive is preserved byte-for-byte alongside the new
private diagnostic, freeze, run claim and provenance receipts. Fresh public code
is referenced by published commit and hashes, without duplicating a Git checkout
into that private package. See the [aggregate output](audit-summary.json),
[execution receipt](execution-receipt.json), [provenance](provenance.json), and
[reader/runner documentation](../../../docs/SAVED_ACTOR_TEXT_GEOMETRY.md).
