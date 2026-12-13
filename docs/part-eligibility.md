# Exact MPN library gate (#10, initial implementation)

Local-only LibraryCache consumes existing independently reviewed evidence
for the exact manufacturer, MPN and source revision. Mandatory fact names
are package (exact package identifier) and pin_map (JSON object mapping
physical pin/pad number strings to exact pin names, including exposed pads
and NC pins). Caller adds other required electrical facts. Conflicting
reviewed values or conditions block. It parses native .kicad_sym and
.kicad_mod bytes using the existing span parser, compares exact mapping
and electrical pad number set, and caches original native bytes by SHA-256.
No compiler or network. Optional STEP bytes are opaque and hash-bound.

Trusted reviewers must compare native geometry, pin 1/orientation, exposed
pad and polarity against the manufacturer drawing (explicitly review N/A).
The review binds the exact asset bytes, origin, exact identity and source
fact records. Changed assets/evidence or missing/corrupt cached bytes
require requalification. No automatic review from a model. Reuse via
check/require. Generic placeholders remain outside the exact-MPN gate.

Native local files are supplied by a trusted caller; no JLC converter
invocation or actual manufacturer drawing review in the fixture. Geometry/rotation/polarity are reviewer assertions, not
algorithmically verified. Multi-unit pin numbers with conflicting names,
inheritance, nonstandard unlabeled electrical pads are rejected; more
complex stacked/hidden pins, aliases, slot geometry and 3D validation need
real fixtures. The evidence schema uses reviewed JSON pin maps rather
than assuming the extraction model can produce verified mappings.
The canonical exact-MPN selection gate is described below.

## Native selection boundary

A reviewed bundle manifest is stored alongside the immutable native assets;
load(key) recovers bytes and rechecks the recorded required facts, exact
identity and review. Legacy reviews without manifests must be reviewed again.
The native Editor checks every schematic in its snapshot at prepare and
commit. Canonical instance properties are Manufacturer, MPN and CircuitCity
Bundle (reviewed key). No nonempty MPN or bundle key may pass without all
three fields and a configured LibraryCache. It checks the exact embedded
symbol definition (except top-level library nickname) and exact project-local
footprint bytes via a CircuitCity fp-lib-table entry with URI
${KIPRJMOD}/CircuitCity.pretty. Existing selections cannot silently be cleared
on a surviving symbol UUID. A symbol may be deleted. Generic placeholders
and human GUI edits remain possible; noncanonical fields/Value strings are
not inferred as exact selections. Final BOM export will need a separate
complete-selection gate (#20). Existing local files must be installed by a
trusted caller before staging; this does not automatically import external
libraries or mutate multiple native files in one transaction. Real drawing
review remains a trusted human action; exact structural matching deliberately
rejects format-changing KiCad reserialization until explicitly re-reviewed.

Local adapter: local_bundle extracts a single symbol and original library
header from a local .kicad_sym (up to 32 MiB), preserves the supplied native
footprint/model bytes, and never confers eligibility. Inherited symbols
must be resolved by a trusted import process. Use benchmarks/probe_library.py
to inspect installed native assets; output is not a review.
