# CircuitCity

Local-first AI-assisted schematic capture and PCB layout harness. Native KiCad projects are editable by humans throughout; deterministic tools own orchestration, numerical checks, CAD operations and optimization. Models provide bounded engineering judgment.

**Status:** foundation bootstrap in progress; native CAD experiments and offline workspace tooling available. The full design workflow is not implemented.

Read [DESIGN.md](DESIGN.md) for architecture, workflow, part evidence policy, provider support, model routing, native KiCad round-trip guarantees and verification.

For the exact work order, dependency graph, parallel workstreams and milestone acceptance gates, read [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md).

## Quick start

Linux, Python 3.10+, Git 2.28+:

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install '.[dev]'
circuitcity init ~/projects/my-board
circuitcity info ~/projects/my-board
python benchmarks/run_fixtures.py
```

See [foundation documentation](docs/bootstrap.md) for workspace layout, snapshots, migrations, local API, CI and optional pinned native KiCad checks.

## Implementation backlog

Stable phase/task identifiers in issue titles are dependency references. Issues within a phase may proceed in parallel when their prerequisites permit.

| Phase | Issues | Exit criterion |
| --- | --- | --- |
| P0 Foundation | [#1](../../issues/1) CAD evaluation, [#2](../../issues/2) bootstrap, [#3](../../issues/3) contracts, [#4](../../issues/4) scheduler, [#5](../../issues/5) direct inference, [#33](../../issues/33) shared MCP tools, [#6](../../issues/6) Codex/Claude runners, [#7](../../issues/7) profile routing | Native round-trip demonstrated; durable tasks and provider interfaces |
| P1 Knowledge | [#8](../../issues/8) catalog, [#9](../../issues/9) datasheets, [#10](../../issues/10) eligibility/assets, [#11](../../issues/11) inventory | Verified local parts service |
| P2 Subcircuits | [#12](../../issues/12) electrical contracts, [#13](../../issues/13) native editor, [#14](../../issues/14) block design, [#15](../../issues/15) review, [#16](../../issues/16) reusable blocks | Reviewed reusable native KiCad sheets |
| P3 Whole-board schematic | [#17](../../issues/17) requirements/UI, [#18](../../issues/18) architecture, [#19](../../issues/19) integration, [#20](../../issues/20) BOM solver, [#21](../../issues/21) comparison/approval, [#22](../../issues/22) vertical slice | First usable milestone: complete reviewed schematic and sourced BOM |
| P4 Layout | [#23](../../issues/23) mechanics, [#24](../../issues/24) floorplanning, [#25](../../issues/25) layout reuse, [#26](../../issues/26) critical routing, [#27](../../issues/27) global routing, [#28](../../issues/28) verification | Native editable PCB, verified or explicitly blocked |
| P5 Release | [#29](../../issues/29) export, [#30](../../issues/30) bring-up, [#31](../../issues/31) evaluations, [#32](../../issues/32) hardening | Human-approved manufacturing artifacts and measured feedback |

Start with #1 and #2 in parallel; do not defer the native CAD round-trip experiment until after agent development.

## Runtime model policy

- T0: deterministic software; no model call.
- T1: small fast model for bounded extraction/classification.
- T2: qualified engineering model for a single circuit or decision.
- T3: stronger reasoning/vision for architecture, tricky designs or independent high-risk review.

Use the cheapest qualified execution profile (runner + model), not the most powerful available model. Direct Ollama inference serves small tasks; existing Codex and Claude Code agent engines can use Ollama or their supported native accounts. Reuse task-scoped MCP tools; CircuitCity owns deterministic orchestration. Native authentication and subscription modes remain subject to entitlements and usage policies; paid API fallback is opt-in. No mandatory atopile or other electronics compiler.
