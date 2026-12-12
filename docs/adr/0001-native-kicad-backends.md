# ADR 0001 — Native KiCad editing backends

Status: accepted backend direction for production implementation on KiCad 10.0.9, pending PR review/merge. Not a qualification of every operation.

## Decision under test

Use KiCad CLI as the independent headless netlist/ERC/DRC oracle. Compare surgical direct file edits with library operations; prefer an adapter that preserves user-authored native content, not a compiler as the design authority. Keep live IPC optional and board-specific until demonstrated. No mandatory provider or atopile.

| Candidate | License (upstream declared; verify exact pinned commit and bundled dependencies) | Current documented scope | Qualification |
|---|---|---|---|
| [kicad-sch-api](https://github.com/circuit-synth/kicad-sch-api) | MIT | schematic parsing, hierarchy, text, wire edits; older versions explicitly documented | 0.5.6 fails strict note preservation on KiCad 10.0.9; drops explicit show_name/do_not_autoplace flags; defaults not verified |
| [kicad-tools](https://github.com/2AMLogic/kicad-tools) | MIT | schematic/PCB parsing, geometry/routing, verification; check maintenance at pinned revision | CLI probes documented; edit adapter pending |
| [Gordian](https://github.com/Gordian-EDA/agent) | Apache-2.0 | deterministic compiler/placement/routing driven by design intent; inspect reusable primitives | no native surgical edit proven |
| [KiCad pcbnew / IPC](https://dev-docs.kicad.org/en/apis-and-binding/) | KiCad GPL family; bindings separately licensed; check exact components | legacy board SWIG API and live IPC; [KiCad 10 IPC plugin support is PCB-editor only](https://dev-docs.kicad.org/en/apis-and-binding/ipc-api/for-addon-developers/) | pcbnew value-only sync passed on 10.0.9; IPC pending, no assumed schematic CRUD |
| Direct structural patch | project code; no new dependency | narrow byte-preserving insertion; unknown objects retained | note and shared-definition value edits passed on KiCad 10.0.9 |
| [atopile](https://github.com/atopile/atopile) | audit before reuse | algorithm reference only | no mandatory runtime or compiler |

Sources: [KiCad 10 CLI](https://docs.kicad.org/10.0/en/cli/cli.html), [native schematic format](https://dev-docs.kicad.org/en/file-formats/sexpr-schematic/), [sch-api API](https://github.com/circuit-synth/kicad-sch-api/blob/main/docs/API_REFERENCE.md). Upstream documentation and claims are not measurements. Record last commit/release dates, SHA, license text and transitive licenses during local pinning; no maintenance ranking yet.

## Exit criteria

See benchmarks/kicad_roundtrip/README.md for the fixture, commands and remaining matrix. A backend must either demonstrate or explicitly reject each operation; combinations are allowed. A successful note insertion is only a smoke test. Hard gates: manual stock KiCad edit/save/reopen, hierarchy and repeated instance semantics, preserve unrelated geometry and UUIDs, native netlist consistency and rule-check execution, PCB update and block reuse. Production adapter (#13) additionally requires hash/lock protocol, rollback and semantic reconciliation. Do not close #1 based on this draft.

## Measured outcomes

[Initial user-reported measurement](../../benchmarks/kicad_roundtrip/results/2026-12-12-note-edit.md): direct editing passed twice; sch-api 0.5.6 preserved connectivity but rewrote existing objects. Provisional preference: direct structural edits for authoritative writes; candidate libraries remain useful for reads, algorithms and proposals, subject to further tests. Definition identity is source sheet + symbol UUID; instance identity includes hierarchical UUID path. Do not infer a unique symbol instance from symbol UUID alone. Full qualification remains open.

[Shared-definition value edit and detailed note diffs](../../benchmarks/kicad_roundtrip/results/2026-12-12-value-edit.md): direct changed only the intended definition and both instances, preserving connectivity. Two stale PCB parity findings detected as expected. sch-api discards explicit fields; unrestricted existing-file serialization is not acceptable under current preservation policy. Board value sync passed on all three tested paths.

[Board sync measurement](../../benchmarks/kicad_roundtrip/results/2026-12-12-board-sync.md): direct, pcbnew and stock GUI F8 all passed strict object preservation, recognized ordinary rule-entry equivalence and zero parity. Provisional direction: direct schematic writes; direct or pcbnew board operations with independent verification. New geometry, topology updates, IPC, Design Blocks and post-human-edit resumption remain to be qualified.

[Hierarchy generation measurement](../../benchmarks/kicad_roundtrip/results/2026-12-12-hierarchy.md): generated new shared sheet, two instances, four symbols in exported hierarchy, and six isolated nets; preserved original circuit and detected seeded disconnect. User visually inspected output; sheet title centering, label orientation and box sizing are deferred deterministic layout improvements. Fixture-specific generation qualified; topology sync, stock human-edit/resume and native Design Blocks remain pending.

[Topology and human resumption measurement](../../benchmarks/kicad_roundtrip/results/2026-12-12-topology-resume.md): native F8 added four new footprints without changing any original board objects, parity zero; real stock GUI edits to both schematic and PCB accepted as new baseline, surgical note insertion preserved them and all connectivity. Native graphical round-trip demonstrated. Automated topology sync and concurrent/electrical conflict handling remain separate production work. Design Block reuse is the next experiment; do not close #1 until the remaining matrix and candidate evidence are addressed.

[Native Design Block measurement](../../benchmarks/kicad_roundtrip/results/2026-12-12-design-blocks.md): two stock GUI insertions retained exact relative footprint and routed copper geometry, independent nets and instance paths, zero parity. Prefer native block assets for circuit/layout reuse, with separate intent metadata. Repeated symbol UUIDs do not prove shared physical files; scope definition edits by actual file and UUID. Automatic block insertion, more complex geometry and independent editing remain separate qualification tasks.

[Shared block edit measurement](../../benchmarks/kicad_roundtrip/results/2026-12-12-block-edit.md): user explicitly linked the second placement through KiCad's existing-sheet dialog. R1/R3 changed together; only affected footprint values updated, parity zero. Default to independent copies; offer linked definitions intentionally. A native group carrying library association is distinct from shared sheet linkage. Avoid redundant wrapping groups except when required by native operations; preserve provenance separately and verify before any removal. Leaf-sheet fork experiment passed.

[Leaf-sheet fork measurement](../../benchmarks/kicad_roundtrip/results/2026-12-12-fork.md): fork retained all schematic instance identities and zero parity without touching the board; R1-only edit and sync passed. Prefer ordinary hierarchical sheets containing native Design Block groups (insert block with Place as sheet disabled) rather than grouped sheet symbols. This user-suggested pattern still needs F8/layout reuse qualification. Preserve native group association, no silent ungrouping.

[Seeded PCB fault measurement](../../benchmarks/kicad_roundtrip/results/2026-12-12-pcb-fault.md): exact injected UUID identified, clearance 0.0500 mm versus required 0.2000 mm, source and schematic connectivity unchanged. One of two candidates produced a matching finding, as required.

## Selected implementation direction

Direct token-preserving native schematic edits and deterministic object generation; independent KiCad CLI oracle; native Design Blocks for reusable assets; optional pcbnew subprocess for demonstrated board operations on 10.0.9; future IPC adapter for migration. Never require legacy SWIG indefinitely or accept third-party whole-file rewriting without fixture-backed preservation. See [candidate review](../../benchmarks/kicad_roundtrip/results/2026-12-12-candidate-review.md) for upstream snapshots, licenses, maintenance indicators, reuse candidates and unmeasured limitations. Keep native F8 as topology fallback until an automated topology adapter is tested. Use independent copies by default, explicit linked definitions and verified leaf fork. Layout rules and internal group arrangement deferred to production. Do not block schematic adapter implementation on optional routing/IPC evaluations, but do not claim the entire comparison complete. Permanent native fixtures are now committed, with seven hashes matching prior reports and four newly recorded baseline hashes. Optional runtime comparisons are explicitly deferred to the production use cases below; no unmeasured backend is approved as an authoritative writer.

## Handoff and remaining qualification

- #13: production typed schematic operations, pin geometry/arrangement (compare kicad-tools/Gordian where useful), hash/lock/rollback, semantic conflicts; carry forward deterministic label orientation, sheet title centering and compact boxes. Direct backend selected for existing-file writes. No requirement to run alternative whole-file serializers in production.
- #16: native Design Block insertion and metadata, preferred group inside ordinary subsheet, independent/linked options, leaf fork generalization, verify native layout association.
- #25/#26/#27: automated PCB topology, block transforms, complex geometry/routing and optional kicad-tools, Gordian and IPC runtime trials before use. Evaluate licenses at pinned revisions; KiCad 10 SWIG only behind optional adapter.
- #2/#31: automated regression replay and CI/toolchain pinning. The fixture bytes are verified against recorded hashes where available; no fresh checkout replay claimed.

The initial spike demonstrates the chosen architecture; remaining runtime alternatives are explicitly not qualified and not prerequisites to #13. See fixtures/SHA256SUMS under the benchmark directory.
