# Personal inventory and sourcing (#11, initial implementation)

Inventory imports UTF-8 CSV with exact header:
```csv
manufacturer,mpn,lot,location,quantity,observed_at
Example,R47,REEL-A,Drawer 4,500,2026-12-12T00:00:00Z
```

Exact identity, lot uniqueness and timezone-aware stock observations are
required. Import validates the entire file first and atomically publishes a
hash-addressed snapshot in local SQLite, retaining old raw CSVs. Export
produces normalized CSV. No external service or inventory mutations by agents.

Allocation is deterministic per explicit inventory snapshot and evaluation
time: fresh owned lots are consumed only in the in-memory plan, never counted
twice within a batch, no suffix/manufacturer substitution. Default minimum
chip passive size 0402 imperial, configurable. Caller supplies an explicit
reviewed imperial code (ambiguous metric strings must not be guessed).
Default freshness limits 30 days inventory, 7 days supplier, configurable.
Self-assembly may prioritize inventory; JLC and other outsourced assembly
disable owned inventory regardless of preference toggle. Catalog offers use
exact manufacturer+MPN and separate assembly vs retail stock, timestamps and
price breaks; missing/stale stock, insufficient quantity, unknown price,
absent assembly listing and unsupported assembler block. USD uses Decimal.
Explicit flat assembly setup fee is an estimate, not a JLC quotation.

BOM-level plan_sourcing aggregates supplier units after owned-stock allocation,
charges a configured setup fee once per SKU, blocks ambiguous price breaks,
and reports unresolved references or missing offers. Complete means quantity/
sourcing complete, not electrically approved. It retains both snapshot IDs,
policy and evaluation time; no model or network.

Plans are not persistent reservations, and multiple separate
plans can allocate the same stock. No automatic purchase, restocking, live
supplier calls, part substitutions, global SKU optimization or assembly
fee schedule. Supplier availability does not imply electrical eligibility;
#10 and #20 must enforce that separately. Passive classification must be
provided by the caller. Other assembly providers are explicitly unsupported.
