# User-reported hierarchy generation — KiCad 10.0.9

All supplied compact report flags true: old connectivity preserved, new connectivity correct, new identity correct, root objects preserved, seeded disconnect detected, source unchanged, generation_pass. Only cc_generated_channel.kicad_sch and fixture.kicad_sch changed. User visually inspected the generated schematic and reported it generally looks good. This qualifies the fixture-specific generation experiment, not arbitrary circuit arrangement or native Design Block reuse.

## Layout feedback to carry into #13 / production schematic arrangement

- Center sheet name and sheet filename on the sheet rectangle horizontally, rather than on its left corner.
- Orient each net label based on its attached wire and surrounding geometry. Prefer extending away from the wire, avoiding a wire through the text; evaluate per label, not a global flip.
- Shrink sheet rectangles to the smallest appropriate size, constrained by port positions, label extents, minimum margins and readability.
- Implement as deterministic layout rules with graphical fixtures and collision checks; keep these separate from semantic connectivity.
- The validated generator is deliberately unchanged in this commit; visual refinement is deferred as requested.

Next: stock GUI F8 topology update on an isolated copy; verify existing board objects plus new footprint identities and zero parity; then human edits in both editors and surgical resumption. New footprints need not be routed for the topology experiment, so DRC may report additional unconnected items.
