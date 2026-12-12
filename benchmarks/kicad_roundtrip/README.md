# Native CAD spike — issue #1

This is a runnable starting point, not a completed backend qualification. It is intentionally independent of the package bootstrap in #2. Python 3.10+, stock KiCad 10.0.x, no model or API key. The initial fixture is authored in stock KiCad rather than guessing its current file format. Use a disposable project; never point candidate tools at your production project.

## 1. Create the fixture (once)

1. In KiCad Manager create a project named **fixture** outside this repository, e.g. /tmp/cc-fixture/fixture. Use the directory containing fixture.kicad_pro and fixture.kicad_sch for PROJECT below.
2. Open the root schematic and create sheet A with filename channel.kicad_sch. Inside A place two vertical Device:R resistors (pin 1 up, pin 2 down), both 10k, with Resistor_SMD:R_0805_2012Metric footprints. Connect the lower pin of the first to the upper pin of the second, add local label MID to that wire. Connect the upper pin of the first to a hierarchical passive label IN, and the lower pin of the second to OUT.
3. In the root, add a second sheet B pointing to the *same* channel.kicad_sch. Import sheet pins IN and OUT on both sheets. Wire A's pins to distinct local labels A_IN/A_OUT and B's to B_IN/B_OUT. Do not join A and B nets. Annotate by sheet (R1/R2 on A, R3/R4 on B; correct manually if needed). Make sure pin 1 of R1 and R3 is the IN side. The expected netlist is exactly four resistors and six nets (two series junctions and four endpoints). Single-pin endpoint ERC warnings are intentional; this is not a manufacturable circuit.
4. Put a root text note HUMAN_ROOT and a child note HUMAN_CHILD somewhere visible; draw a graphic line or rectangle on each. Save all. Update PCB from Schematic (F8), place four footprints, add a rectangular Edge.Cuts outline, route the two MID connections; add some silk text and a zone if desired. Save and close all KiCad editors. Keep all project/library assets local; stock library tables may refer to the installed libraries.
5. Optional but recommended: archive this initial project separately. Open the original in stock KiCad again, move a sheet and its attached wires without disconnecting them, change HUMAN_ROOT, move one PCB footprint (repair its routing), change the silk note, save, close. Run the benchmark on this post-human-edit project. The test compares against the *saved human edits*, not the original geometry.

## 2. Run the benchmark

From the repo root (Linux example; use your actual fixture directory and exact installed KiCad patch version):

~~~sh
cd benchmarks/kicad_roundtrip
python3 -m unittest -v
kicad-cli --version
python3 spike.py /tmp/cc-fixture/fixture /tmp/cc-run-direct --version "$(kicad-cli --version)"
~~~

The output directory must not exist and must not be inside the source project. The script refuses other KiCad major/minor versions, symlinks and visible lock files. Keep editors closed; no attempt is made to lock concurrent editors. It creates independent project copies and leaves the original untouched.

Optional schematic API trial, in a dedicated virtual environment:

~~~sh
python3 -m venv /tmp/cc-sch-api
/tmp/cc-sch-api/bin/pip install kicad-sch-api
/tmp/cc-sch-api/bin/pip freeze > /tmp/cc-sch-api-freeze.txt
/tmp/cc-sch-api/bin/python spike.py /tmp/cc-fixture/fixture /tmp/cc-run-ksa --version "$(kicad-cli --version)" --backends direct sch-api
~~~

Pin the exact package version or upstream commit in the final evidence. Candidate code is optional and may fail against KiCad 10. The direct case inserts one native text object; the library case uses its documented text collection. Neither is allowed to change other native files. The comparison conservatively checks the multiset of immediate S-expression objects, including all nested tokens and UUIDs; formatting between tokens is ignored but changed token values, nested order, added/deleted objects are flagged. This is not a complete semantic equivalence engine. The native XML netlist compares references, values, footprints, instance paths, timestamps and named pin memberships, and validates the expected fixture wiring. Native ERC and DRC with schematic parity are recorded separately; status clean/violations/execution_failed is not a claim about electrical function. A note-edit pass does not imply ERC/DRC passed. The script exits nonzero for failed note experiments.

