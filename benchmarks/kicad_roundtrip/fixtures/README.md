# Native KiCad 10.0.9 regression fixtures

Captured by the user from successful local benchmark runs. Original four files and three Design Block assets match the SHA-256 values in earlier reports; the four blocktest file hashes establish the first committed baseline for those files. Git blobs were relocated unchanged from the accidentally nested directory. No obvious absolute machine paths found in a text scan. SHA256SUMS covers the 11 native/metadata files, not this README.

- original/: stock KiCad four-resistor fixture, two instances of channel.kicad_sch.
- design-blocks/: native SeriesPair asset (22k/10k, schematic plus routed layout).
- blocktest/: stock KiCad linked insertion of SeriesPair twice, before shared value editing/forking.

From this directory, run `sha256sum -c SHA256SUMS`. From the parent directory, run `python3 -m unittest -v` and `python3 spike.py fixtures/original /tmp/cc-committed-spike --version 10.0.9`. For block verification, use an independently copied original with the value and board sync scripts applied, or the user's already measured /tmp/cc-block-source. The committed original is 10k/10k, not the 22k/10k layout source. Do not run mutating commands on the fixture paths. Global design block library registration is not included; copy the asset into a disposable .kicad_blocks directory if using the GUI.

No fresh native execution against this checkout has been performed by the assistant; previous local test reports remain the evidence. See ../results and the ADR for measured scope and unmeasured operations.
