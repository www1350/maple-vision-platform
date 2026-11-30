# Saved actor-text geometry audit

Human-facing date: **2026-12-01 (Asia/Shanghai)**. This is the separately registered
`actor-text-saved-geometry-audit-v1-20261130` increment. The identifier retains its
UTC registration date.

## Purpose and status

This increment reads the already saved actor-text records to distinguish a native
word/line geometry conflict from source crop rounding, padding, missing source
pixels, or an incomplete evidence link. It does not invoke OCR, a model, a state
estimator, a selector, native version discovery, or a replay. It does not train a
candidate or reopen either closed actor-text or actor-continuity experiment.

The increment is **closed** at the remotely published implementation
`d328ae4119cf63563040ae8fafb61f2add1c7e27`. Its 180 authored tests and independent
review preceded the one saved-data audit. The audit completed with zero new
runtime calls and preserved all 22 native word/line conflicts: 15 primary and
seven oracle, with maximum overhangs of 12 and 10 processed pixels respectively.
See the [complete saved result](../reports/recording-reviews/2026-12-01-saved-text-geometry/README.md).
The original 10 primary, 46 manual-line oracle, and 10 recomputation records
retain their separate meanings. The recomputation channel was checked for saved
byte identity only and was never classified again as an independent sample.

Read the [frozen protocol](../engineering/actor-text-saved-geometry-audit-v1.json),
the [closed actor-text result](ACTOR_TEXT_EVIDENCE.md), and the
[closed actor-continuity result](ACTOR_CONTINUITY.md). All 46 exact-text reference
values remain null. Identity, model promotion, release qualification and user
acceptance readiness remain false.

## What the reader proves

`src/maple_vision/saved_text_geometry.py` is a standard-library-only passive
reader. `audit_saved_actor_text_archive(archive, protocol, parent_protocol)` accepts
captured ZIP bytes, the new scope object, and the exact raw bytes of the old
protocol. It returns two detached JSON-compatible objects:

| Object | Contents | Intended destination |
| --- | --- | --- |
| `public_summary` | Fixed labels, digests, numeric aggregates, and explicit unknowns | Public report after review |
| `private_diagnostic` | All parsed native rows, raw text, source metadata, exact rational coordinates, region relations, and inventory | Private preserved evidence only |

The input archive must match the registered SHA-256 and byte length. ZIP member
paths must be canonical, unique after case folding, regular, unencrypted, and
bounded. Members are read into memory; the archive is never extracted. The old
execution receipt's file hashes, old implementation/protocol identities, input
bindings, frame identity, reference identity and source geometry are checked
before any result is published.

All registered primary and oracle reports must be present, with no extra channel
report silently discarded. The zero-caption primary frame is retained. Native
starts must be sequential, with one synchronous active call and a completed call
before its frame closes. Each frame's metadata query and OCR calls must match the
frozen producer's saved caption order, processed-input hash, and original output
bytes. Every saved native-output member must be accounted for. Identical bytes
do not establish a unique crop by themselves: the private record names the
producer-order basis and retains all equivalent-byte native IDs within that
frame.

Saved pixel hashes remain claims from the previous run unless actual pixel bytes
can be independently bound and checked. The schema-only inventory found no image
members in the small saved archive. This reader therefore reports source, crop
and processed pixel verification as unavailable; it creates no geometry overlays.
No larger video archive is needed or requested for this scope.

## Geometry and its limits

`inspect_native_tsv(raw, crop_bbox, scale=4, padding=10)` independently reads the
saved TSV. It does not call the production TSV parser. It validates column,
integer, hierarchy, confidence, text, byte and row bounds while preserving every
accepted physical row. Blank physical rows are rejected rather than disappearing
from the row count. `row_number` counts data rows excluding the header;
`tsv_line_number` locates the original physical line, with the header at line 1.
Missing, duplicate or out-of-order hierarchy parents remain
unresolved; no nearest-box fallback is used.

For each word with a unique valid parent line, the diagnostic retains the native
line box and word box and the four signed overhangs:

`[line_left - word_left, line_top - word_top, word_right - line_right, word_bottom - line_bottom]`.

A positive component means that side of the word extends beyond the parent line.
There is no fitted tolerance and no replacement of the native line with a union
of word boxes. Processed-image bounds, content bounds excluding padding, and
native parent containment are separate checks.

The recorded transform has nearest scaling by 4 and padding of 10 processed
pixels. Each coordinate has the exact rational inverse
`source = crop_origin + (processed - 10) / 4`. The reader retains an **unclipped
theoretical inverse for every row**, including rows in padding or beyond the
image. `source_bbox_rational` is only populated for a box inside the content
rectangle; `source_coordinate_valid` describes that metadata geometry condition,
not a verified pixel measurement. All pixel-verification flags remain false.