Inspect report.json, each project's files and evidence/*.log.json, netlist.xml, erc.json, drc.json. Reopen each passing project in stock KiCad, confirm notes/geometry, save, rerun on a fresh copy if desired (remove the CC_SPIKE_ADDED_NOTE marker first). Preserve evidence before saving. Report human verification separately; no automatic GUI claim.

## 3. Remaining experiments / how to extend

| Experiment | Direct | sch-api | kicad-tools | Gordian | pcbnew | IPC |
|---|---|---|---|---|---|---|
| Create hierarchy and repeated sheet | manual fixture | pending | pending | pending | N/A | pending/unsupported schematic CRUD |
| Note insertion | pass on 10.0.9 | strict preservation fail on 0.5.6 | pending | pending | N/A | pending/unsupported schematic CRUD |
| Existing note change / move symbol / add wire | pending | pending | pending | pending | N/A | pending |
| Native netlist/ERC/DRC parity | CLI oracle | CLI oracle | CLI oracle | CLI oracle | CLI oracle | CLI oracle |
| PCB targeted edit / update from schematic | manual baseline | pending | pending | pending | pending | pending |
| Native Design Block save/insert twice | manual protocol below | pending | pending | pending | pending | pending |

For the next adapter use a separate environment with kicad-tools pinned to a version or Git SHA. The documented CLI read probes: kct symbols ROOT, kct nets ROOT, kct bom ROOT, kct erc ROOT, kct drc BOARD. Save logs and pip freeze; do not treat a root-only symbol count as proof of hierarchical traversal. Implement its note edit via a documented API, then add it to apply_backend and the choices; use identical oracle checks. Gordian is an agent/compiler architecture, not yet an established file editor: inspect its deterministic Rust primitives first, and avoid paid inference in the benchmark. Use pcbnew only if import succeeds under the KiCad-distributed interpreter; record version and test LoadBoard/SaveBoard on copies before targeted footprint movement. For IPC use official kicad-python in a separate environment with the KiCad 10 PCB editor open on a scratch copy and API enabled. Confirm board document, change one silk text or footprint, save in GUI, compare native objects and DRC. Record unavailable APIs explicitly rather than substituting a different test.

Design Block manual protocol: save a selected two-resistor channel as a native Design Block, including its layout if supported by the installed release. Insert it twice in a fresh project, annotate, update PCB, check independent refs, paths and connectivity, unique UUIDs and transformed geometry. Edit one inserted block and ensure the other is unaffected (or record actual sharing semantics). Store the library asset, before/after project snapshots and CLI logs. Test schematic-to-PCB update with a changed footprint or additional resistor, verify unrelated routing, placement, zones and UUIDs preserved. Seed a disconnected pin and clearance violation to verify oracle behavior. Do not close #1 until all hard gates in DESIGN.md are verified or explicitly rejected with evidence and an alternate route.

## 4. Evidence to commit

Commit the saved native fixture (after removing user-specific local settings, backups and lock files), exact tool version and candidate lock/freeze or commit SHA, report JSON, native diffs, relevant ERC/DRC logs, manual outcomes and the ADR. Avoid machine-specific absolute library paths. Keep all outcomes, including failures. No private design data.

## 5. Follow-up on the first local results

See [recorded results](results/2026-12-12-note-edit.md). Run against the **existing** combined run directory before modifying its baseline or candidate outputs:

~~~sh
python3 -m unittest -v
python3 followup.py /tmp/cc-run-ksa /tmp/cc-run-value
~~~

No need to recreate the fixture or install any package. Inspect /tmp/cc-run-value/note-object-diffs.json for UUID-matched token diffs and anonymous objects; inspect report.json for affected refs R1/R3, expected_netlist_match and value_edit_pass. This changes just the Value token for one physical definition; both instances must change to 22k while R2/R4 remain 10k. The board is untouched intentionally. Copy the follow-up project before opening it in stock KiCad, run F8 to update the PCB, save, close, and preserve the before/after files and DRC report for the next experiment. A value-only pass does not establish PCB synchronization or manual GUI round-trip fidelity.

## 6. PCB synchronization experiment

From the successful value-edit output:

~~~sh
python3 -m unittest -v
python3 board_sync.py /tmp/cc-run-value /tmp/cc-run-board
~~~

