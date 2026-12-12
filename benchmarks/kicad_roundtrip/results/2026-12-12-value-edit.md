# User-reported follow-up — KiCad 10.0.9

Direct shared-definition value edit passed. Symbol 8dc279de-dc4f-4caf-98d5-8de38026a7a2 changed 10k to 22k in channel.kicad_sch only. R1 and R3 became 22k; R2/R4 stayed 10k. All instance paths, symbol IDs, net names and pin memberships unchanged; source unchanged. Netlist exported successfully. ERC 6, DRC 6, unconnected 0, schematic parity 2 (previously 0; PCB not yet updated). Exact violation sets not supplied.

Note object diff: direct adds only the intended text UUID. kicad-sch-api 0.5.6 normalizes numeric zero in a rectangle, text and two sheets, and removes explicit show_name no and do_not_autoplace no fields on two properties in each sheet. No anonymous object changes or UUID replacements. Explicit native fields are discarded even though connectivity is preserved. Their absence may have equivalent default behavior; no visible corruption proven. Reject unrestricted serialization of existing files for now, retain candidate for proposals/new fragments.

Next: value-only PCB synchronization via direct structural patch, optional pcbnew, and GUI F8 comparator. Check exact expected footprint UUID/path matches, unchanged routing/pads/zones, native parity zero, and ordinary rule entries where report schema permits. This does not qualify arbitrary topology synchronization or Design Block reuse.