The same positive affine inverse is applied to line and word boxes. It must
preserve their containment relation. Changing source rounding cannot repair a
conflict already present in the native processed coordinate system. This is a
geometric statement; it neither proves the native producer promised line/word
containment nor proves any recognized string is correct. Producer TSV semantics
remain `unsupported_or_unknown`.

The public summary keeps primary and oracle conflict counts separate, including
content/padding/image membership, the four overhang side counts, and preservation
under the affine inverse. It also records bbox intersection and containment
between saved primary crops and the existing **partial** manual line references.
These region counts are not detection recall, background precision, text
accuracy, or new manual labels. The per-frame matrices remain private.

## Bounds and explicit failure behavior

| Resource | Limit |
| --- | ---: |
| Compressed archive | 16 MiB |
| Total uncompressed archive | 64 MiB |
| Archive members | 512 |
| Individual member / native TSV | 8 MiB |
| Native rows per crop | 4,096 |
| Total classified native rows | 65,536 |
| Processed area per crop | 4,194,304 pixels |
| Source dimension | 65,536 pixels |
| Private diagnostic JSON | 64 MiB |
| Public summary JSON | 64 KiB |

Unsupported structure, evidence drift, missing or extra channel/native files,
source mismatches, inconsistent event order, invalid null-text references, and
budget violations fail before successful publication. A structural hierarchy
ambiguity that can be retained produces an explicit unresolved-hierarchy status;
it does not silently assign a parent. Differences from the historical 22
word/line conflicts or maximum 12 processed-pixel overhang are reported as
historical discrepancies, never used to tune the reader toward those numbers.

Historical parser acceptance/rejection remains distinct from native process
completion and from text accuracy. The previous source reports' parser statuses
are preserved rather than reclassified by this diagnostic.

## Freeze and one-run execution

The public protocol was first committed locally before archive restoration. Its
identical tree was then published remotely after schema-only restoration and
before the actual audit. These are distinct chronological facts; the private
provenance bundle retains both commit identities and the original local commit
object. The implementation must pass authored tests and independent review, then
be committed and published remotely before the saved-data audit starts.

`scripts/audit_saved_actor_text_geometry.py` requires a private implementation
freeze receipt containing the exact published implementation commit/tree,
protocol identities, seven fixed source/protocol/test file hashes, completed
review/test gates, the sole absolute output destination, and a durable run-claim
path outside that output directory. The receipt records the reviewed external
publication decision; the runner does not query a remote service or discover a
new version during the audit.

The runner captures bounded regular files while rejecting symlinks, Windows
junctions and reparse points in every input, output and claim ancestor. It verifies
the executing runner bytes, and executes the captured reader bytes. It creates a
durable claim before analysis. Reusing the claim is rejected even if an output
directory has been removed; selecting another output directory is rejected by
the frozen destination. Neither success nor failure authorizes a retry.

A runtime guard blocks subprocess/native execution, network actions, and imports
of model, OCR, replay or product modules. A blocked attempt fails the run even if
the reader catches the initial exception. Before publication the runner checks
the archive, receipt and all frozen source bytes and file identities again. All
outputs are create-only. The final execution receipt is written after the
private diagnostic and public summary; a missing completion receipt means the
run was not completed. Failure receipts contain fixed reason codes, not raw
private exception messages.

These checks are an audit budget and provenance guard, not a general security
sandbox or a universal secret detector. The public projection is explicit and
the complete private result is reviewed before any public copy is committed.

After the sole audit had completed on the frozen Linux implementation, exact-head
Windows CI exposed that hosted NTFS can change Python's `st_ctime_ns` view during
the first read of a freshly materialized file. A post-run portability repair ignores
that unstable field on Windows only while retaining device/file ID, byte length and
mtime before/after checks; POSIX retains the original ctime check. This repair did
not participate in, rerun, rebind or alter the `d328ae41` execution or any saved
result. The same exact-head Windows gate also showed that Python normalizes a raw
ZIP backslash before exposing `ZipInfo.filename`; the repaired reader validates
`orig_filename` so POSIX archive-name rules are identical on every OS. The original
implementation identity remains the audit authority.

## Authored verification and product relevance

The new tests use authored TSV, ZIP records and temporary source trees. They
check hand-calculated fractional geometry, one-pixel conflicts, four-sided
overhangs without a fitted threshold, missing/duplicate hierarchy, input limits,
source/hash/event binding, separate channel coverage, empty primary frames,
order-based association, orphan output rejection, private/public separation,
one-run claims, and runtime/failure guards. They never open the private archive
or perform a new recognition call.

This increment can identify which saved coordinate relations are inconsistent
and which evidence needed to distinguish crop errors from native semantics is
absent. That can support a separately scoped next product change with an honest
validation target. It does not itself improve recognition accuracy, recover an
occluded owner, supply unknown text, or make the full application ready for user
acceptance. The existing product defaults and release gates are unchanged.
