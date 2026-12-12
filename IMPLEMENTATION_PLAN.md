# CircuitCity — Implementation order

Status: initial dependency-checked roadmap, 2026-12-12. Architecture: [DESIGN.md](DESIGN.md). Scope and acceptance criteria: [GitHub issues](https://github.com/2-9-4/CircuitCity/issues). This is an engineering sequence, not a calendar estimate. All issues are planned, not completed. Issue numbers are stable; phase/task labels group related work but are NOT execution order.

## 1. What to do first

Start #1 and #2 concurrently. Do not start by creating agents or a full GUI.

- #1: use real pinned KiCad 10 fixtures to determine which existing CAD tools support hierarchical sheets, repeated instances, surgical edits and native PCB/block reuse. Prove edit/save in stock KiCad and resume without data loss. Publish the backend ADR and regression fixtures.
- #2: build a minimal installable Python package, CLI, test/CI system, project workspace and storage migrations. No provider keys needed in CI.
- As soon as #2 is done, start #3 (contracts) and #8 (catalog). With #3 done, launch #4 (scheduler), #5 (direct inference), #12 (electrical contracts), and #13 once #1 is also done. #11 can begin when #8 finishes.
- After #5, start #33 (MCP bridge) and #9 (datasheets, once #8 is done). After #33, #6 (external agent runners), then #43 (persistent engineering sessions). Do not implement a bespoke multi-turn agent loop.
- Use fake runners and CAD/evidence fixtures to develop in parallel. Passing a mock test is not evidence that a real provider or CAD integration is qualified.

## 2. Workstreams and handoffs

| Workstream | Sequence (arrows mean handoff, not exhaustive dependency list) | Output to other workstreams |
| --- | --- | --- |
| Native CAD | #1 → #13 → #14/#15 → #16 | Native KiCad edit/parse/patch, stable IDs, block assets, review fixtures |
| Core workflow | #2 → #3 → #4 → #17 → #18 | Typed task contracts, durable scheduler, approvals and architecture DAG |
| AI execution | #3 → #5 → #33 → #6 → #43 → #7 | Direct cheap inference, shared tools, external runner adapters, persistent engineering sessions, qualified profiles |
| Parts knowledge | #2 → #8 → #9 → #10; #8 → #11 | Verified part/footprint lookup, facts, sourcing policies |
| Electrical design | #3 → #12 → #14/#15 → #19 | Interface checking, topology and review, integrated schematic |
| Schematic product | #17 → #18 → #19 → #20 → #21 → #22 | Complete reviewed schematic, BOM and first user-facing milestone |
| PCB | #22 → #23 → #24 → #26 → #25 → #27 → #28 | Mechanical constraints, floorplan, routing tools, local blocks, complete PCB |
| Release/learning | #22 → #32; #28 + #32 → #29 → #30; #28 → #31 | Hardened release, fabrication files, hardware feedback, full evaluation suite |

Do not mistake workstream arrows for the full graph: #14, for example, needs outputs from CAD, electrical, parts and AI workstreams. The table below is authoritative for immediate prerequisites.

## 3. AI execution architecture (revised)

The scheduler is always deterministic. The execution engine is distinct from the model provider:

| Execution engine | Supported/planned backend | Best use |
| --- | --- | --- |
| None | None | T0: SQL, calculations, rules, CAD, optimizers |
| Direct inference | Ollama local; optional explicit API adapters | T1: schema-bound extraction/classification, short structured tasks |
| Codex exec (SDK/app-server only if justified) | Ollama via --oss or isolated profile; supported native OpenAI login/API | T2/T3: iterative bounded engineering, tool use |
| Claude Code noninteractive (SDK if justified) | Ollama via Anthropic-compatible API; supported native Anthropic login/API | T2/T3: alternative iterative runner |

Ollama does not proxy Claude or ChatGPT subscriptions. Native-account modes are separate and subject to actual entitlement and terms. Official integration docs: [Ollama/Codex](https://docs.ollama.com/integrations/codex), [Ollama/Claude Code](https://docs.ollama.com/integrations/claude-code), [Codex platform](https://developers.openai.com/blog/codex-as-a-platform), [Claude Code](https://code.claude.com/docs/en/overview). Verify locally; do not assume feature parity or all models support tools/vision.

Implementation order: #5 interfaces and mock/direct runner → #33 fixture-backed typed tool registry + local restricted MCP bridge → #6 Codex first, Claude second, both local Ollama and supported native modes → #43 durable agent sessions with per-attempt grants → #7 measured routing policy. A runner/provider combination may be unavailable; mark it unqualified rather than block all development or silently switch to paid inference. At least one real local direct profile and one usable tool-capable agent profile should be demonstrated before claiming the AI foundation milestone; mock-only progress is allowed but not a milestone pass. Do not implement an agent loop to compensate for a model that fails qualification.

Shared Python service functions are authoritative. MCP transports typed tool calls for runners; deterministic tasks call those functions directly. Task-scoped grants, read-only inputs, scratch proposals, independent verification/commit, network policy and budget enforcement apply to every engine. No agent can schedule arbitrary work, grant permissions or approve results. T1 tasks should avoid the overhead of a full coding harness; T2/T3 tasks may use direct inference if sufficiently capable. Choose the cheapest demonstrated profile for each task, with bounded escalation and explicit no-paid-fallback policy.

## 4. Exact issue dependencies

Every prerequisite below is a hard completion/acceptance dependency unless explicitly noted in section 6 as early fixture work. Transitive prerequisites are intentionally omitted. These are implementation dependencies, NOT the runtime board design workflow. Runtime circuit dependencies are separately described in DESIGN.md.

| Issue | Immediate prerequisites | Deliverable |
| --- | --- | --- |
| [#1](https://github.com/2-9-4/CircuitCity/issues/1) | None | CAD backend ADR and native round-trip proof |
| [#2](https://github.com/2-9-4/CircuitCity/issues/2) | None | Installable package, CI, workspace and fixtures |
| [#3](https://github.com/2-9-4/CircuitCity/issues/3) | [#2](https://github.com/2-9-4/CircuitCity/issues/2) | Versioned task/artifact/profile schemas |
| [#4](https://github.com/2-9-4/CircuitCity/issues/4) | [#3](https://github.com/2-9-4/CircuitCity/issues/3) | Durable DAG, gates and mock task execution |
| [#5](https://github.com/2-9-4/CircuitCity/issues/5) | [#3](https://github.com/2-9-4/CircuitCity/issues/3) | Direct Ollama, mock runner, profile interface |
| [#6](https://github.com/2-9-4/CircuitCity/issues/6) | [#5](https://github.com/2-9-4/CircuitCity/issues/5), [#33](https://github.com/2-9-4/CircuitCity/issues/33) | Existing agent runners with local and native backends |
| [#43](https://github.com/2-9-4/CircuitCity/issues/43) | [#4](https://github.com/2-9-4/CircuitCity/issues/4), [#6](https://github.com/2-9-4/CircuitCity/issues/6), [#33](https://github.com/2-9-4/CircuitCity/issues/33) | Persistent agent sessions, typed handoff, fresh attempt capabilities |
| [#7](https://github.com/2-9-4/CircuitCity/issues/7) | [#5](https://github.com/2-9-4/CircuitCity/issues/5), [#6](https://github.com/2-9-4/CircuitCity/issues/6), [#43](https://github.com/2-9-4/CircuitCity/issues/43) | Qualified cheap-first execution-profile routing |
| [#8](https://github.com/2-9-4/CircuitCity/issues/8) | [#2](https://github.com/2-9-4/CircuitCity/issues/2) | Local indexed supplier catalog |
| [#9](https://github.com/2-9-4/CircuitCity/issues/9) | [#3](https://github.com/2-9-4/CircuitCity/issues/3), [#5](https://github.com/2-9-4/CircuitCity/issues/5), [#8](https://github.com/2-9-4/CircuitCity/issues/8) | Verified datasheet/evidence cache, manual upload |
| [#10](https://github.com/2-9-4/CircuitCity/issues/10) | [#1](https://github.com/2-9-4/CircuitCity/issues/1), [#9](https://github.com/2-9-4/CircuitCity/issues/9) | Part eligibility and verified KiCad assets |
| [#11](https://github.com/2-9-4/CircuitCity/issues/11) | [#8](https://github.com/2-9-4/CircuitCity/issues/8) | Inventory and assembly policy |
| [#12](https://github.com/2-9-4/CircuitCity/issues/12) | [#3](https://github.com/2-9-4/CircuitCity/issues/3) | Electrical port contracts and checkers |
| [#13](https://github.com/2-9-4/CircuitCity/issues/13) | [#1](https://github.com/2-9-4/CircuitCity/issues/1), [#3](https://github.com/2-9-4/CircuitCity/issues/3) | Surgical native schematic edits and human-edit reconciliation |
| [#14](https://github.com/2-9-4/CircuitCity/issues/14) | [#4](https://github.com/2-9-4/CircuitCity/issues/4), [#7](https://github.com/2-9-4/CircuitCity/issues/7), [#10](https://github.com/2-9-4/CircuitCity/issues/10), [#12](https://github.com/2-9-4/CircuitCity/issues/12), [#13](https://github.com/2-9-4/CircuitCity/issues/13), [#33](https://github.com/2-9-4/CircuitCity/issues/33) | First evidence-grounded single-block design |
| [#15](https://github.com/2-9-4/CircuitCity/issues/15) | [#4](https://github.com/2-9-4/CircuitCity/issues/4), [#7](https://github.com/2-9-4/CircuitCity/issues/7), [#12](https://github.com/2-9-4/CircuitCity/issues/12), [#13](https://github.com/2-9-4/CircuitCity/issues/13), [#33](https://github.com/2-9-4/CircuitCity/issues/33) | Independent netlist/schematic review and bounded repair |
| [#16](https://github.com/2-9-4/CircuitCity/issues/16) | [#14](https://github.com/2-9-4/CircuitCity/issues/14), [#15](https://github.com/2-9-4/CircuitCity/issues/15) | Qualified native schematic library and reuse |
| [#17](https://github.com/2-9-4/CircuitCity/issues/17) | [#4](https://github.com/2-9-4/CircuitCity/issues/4), [#7](https://github.com/2-9-4/CircuitCity/issues/7) | Requirements workflow and workspace UI |
| [#18](https://github.com/2-9-4/CircuitCity/issues/18) | [#12](https://github.com/2-9-4/CircuitCity/issues/12), [#17](https://github.com/2-9-4/CircuitCity/issues/17) | Architecture, dependency groups and variants |
| [#19](https://github.com/2-9-4/CircuitCity/issues/19) | [#14](https://github.com/2-9-4/CircuitCity/issues/14), [#18](https://github.com/2-9-4/CircuitCity/issues/18) | Integrated top-level schematic, power and pin assignment |
| [#20](https://github.com/2-9-4/CircuitCity/issues/20) | [#11](https://github.com/2-9-4/CircuitCity/issues/11), [#19](https://github.com/2-9-4/CircuitCity/issues/19) | Exact BOM optimization |
| [#21](https://github.com/2-9-4/CircuitCity/issues/21) | [#15](https://github.com/2-9-4/CircuitCity/issues/15), [#20](https://github.com/2-9-4/CircuitCity/issues/20) | Variant comparison and schematic approval |
| [#22](https://github.com/2-9-4/CircuitCity/issues/22) | [#16](https://github.com/2-9-4/CircuitCity/issues/16), [#21](https://github.com/2-9-4/CircuitCity/issues/21) | Complete schematic vertical slice and native edit/resume |
| [#23](https://github.com/2-9-4/CircuitCity/issues/23) | [#22](https://github.com/2-9-4/CircuitCity/issues/22) | Mechanical/connector editor |
| [#24](https://github.com/2-9-4/CircuitCity/issues/24) | [#12](https://github.com/2-9-4/CircuitCity/issues/12), [#23](https://github.com/2-9-4/CircuitCity/issues/23) | Stackup and coarse block floorplan |
| [#25](https://github.com/2-9-4/CircuitCity/issues/25) | [#16](https://github.com/2-9-4/CircuitCity/issues/16), [#24](https://github.com/2-9-4/CircuitCity/issues/24), [#26](https://github.com/2-9-4/CircuitCity/issues/26) | Reusable native routed blocks |
| [#26](https://github.com/2-9-4/CircuitCity/issues/26) | [#1](https://github.com/2-9-4/CircuitCity/issues/1), [#24](https://github.com/2-9-4/CircuitCity/issues/24) | Standalone routing primitives and critical net fixtures |
| [#27](https://github.com/2-9-4/CircuitCity/issues/27) | [#25](https://github.com/2-9-4/CircuitCity/issues/25), [#26](https://github.com/2-9-4/CircuitCity/issues/26) | Global placement/routing and repair |
| [#28](https://github.com/2-9-4/CircuitCity/issues/28) | [#15](https://github.com/2-9-4/CircuitCity/issues/15), [#27](https://github.com/2-9-4/CircuitCity/issues/27) | Independent board verification |
| [#29](https://github.com/2-9-4/CircuitCity/issues/29) | [#28](https://github.com/2-9-4/CircuitCity/issues/28), [#32](https://github.com/2-9-4/CircuitCity/issues/32) | Manufacturing export and release approval |
| [#30](https://github.com/2-9-4/CircuitCity/issues/30) | [#16](https://github.com/2-9-4/CircuitCity/issues/16), [#29](https://github.com/2-9-4/CircuitCity/issues/29) | Bring-up and measured qualification |
| [#31](https://github.com/2-9-4/CircuitCity/issues/31) | [#7](https://github.com/2-9-4/CircuitCity/issues/7), [#22](https://github.com/2-9-4/CircuitCity/issues/22), [#28](https://github.com/2-9-4/CircuitCity/issues/28) | Expanded benchmark/model regression suite |
| [#32](https://github.com/2-9-4/CircuitCity/issues/32) | [#6](https://github.com/2-9-4/CircuitCity/issues/6), [#9](https://github.com/2-9-4/CircuitCity/issues/9), [#13](https://github.com/2-9-4/CircuitCity/issues/13), [#22](https://github.com/2-9-4/CircuitCity/issues/22) | Release hardening audit |
| [#33](https://github.com/2-9-4/CircuitCity/issues/33) | [#3](https://github.com/2-9-4/CircuitCity/issues/3), [#5](https://github.com/2-9-4/CircuitCity/issues/5) | Shared typed tools and task-scoped MCP bridge |

## 5. Topological execution waves

This is one valid breadth-first ordering computed from the issue prerequisite graph. All issues in a row can run in parallel given their prerequisites. Do not wait for an entire wave to finish if a downstream issue's own prerequisites have already passed. With one developer, complete the ready issue that unlocks the most useful downstream work; with several, assign distinct workstreams. Waves are not durations or promises.

| Wave | Parallel-ready issues | Focus |
| --- | --- | --- |
| 1 | [#1](https://github.com/2-9-4/CircuitCity/issues/1), [#2](https://github.com/2-9-4/CircuitCity/issues/2) | CAD backend ADR and native round-trip proof; Installable package, CI, workspace and fixtures |
| 2 | [#3](https://github.com/2-9-4/CircuitCity/issues/3), [#8](https://github.com/2-9-4/CircuitCity/issues/8) | Versioned task/artifact/profile schemas; Local indexed supplier catalog |
| 3 | [#4](https://github.com/2-9-4/CircuitCity/issues/4), [#5](https://github.com/2-9-4/CircuitCity/issues/5), [#11](https://github.com/2-9-4/CircuitCity/issues/11), [#12](https://github.com/2-9-4/CircuitCity/issues/12), [#13](https://github.com/2-9-4/CircuitCity/issues/13) | Durable DAG, gates and mock task execution; Direct Ollama, mock runner, profile interface; Inventory and assembly policy; Electrical port contracts and checkers; Surgical native schematic edits and human-edit reconciliation |
| 4 | [#9](https://github.com/2-9-4/CircuitCity/issues/9), [#33](https://github.com/2-9-4/CircuitCity/issues/33) | Verified datasheet/evidence cache, manual upload; Shared typed tools and task-scoped MCP bridge |
| 5 | [#6](https://github.com/2-9-4/CircuitCity/issues/6), [#10](https://github.com/2-9-4/CircuitCity/issues/10) | Existing agent runners with local and native backends; Part eligibility and verified KiCad assets |
| 6 | [#7](https://github.com/2-9-4/CircuitCity/issues/7) | Qualified cheap-first execution-profile routing |
| 7 | [#14](https://github.com/2-9-4/CircuitCity/issues/14), [#15](https://github.com/2-9-4/CircuitCity/issues/15), [#17](https://github.com/2-9-4/CircuitCity/issues/17) | First evidence-grounded single-block design; Independent netlist/schematic review and bounded repair; Requirements workflow and workspace UI |
| 8 | [#16](https://github.com/2-9-4/CircuitCity/issues/16), [#18](https://github.com/2-9-4/CircuitCity/issues/18) | Qualified native schematic library and reuse; Architecture, dependency groups and variants |
| 9 | [#19](https://github.com/2-9-4/CircuitCity/issues/19) | Integrated top-level schematic, power and pin assignment |
| 10 | [#20](https://github.com/2-9-4/CircuitCity/issues/20) | Exact BOM optimization |
| 11 | [#21](https://github.com/2-9-4/CircuitCity/issues/21) | Variant comparison and schematic approval |
| 12 | [#22](https://github.com/2-9-4/CircuitCity/issues/22) | Complete schematic vertical slice and native edit/resume |
| 13 | [#23](https://github.com/2-9-4/CircuitCity/issues/23), [#32](https://github.com/2-9-4/CircuitCity/issues/32) | Mechanical/connector editor; Release hardening audit |
| 14 | [#24](https://github.com/2-9-4/CircuitCity/issues/24) | Stackup and coarse block floorplan |
| 15 | [#26](https://github.com/2-9-4/CircuitCity/issues/26) | Standalone routing primitives and critical net fixtures |
| 16 | [#25](https://github.com/2-9-4/CircuitCity/issues/25) | Reusable native routed blocks |
| 17 | [#27](https://github.com/2-9-4/CircuitCity/issues/27) | Global placement/routing and repair |
| 18 | [#28](https://github.com/2-9-4/CircuitCity/issues/28) | Independent board verification |
| 19 | [#29](https://github.com/2-9-4/CircuitCity/issues/29), [#31](https://github.com/2-9-4/CircuitCity/issues/31) | Manufacturing export and release approval; Expanded benchmark/model regression suite |
| 20 | [#30](https://github.com/2-9-4/CircuitCity/issues/30) | Bring-up and measured qualification |

Mermaid overview (edges show the main handoffs; the exact table above controls scheduling):

```mermaid
flowchart TD
    CAD["#1 CAD spike"] --> EDIT["#13 Native editor"]
    BOOT["#2 Bootstrap"] --> CONTRACT["#3 Contracts"]
    BOOT --> CAT["#8 Catalog"]
    CONTRACT --> SCHED["#4 Scheduler"]
    CONTRACT --> DIRECT["#5 Direct Ollama"]
    CONTRACT --> ELEC["#12 Electrical checks"]
    CONTRACT --> EDIT
    DIRECT --> MCP["#33 MCP bridge"]
    MCP --> RUN["#6 External runners"]
    RUN --> ROUTE["#7 Profile routing"]
    CAT --> DOCS["#9 Evidence"]
    DIRECT --> DOCS
    DOCS --> ASSET["#10 Verified parts"]
    CAD --> ASSET
    CAT --> INV["#11 Inventory"]
    ASSET --> BLOCK["#14 Block design"]
    EDIT --> BLOCK
    ELEC --> BLOCK
    ROUTE --> BLOCK
    SCHED --> BLOCK
    EDIT --> REVIEW["#15 Review"]
    ROUTE --> REVIEW
    ELEC --> REVIEW
    BLOCK --> LIB["#16 Reuse"]
    REVIEW --> LIB
    SCHED --> UI["#17 Requirements"]
    ROUTE --> UI
    UI --> ARCH["#18 Architecture"]
    ELEC --> ARCH
    BLOCK --> INTEG["#19 Integrate"]
    ARCH --> INTEG
    INTEG --> BOM["#20 BOM"]
    INV --> BOM
    BOM --> APPROVE["#21 Approve"]
    REVIEW --> APPROVE
    APPROVE --> SCHEM["#22 Schematic milestone"]
    LIB --> SCHEM
    SCHEM --> MECH["#23 Mechanics"]
    MECH --> FLOOR["#24 Floorplan"]
    FLOOR --> PRIM["#26 Routing primitives"]
    PRIM --> LOCAL["#25 Local layout blocks"]
    LIB --> LOCAL
    LOCAL --> GLOBAL["#27 Global route"]
    GLOBAL --> VERIFY["#28 Board verification"]
    SCHEM --> HARD["#32 Hardening"]
    HARD --> RELEASE["#29 Release"]
    VERIFY --> RELEASE
    RELEASE --> BRING["#30 Bring-up"]
    VERIFY --> BENCH["#31 Expanded evaluation"]
```

## 6. Start early without creating circular dependencies

- #7 router can be built against mock/direct profiles while #6 is in progress; real runner profile qualification is required before closing #7.
- #9 PDF indexing/acquisition and #10 asset import can be tested with saved fixtures before full provider qualification; exact MPN eligibility cannot be waived.
- #14 initial single-block design uses a no-match reuse lookup stub until #16. #15 builds seeded fault/review fixtures in parallel. Once #14 and #15 work, #16 stores/instantiates qualified blocks and connects the reuse lookup. #22 tests both new design and reuse end to end.
- #17 UI shell and approval screens can be implemented against fake task results as soon as #3/#4 interfaces stabilize; final acceptance uses #7. Avoid investing in a complete UI before the CLI vertical slice.
- #20 optimizer can be written with synthetic candidate sets while #19 is built; its integration/acceptance waits for actual netlist + inventory. Exact MPN changes re-run the checks.
- #26 critical-routing primitives use standalone stackup and board fixtures before reusable local layouts exist. #25 consumes them; #27 integrates them. Do not invert this dependency.
- #28 verification unit tests, #31 benchmark construction and #32 permission/recovery tests start with earlier subsystems, not after the full board. #32 is a final audit; sandboxing, network restrictions and immutable/atomic commits are foundational requirements of #4/#5/#6/#9/#13/#33.

## 7. Milestones and acceptance gates

| Milestone | Required issues (plus transitive deps) | Demonstration required |
| --- | --- | --- |
| M0 Foundation | #1–#7, #33 | Native KiCad round-trip; restartable deterministic workflow; direct local structured inference and tool-capable external runner; profile qualification, access denial and failure tests |
| M1 Knowledge | #8–#11 | Local catalog search, no-datasheet denial, manual document upload/resume, verified native symbol/footprint, inventory toggle |
| M2 Single block | #12–#16 | Real reviewed native KiCad buck or RS485 sheet with port contract and evidence; correct repeat instantiation, user edits preserved, known fault caught |
| M3 Schematic MVP | #17–#22 | Full ESP32-C3 USB-C or RS485 board from vague prompt through approval, integrated schematic, reviewed exact BOM, native human edit/resume, reuse and traceability |
| M4 PCB | #23–#28 | Editable four-layer board, connector constraints, qualified layout reuse, critical interconnect, global routes, verified connectivity/DRC or explicit blockage; human changes preserved |
| M5 Release and learning | #29–#32 | Human-approved fabrication outputs from exact hashes, measured bring-up records, regression/evaluation report and hardened recovery/permission audit |

At each gate, record commands, actual artifact paths/hashes, test outcomes, limitations, unsupported configurations and the ADR for any significant architectural choice. Failed or unknown tests do not equal pass. No AI-generated board is automatically hardware validated. M3 is the first intended usable product; do not require automated layout to use it. A user can complete the PCB in native KiCad and return it for verification.

## 8. Working rules for implementers

1. Before selecting an issue, check its live GitHub status and direct prerequisites. A closed issue without its acceptance evidence is not a valid dependency handoff. If the graph changes, update this plan and the issue prerequisite fields together.
2. Start with narrow tests/fixtures; implement the smallest vertical slice, then add edge cases. Separate deterministic functions from model prompts. Do not close an issue based on a README or a successful demo alone.
3. Record test commands and results in the PR/issue. Offline CI uses mocks; opt-in real CAD/provider smoke tests must report actual versions. No secrets, raw tokens, arbitrary web access or automatic procurement.
4. Preserve native CAD files and user edits. No mandatory atopile/compiled format. If a backend cannot round-trip, adapt or replace it.
5. No issue is an excuse to bypass mandatory electrical evidence, authorization, review or release gates. If blocked, state why and work on an independent ready issue.

## 9. Known uncertainties

Exact KiCad API and block fidelity, runner compatibility with local models and subscription entitlements, quality of low-cost model profiles, routing capability, data/library licensing, and actual electrical correctness all require experiments. No implementation has been benchmarked here. The issue graph was checked for cycles and missing dependencies when this document was generated; it represents planned sequencing, not a measured critical path or work duration.
