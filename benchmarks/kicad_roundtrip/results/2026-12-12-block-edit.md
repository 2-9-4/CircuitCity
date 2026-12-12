# User-reported shared Design Block edit — KiCad 10.0.9

Second insertion displayed existing-sheet dialog; user chose to link it. Both root sheet instances point to SeriesPair.kicad_sch. User reports redundant single-sheet wrapper groups are inconvenient. This was a chosen sharing mode, not evidence that independent insertion is unavailable; independent native GUI insertion is not yet measured.

R1 definition 8dc279de-dc4f-4caf-98d5-8de38026a7a2 edited 22k -> 33k. Predicted R1/R3 changed, R2/R4 stayed 10k. Only SeriesPair.kicad_sch changed; netlist exact expected; two stale parity issues. Direct PCB sync changed only board in addition to child, final parity 0, expected netlist matched, source unchanged; block_edit_pass true.

Policy recommendation: independent block copies by default, explicit linked-sheet insertion; preview definition-edit fanout; fork a shared definition for instance-specific changes. Separate sheet linkage (shared file) from native group library association. Avoid redundant single-sheet groups except when needed for native library-linked operations, including Apply Design Block Layout; do not silently remove groups or lose library association. KiCad 10 docs: https://docs.kicad.org/10.0/en/eeschema/eeschema.html and https://docs.kicad.org/10.0/en/pcbnew/pcbnew.html.

Next: fork one linked leaf sheet while retaining hierarchical sheet UUID and symbol UUIDs; keep original board byte-identical at fork stage, then independently change R1 to 47k and update only its footprint. Prune active-project instance records belonging to the other sheet, allocate new child root UUID. This is a narrow proof of concept, not general nested hierarchy or library unlinking support.
