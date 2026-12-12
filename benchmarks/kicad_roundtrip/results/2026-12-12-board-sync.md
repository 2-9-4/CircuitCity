# User-reported PCB value synchronization — KiCad 10.0.9

Three supplied reports: direct-only, direct + pcbnew, direct + stock GUI F8. All direct repeats passed, as did pcbnew and GUI. pcbnew build 10.0.9-10.0.9~ubuntu24.04.1; worker 0.199 s including startup.

All three matched exact expected object tokens, no changed UUID/anonymous objects, only fixture.kicad_pcb changed, same schematic netlist, source unchanged. Direct byte-exact; pcbnew/GUI not byte-exact (top-level ordering or whitespace not compared by object oracle). Baseline parity 2, final 0; ERC 6, DRC 6, unconnected 0, same recognized ordinary rule entries true. R1 footprint 83589e0b-d2bc-464c-a33d-8054a92df07c, R3 6473e475-eea1-4032-a2ef-ef85631b9715; both matched their distinct full schematic paths. Stock GUI F8 equivalence is verified for value-only update, not topology or arbitrary manual edits. No IPC or Design Block qualification yet.

Provisional preference: native direct schematic edits, direct or pcbnew for board value operations; use pcbnew for further geometric experiments. Next: generate a new sheet definition and repeated sheet instances, with independent netlist and fault checks. No backend qualification beyond measured operations.
