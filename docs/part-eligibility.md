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

Initial scope: native local files supplied by a trusted caller; no JLC
converter invocation, real package drawing review or native editor commit
integration yet. Geometry/rotation/polarity are reviewer assertions, not
algorithmically verified. Multi-unit pin numbers with conflicting names,
inheritance, nonstandard unlabeled electrical pads are rejected; more
complex stacked/hidden pins, aliases, slot geometry and 3D validation need
real fixtures. The evidence schema uses reviewed JSON pin maps rather
than assuming the extraction model can produce verified mappings.
The public require() boundary is not yet enforced on every schematic
commit; that must be wired into the exact part selection workflow.