Optional, if the system Python can import pcbnew (do not pip-install a random similarly named package):

~~~sh
/usr/bin/python3 -c 'import pcbnew; print(pcbnew.GetBuildVersion())'
python3 board_sync.py /tmp/cc-run-value /tmp/cc-run-board-pcbnew --pcbnew-python /usr/bin/python3
~~~

The direct path checks both reference and hierarchical schematic path before replacing only the two footprint Value tokens. The pcbnew worker uses LoadBoard/SetValue/SaveBoard on an independent copy; the comparator reports differences from the exact expected direct patch. Strict failure can reflect harmless serialization; inspect the diffs. Ordinary rule entries are compared conservatively when recognized (null means schema not checked). Parity must be zero; the initial expected parity count is two. No routing or topology changes are attempted.

For the real stock GUI reference, open /tmp/cc-run-board/gui-input/project/fixture.kicad_pro, update PCB from schematic (F8, inspect the proposed changes), save and close all editors. Then:

~~~sh
python3 board_sync.py /tmp/cc-run-value /tmp/cc-run-board-gui --gui-project /tmp/cc-run-board/gui-input/project
~~~

Send report.json from each run (or the compact backend summaries if large). The original value-run project stays untouched. Do not edit the baseline; if the optional worker fails, send worker.json. This is value-only synchronization, not general PCB update or Design Block qualification.

## 7. Programmatic hierarchy and circuit creation

Start from the synchronized direct board experiment (or GUI candidate). The script preserves the existing root objects and child/board files, emits a new child schematic with two 4.7k resistors and adds two sheet instances with root wires and local labels. It reads the cached Device:R library symbol and pin offsets from the stock-authored template, but emits all new geometry and instance records. Layout is fixture-specific, not an automatic placement solver.

~~~sh
python3 -m unittest -v
python3 create_hierarchy.py /tmp/cc-run-board/direct/project /tmp/cc-run-create --version 10.0.9
~~~

Expected: R5/R6 and R7/R8 are new distinct instances, six additional nets, existing R1–R4 and all six original nets unchanged. New child plus root are the only changed native files. Board intentionally stale; parity expected to report missing footprints, not used as pass criterion for this step. A seeded missing wire must alter exported connectivity; export failure is not accepted as detecting a valid fault. Report contains generation_pass, new/old connectivity, object preservation and evidence. Inspect root and new child in stock KiCad, verify visible geometry/labels and save a separate copy. If successful, the next topology synchronization trial is F8 on a copy, add/position the four new footprints, and check that the original board objects remain untouched. Do not run F8 on the generated evidence copy until it is archived.

## 8. Topology update and genuine human-edit resumption

The generation experiment passed; [layout feedback and results](results/2026-12-12-hierarchy.md) are recorded separately. No need to regenerate.

~~~sh
python3 -m unittest -v
python3 topology.py prepare /tmp/cc-run-create /tmp/cc-topology-input
~~~

Open /tmp/cc-topology-input/project/fixture.kicad_pro in stock KiCad. Run F8 to update PCB from schematic. Add the four new footprints; place them in free space (routing is not needed). Do not move the original footprints, traces or zones or change the schematic. Save the board, close both editors.

~~~sh
python3 topology.py verify /tmp/cc-topology-input /tmp/cc-topology-verified
jq 'del(.checks)' /tmp/cc-topology-verified/report.json
~~~

Expect R1–R8 with exact hierarchical paths and values, zero parity, original board objects unchanged. Strict comparison may flag benign net-number/serialization changes; inspect board-object-diffs.json before declaring fidelity failure. No requirement for the new footprints to be routed or DRC-clean. A pass prepares the second GUI copy automatically.

Open /tmp/cc-topology-verified/human-input/project/fixture.kicad_pro. Make actual graphical edits in both editors: move or edit a root note and change or add a board silkscreen text (or move a new unconnected footprint). Do not alter circuit connectivity, annotation, footprint values or paths. Save both, close both. Then:

~~~sh
python3 topology.py resume /tmp/cc-topology-verified /tmp/cc-resumed
jq 'del(.checks, .human_object_diffs)' /tmp/cc-resumed/report.json
~~~

