# ADR 0001 — Native KiCad editing backends

Status: proposed; #1 spike in progress. Not a qualification or dependency selection.

## Decision under test

Use KiCad CLI as the independent headless netlist/ERC/DRC oracle. Compare surgical direct file edits with library operations; prefer an adapter that preserves user-authored native content, not a compiler as the design authority. Keep live IPC optional and board-specific until demonstrated. No mandatory provider or atopile.

| Candidate | License (upstream declared; verify exact pinned commit and bundled dependencies) | Current documented scope | Qualification |
|---|---|---|---|
| [kicad-sch-api](https://github.com/circuit-synth/kicad-sch-api) | MIT | schematic parsing, hierarchy, text, wire edits; older versions explicitly documented | initial note experiment scripted; KiCad 10 untested |
| [kicad-tools](https://github.com/2AMLogic/kicad-tools) | MIT | schematic/PCB parsing, geometry/routing, verification; check maintenance at pinned revision | CLI probes documented; edit adapter pending |
| [Gordian](https://github.com/Gordian-EDA/agent) | Apache-2.0 | deterministic compiler/placement/routing driven by design intent; inspect reusable primitives | no native surgical edit proven |
| [KiCad pcbnew / IPC](https://dev-docs.kicad.org/en/apis-and-binding/) | KiCad GPL family; bindings separately licensed; check exact components | legacy board SWIG API and live IPC; [KiCad 10 IPC plugin support is PCB-editor only](https://dev-docs.kicad.org/en/apis-and-binding/ipc-api/for-addon-developers/) | pending, no assumed schematic CRUD |
| Direct structural patch | project code; no new dependency | narrow byte-preserving insertion; unknown objects retained | scripted, pending real native fixture |
| [atopile](https://github.com/atopile/atopile) | audit before reuse | algorithm reference only | no mandatory runtime or compiler |

Sources: [KiCad 10 CLI](https://docs.kicad.org/10.0/en/cli/cli.html), [native schematic format](https://dev-docs.kicad.org/en/file-formats/sexpr-schematic/), [sch-api API](https://github.com/circuit-synth/kicad-sch-api/blob/main/docs/API_REFERENCE.md). Upstream documentation and claims are not measurements. Record last commit/release dates, SHA, license text and transitive licenses during local pinning; no maintenance ranking yet.

## Exit criteria

See benchmarks/kicad_roundtrip/README.md for the fixture, commands and remaining matrix. A backend must either demonstrate or explicitly reject each operation; combinations are allowed. A successful note insertion is only a smoke test. Hard gates: manual stock KiCad edit/save/reopen, hierarchy and repeated instance semantics, preserve unrelated geometry and UUIDs, native netlist consistency and rule-check execution, PCB update and block reuse. Production adapter (#13) additionally requires hash/lock protocol, rollback and semantic reconciliation. Do not close #1 based on this draft.

## Measured outcomes

None yet. Fill in with exact versions, fixture revision, logs, pass/fail/unsupported statuses and final decision. No package is mandated by this ADR.
