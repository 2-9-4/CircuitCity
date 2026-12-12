# User-reported native Design Block reuse — KiCad 10.0.9

SeriesPair native asset contains JSON metadata, schematic and PCB fragments. Two stock GUI insertions passed. Both have independent hierarchical instance paths, independent MID nets, all four footprint identities correct, zero parity. Source and library unchanged. Exact translated geometry match: 2.95 mm footprint-center spacing, identical orientation, F.Cu, two straight 0.2 mm segments per channel. Values 22k and 10k preserved. Source origin (97.705,76.225), inserted origins (1.705,0.975) and (8.115,0.975) mm.

Both inserted blocks retain symbol UUIDs 8dc279de-dc4f-4caf-98d5-8de38026a7a2 and bb359295-d36d-4ce7-b46a-835822fb82d2; instance sheet UUIDs differ. This does not establish whether physical files are shared. The next block_edit experiment resolves actual root sheet file paths, predicts definition edit scope, verifies a native value edit and synchronizes only affected board footprints. No library writes, rotation/mirror/complex geometry or automatic insertion demonstrated.

Provisional decision: use native Design Blocks for schematic and layout storage, keep CircuitCity-specific electrical metadata separate. Preserve distinction between reusable asset, physical definition and instance identity. Explicit copy-on-write/fork for per-instance modifications to shared definitions belongs in the production adapter.