This verifies actual object changes rather than whitespace only, adopts the saved human project as a new baseline, adds one new schematic note, and verifies all human edits survive including byte-identical board and child files. Keep human_object_diffs as evidence. GUI F8 and graphical resume are deliberately separate so unexpected native changes can be diagnosed; this is not yet a general automated topology update or conflict/reconciliation implementation.

## 9. Native Design Block schematic and copper reuse

See [KiCad 10 schematic documentation](https://docs.kicad.org/10.0/en/eeschema/eeschema.html) and [PCB documentation](https://docs.kicad.org/10.0/en/pcbnew/pcbnew.html), Design Blocks sections. Use a disposable copy of the synchronized original four-resistor project from section 6. For this fixture select the R1/R2 channel (22k/10k) and its existing MID route, straight track segments only. Do not select board outline or the second channel.

~~~sh
cp -a /tmp/cc-run-board/direct/project /tmp/cc-block-source
~~~

1. Open that copy in KiCad, enter the R1/R2 subsheet. Show Design Blocks panel (View > Panels > Design Blocks). Right click library tree, New Library, save /tmp/cc-block-library.kicad_blocks, choose global library table for this disposable library (remove entry after test). Right click library, Save Current Sheet as Design Block, name it SeriesPair.
2. In PCB editor select only R1/R2 and every segment of their MID connection. In Design Blocks panel right click SeriesPair, Update Design Block from Selection. Verify block now has both fragments. Save and close source.
3. Create a fresh KiCad project named blocktest, e.g. /tmp/cc-block-target/blocktest. Place SeriesPair twice, with Place as sheet AND Place as group checked, Keep annotations unchecked. Use separately created sheets, do not intentionally share their physical files. Import IN/OUT sheet pins if needed and attach distinct local labels (A_IN/A_OUT/B_IN/B_OUT). Keep nets independent. Annotate if needed.
4. F8 with Group footprints based on symbol groups enabled. In PCB editor select each linked footprint group, right click Apply Design Block Layout. Place both at separate translations, no rotations or mirroring, and do not manually route either MID net. Draw a board outline around them if desired. Save/close both editors. If group or layout application is unavailable, report the actual failure rather than manually reconstructing it.

~~~sh
python3 -m unittest -v
python3 design_blocks.py /tmp/cc-block-source /tmp/cc-block-target/blocktest /tmp/cc-block-library.kicad_blocks /tmp/cc-block-report --version 10.0.9
jq 'del(.source_checks,.target_checks)' /tmp/cc-block-report/report.json
~~~

The script checks two distinct hierarchical instances and six independent nets, matching resistor values, footprint identity/path, parity, and footprint geometry plus straight MID copper segments (relative positions, widths, layers) modulo translation against original R1/R2. It records the asset tree hashes and checks inputs unchanged. It does not assume DRC clean, verify arbitrary routed blocks, or automate GUI insertion. Target must contain exactly four resistors. If the source MID route contains arcs or vias, use a simple straight-segment route in the disposable source before exporting the block. Report if the library stores shared sheet definitions rather than independent files; do not change both instances to force a pass. After the first report, edit the value of one inserted block in a separate copy and record whether the other changes; independent-instance edit test is a separate step.

## 10. Design Block definition versus instance edits

The native reuse test passed. Determine actual sharing semantics and verify a value-only edit without another GUI operation:

~~~sh
python3 -m unittest -v
python3 block_edit.py /tmp/cc-block-report /tmp/cc-block-edit
jq 'del(.schematic_checks,.final_checks)' /tmp/cc-block-edit/report.json
~~~

The script inspects the two root sheet file references, predicts which instances share the selected R1 definition, changes its 22k value to 33k on a copy, checks the precise netlist delta and expected stale parity count, then synchronizes only affected PCB values. If both instances share one physical sheet, both corresponding resistor values must change; if independent files, only R1 changes. Both outcomes are valid measurements, not a forced independent-copy pass. The library and the previous evidence are untouched. A later production copy-on-write operation must preserve all unrelated paths and layout and is not implemented here.

## 11. Fork a linked Design Block definition

User chose linked sheets during the native second insertion; shared edit and PCB sync passed. Next, test unlinking at the physical schematic-file level (not removing library association or native groups):

~~~sh
python3 -m unittest -v
python3 fork_block.py /tmp/cc-block-edit /tmp/cc-block-fork
jq 'del(.fork_checks,.edit_checks,.final_checks)' /tmp/cc-block-fork/report.json
~~~

This fixture-specific test keeps the selected sheet UUID and all symbol UUIDs; retargets one sheet file, allocates a new child file root UUID and prunes only active project symbol instance records. Expect fork parity zero and identical board bytes/netlist before editing; then R1 changes 33k -> 47k while R3 remains 33k. Direct PCB sync must restore parity zero without altering any geometry. Original evidence and native block library untouched. If the source uses unexpected instance records, the script rejects the fixture rather than inventing new annotation. Reopen the synced project in stock KiCad if successful to inspect the now-independent child sheets. Native groups deliberately remain unchanged; removing a group or library link is a separate operation.

## 12. Seeded PCB clearance fault

The shared leaf-sheet fork passed. Run this on its synchronized output:

~~~sh
python3 -m unittest -v
python3 pcb_fault.py /tmp/cc-block-fork /tmp/cc-pcb-fault
jq 'del(.baseline) | .candidates |= map_values(del(.checks))' /tmp/cc-pcb-fault/report.json
~~~

Two independent copies receive a short straight track parallel to an existing track, on a distinct existing net, with nominal 0.05 mm copper edge gap (not a deliberate short). Test both sides separately. At least one must produce a native clearance violation citing the exact new UUID; unrelated baseline violations, mere shorts and execution errors do not pass. Original project stays untouched. If neither passes, inspect both native DRC JSONs and the actual configured clearance; this is a fixture-specific fault probe, not a rule editor. Do not fabricate these seeded boards.

Preferred future native block placement: create an ordinary hierarchical sheet, then insert the Design Block inside it with Place as sheet off and Place as group on. The root sheet stays ungrouped; the group/library association stays within the child. Verify F8 with symbol grouping and Apply Design Block Layout in this arrangement during production qualification; not yet tested. See the fork result record.

## 13. Capture permanent fixtures and finish the spike

All primary direct/native workflow and fault experiments passed on KiCad 10.0.9. See [candidate review](results/2026-12-12-candidate-review.md) and [ADR](../../docs/adr/0001-native-kicad-backends.md). Optional unmeasured candidates are not mandatory dependencies.

From the repository root on the fixture machine, copy only the explicit native files and block assets, not local settings, caches, or backups:

~~~sh
f=benchmarks/kicad_roundtrip/fixtures
mkdir -p "$f/original" "$f/design-blocks/SeriesPair.kicad_block" "$f/blocktest"
cp /tmp/cc-run-ksa/baseline/project/{fixture.kicad_pro,fixture.kicad_sch,fixture.kicad_pcb,channel.kicad_sch} "$f/original/"
cp /tmp/cc-block-library.kicad_blocks/SeriesPair.kicad_block/SeriesPair.{json,kicad_sch,kicad_pcb} "$f/design-blocks/SeriesPair.kicad_block/"
cp /tmp/cc-block-report/target/project/{blocktest.kicad_pro,blocktest.kicad_sch,blocktest.kicad_pcb,SeriesPair.kicad_sch} "$f/blocktest/"
git status --short "$f"
~~~

Inspect project config, sheet references, native block metadata for private data/absolute paths. Do not commit global library tables or machine-specific local files. The blocktest fixture is the successful linked insertion before value edits. If a project depends on custom assets, include the necessary portable assets explicitly. Stage only reviewed fixtures and commit/push to the spike branch. Then rerun the initial note benchmark from the committed original fixture to a fresh output directory. No need to repeat the GUI experiments. Remaining kicad-tools read probes and Gordian/IPC experiments can be separately scoped; record unmeasured as such. Do not claim tests passed merely because source docs describe an API.

### Committed fixture status

The 11 native/metadata fixture files are now checked in at fixtures/. Seven previously reported hashes match; the remaining four blocktest files have newly recorded baseline hashes. Verify from fixtures/ with `sha256sum -c SHA256SUMS`. The historical capture steps above are retained for provenance only. See fixtures/README.md for replay notes. No fresh checkout replay is claimed. Production use of unmeasured alternatives requires targeted qualification in #13, #16, #25–#27 as applicable; see ADR handoff.
