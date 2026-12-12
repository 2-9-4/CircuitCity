# Native schematic adapter (#13)

The ADR selects span-preserving direct edits and independent KiCad 10.0.9 CLI checks. Native files remain authoritative. The adapter is offline and does not require an LLM or a third-party serializer.

## API and safety

- `circuitcity.cad.sexpr`: a balanced parser with character spans; never reserialize existing objects. `schematic.objects` indexes direct UUID-bearing objects within one physical sheet definition. A definition's identity is file + UUID; shared symbol UUIDs are not unique across files or repeated instances.
- `Patch` is a frozen, versioned discriminated record (deserialize with `load_record`). Operations are insert, replace, delete, set_field, move and set_reference. Existing-object operations carry a structural digest precondition via `target_for`. All edits affect the definition, hence every linked instance; a reference remap instead selects a full native UUID instance path and project. Replacement must preserve the top-level UUID. Insert/replace accept a single validated native object fragment of the declared kind: symbol (with pins/instances), sheet (with pins and instance pages), wire, junction, no-connect, labels, note, bus/bus entry. Native validity is independently checked after staging. Existing field values are edited without discarding explicit hide/show flags or formatting.
- `Editor(project_directory, root_relative_filename)` captures a byte snapshot of local native files plus independent ERC and netlist. Use the native directory, not the entire workspace. Close KiCad before operating. On prepare, changed hashes trigger a conservative semantic reconciliation: formatting and standalone graphical objects can be rebased if native netlist also matches; changed electrical structures, unknown objects, hierarchy, libraries or project settings require inspection and recapture. Changed target objects fail their own precondition, even if graphical. No blind replay against changed electrical intent.
- `prepare` creates a temporary copy, applies the patch, re-runs the native oracle, then returns a trusted in-memory Plan with before/after snapshots and reports. It never writes authoritative files. Native XML parsing preserves components including sheet paths and UUIDs, names and pin membership; excludes volatile net codes and export timestamps. ERC violations are distinct from execution failure. Failed or malformed reports block preparation.
- `commit` requires the reviewed Plan and rechecks all native hashes under a nonblocking Linux advisory file lock before atomic replacement. Review any netlist delta and ERC violations explicitly. `rollback` restores exact pre-edit bytes only if all current hashes match the post-edit snapshot. This is not an approval or release gate; #4/#14/#19 must independently enforce their policies and authorization.

```python
from pathlib import Path
from circuitcity.cad.schematic import Patch, SetField, target_for
from circuitcity.cad.transaction import Editor

editor = Editor(Path("native"), "example.kicad_sch")
baseline = editor.capture()
sheet = "example.kicad_sch"
target = target_for(sheet, baseline.snapshot.get(sheet).decode(), symbol_uuid)
patch = Patch(file=sheet, operations=(SetField(target=target, name="Value", value="22k"),))
plan = editor.prepare(baseline, patch)
# Inspect plan.before_check / after_check and exact bytes; trusted human review.
editor.commit(plan, accept_netlist_change=True)
# editor.rollback(plan)  # only while the post-edit hashes still match
```

## Deliberate limitations

Single existing, reachable sheet per transaction; no creation of new sheet files or multi-file atomic journal yet. Native fragments use explicit geometry, cached symbols, UUIDs and references; no automatic library import, pin geometry generation, wire routing, compact sheet placement, annotation allocator or automatic leaf fork. Move edits only the explicit at record, not attached wires or property positions; inspect the resulting native connectivity. Reference remap is explicit, not automatic global annotation (native duplicate/unannotated refs rejected); multi-unit, power-symbol and complex nested hierarchy need additional native qualification. No automatic merge of concurrent electrical edits or inference of semantic safety from ERC alone. Simulation/SPICE text is not qualified. Existing unsupported native objects are preserved, not editable. Hierarchy paths are local, normalized, static; external libraries/path variables and arbitrary layouts are not qualified. Advisory locks are cooperative, not OS-enforced CAS against KiCad; a noncooperating writer racing the final rename cannot be excluded. Close the GUI; do not use on untrusted or concurrently edited trees. Rollback is in-memory, not crash recovery; snapshot through workspace Git for durable history. Native reports and plans should be persisted and hash-bound by the scheduler in a later integration. No agent should receive an authoritative commit tool.

## Tests

`pytest tests/test_native_schematic.py` exercises the committed real two-instance KiCad fixture through byte-preserving edits, target conflict detection, graphical rebase, semantic conflicts, compare-and-swap, rollback, lock handling and XML parsing. Offline tests use an explicitly fake native oracle. The real native test runs automatically if KiCad 10.0.9 is available, otherwise skips; it exports actual netlist/ERC before and after a note and shared-value edit. Re-run locally with the pinned CLI and test a fresh stock-GUI save/reopen before declaring production acceptance. The stock-GUI roundtrip evidence from #1 remains relevant but is not a fresh validation of this implementation.
