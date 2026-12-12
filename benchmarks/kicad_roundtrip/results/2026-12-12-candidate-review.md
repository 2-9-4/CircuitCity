# Candidate decision review — 2026-12-12

## Upstream snapshot

GitHub repository metadata and default-branch commit endpoint retrieved on 2026-12-12. These are observed head revisions, not installed versions; commit dates are committer dates, not release dates. All four repositories were reported as not archived. SPDX identifiers from GitHub metadata, not a transitive license audit.

| Repository | SPDX | Observed head | Commit date UTC |
|---|---|---|---|
| [kicad-tools](https://github.com/2AMLogic/kicad-tools/tree/c64c2196522d00ace5e17b7fb5e84cc1c79d5e5f) | MIT | c64c2196522d00ace5e17b7fb5e84cc1c79d5e5f | 2026-12-12 |
| [Gordian](https://github.com/Gordian-EDA/agent/tree/fb5364ba3b75c1c2fef9000aa0aace42828ff9dd) | Apache-2.0 | fb5364ba3b75c1c2fef9000aa0aace42828ff9dd | 2026-09-08 |
| [kicad-sch-api](https://github.com/circuit-synth/kicad-sch-api/tree/505bca23e91cf3fa6e3b66976e529e775eada3ba) | MIT | 505bca23e91cf3fa6e3b66976e529e775eada3ba | 2025-12-05 |
| [atopile](https://github.com/atopile/atopile/tree/619eda7f777558a3e500dbad9cc2941712881495) | MIT | 619eda7f777558a3e500dbad9cc2941712881495 | 2026-03-11 |

Activity indicators are not proof of release quality or compatibility. The actual sch-api 0.5.6 test was performed independently of the observed repository head.

## Decision and reuse opportunities

- **Direct native structural edits:** selected for authoritative schematic writes on KiCad 10.0.9. Fixture tests passed note insertion, shared value change, hierarchy generation, human resume, leaf fork, and netlist verification. Extend typed patch primitives rather than adopt a whole-file serializer.
- **pcbnew:** optional pinned KiCad 10 board worker; value update passed object parity against native F8. Do not make SWIG a permanent interface: [KiCad developer documentation](https://dev-docs.kicad.org/en/apis-and-binding/pcbnew/) states planned removal in 11. Put behind an adapter. Complex geometry not yet qualified.
- **IPC/kicad-python:** future primary live-editor integration candidate. [Official API status](https://dev-docs.kicad.org/en/apis-and-binding/ipc-api/for-addon-developers/) states that KiCad 9/10 need a running GUI, PCB-only plugin support; KiCad 11 adds headless IPC and schematic plugins. Reject IPC as required headless KiCad 10 backend based on documented limits. Live PCB edit not executed; defer to an optional integration task, not a claimed pass. Check exact binding license and API versions before adoption.
- **kicad-sch-api:** tested 0.5.6, drops explicit native properties on note save; do not use unrestricted existing-file serialization. Potential read/generate-new-fragment utility, optional only.
- **kicad-tools:** first candidate for reusable Python net tracing, report parsers, board placement, A* routing, trace optimization, fabrication profiles and parts cache. [Project README](https://github.com/2AMLogic/kicad-tools) documents these modules; native C++ acceleration may be needed for routing speed. No local read/write benchmark performed, no mandatory dependency selected. Qualify narrow operations on fixtures and import results as proposed edits, not as authority. Do not adopt its build/spec or agent orchestration.
- **Gordian:** [project architecture](https://github.com/Gordian-EDA/agent) describes sch-engine layout trees, kicad-symbol/footprint readers, geom, quality-facts, pcb-auto with Freerouting. Inspect deterministic arrangement, pin geometry and objective metrics for reuse. Compiler-style output not accepted as existing-file write authority without preservation evidence. No local runtime test; Rust integration overhead means borrow small algorithms first, not whole agent.
- **atopile:** [upstream README](https://github.com/atopile/atopile) describes declarative compiler and component selection. Algorithm reference for constraint solving, parametric selection, reusable modules; no mandatory runtime or alternative authoritative source. No local execution required under issue scope.

## Remaining gates

This is a backend selection, not certification of every candidate. Actual kicad-tools and Gordian fixture executions and live IPC mutation remain unmeasured; keep them optional/deferred and do not represent them as passes. Exact license texts, dependency audits and pinned distribution builds are required before incorporating third-party code. Permanent fixture bytes still need to be collected from the user's machine. The production adapter can proceed on demonstrated direct schematic operations; automated PCB topology and Design Block insertion, internal groups, complex geometry, locking and reconciliation remain future work. No new mandatory third-party compiler or model provider.
