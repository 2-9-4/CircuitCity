# User-reported topology and human resumption — KiCad 10.0.9

Topology: stock F8 adds R5–R8, all eight footprint paths/values/UUID uniqueness checks pass. Original board objects retained exactly at token level, original footprint identity preserved, schematic netlist unchanged, parity 0. Only fixture.kicad_pcb changed. Source unchanged.

Resume: user saved changes to cc_generated_channel.kicad_sch, fixture.kicad_pcb, fixture.kicad_pro, fixture.kicad_sch. Harness required actual schematic and board object changes (not formatting alone), rechecked saved baseline and added one note. All prior root objects preserved, only root changed relative to human baseline, remaining native files byte-identical, netlist unchanged, parity 0, source unchanged. resume_pass true. This verifies graphical edit/save/resume, not concurrent changes, electrical conflict handling, automated topology update, or DRC-clean fabrication.

Next: native Design Block schematic and routed-layout reuse across projects. Remaining candidate probes and final ADR still open.
