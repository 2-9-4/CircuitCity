#!/usr/bin/env python3
"""Measure an existing local catalog or explicitly import a local source once.

No download, no implicit refresh, no supplier requests.
"""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
from statistics import median
from time import perf_counter

from circuitcity.parts.catalog import Catalog, NumericFilter
from decimal import Decimal


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--knowledge-root", type=Path, help="Persistent shared knowledge directory")
    parser.add_argument("--import-source", type=Path,
                        help="Explicitly import an already acquired jlcparts source-db-v2 SQLite file")
    parser.add_argument("--source-url", help="Original source provenance (not fetched)")
    parser.add_argument("--snapshot", help="Benchmark a previously imported snapshot")
    args = parser.parse_args()
    if args.import_source is not None and (not args.source_url or args.snapshot):
        parser.error("--import-source requires --source-url and cannot be combined with --snapshot")
    cat = Catalog(args.knowledge_root)
    import_seconds = None
    import_events = []
    if args.import_source is not None:
        start = perf_counter()
        def progress(phase, rows):
            elapsed = perf_counter() - start
            import_events.append({"phase": phase, "rows": rows, "elapsed_seconds": elapsed})
            print(f"{phase}: {rows:,} rows ({elapsed:.1f}s)", file=sys.stderr, flush=True)
        version = cat.refresh(args.import_source, source_url=args.source_url, progress=progress)
        import_seconds = perf_counter() - start
    else:
        version = args.snapshot or cat.current()
    # _open validates snapshot identity and opens read-only.
    with closing(cat._open(version)) as db:
        metadata = dict(db.execute("SELECT key,value FROM meta"))
        counts = dict(db.execute("SELECT present,count(*) FROM parts GROUP BY present"))
        repeated_starts = dict(db.execute("""SELECT channel,count(*) FROM (
            SELECT channel,lcsc,qty_from FROM prices GROUP BY channel,lcsc,qty_from
            HAVING count(*) > 1) GROUP BY channel"""))
        categories = list(db.execute("SELECT category,count(*) AS n FROM parts WHERE present=1 "
                                     "GROUP BY category ORDER BY n DESC LIMIT 5"))
        attrs = list(db.execute("SELECT source,name,unit,value FROM attrs WHERE unit IS NOT NULL "
                                "ORDER BY source,name,unit,sort_key LIMIT 5"))
    query_specs = [("unfiltered", {})]
    query_specs.extend((f"category:{row[0]}", {"category": row[0]}) for row in categories)
    query_specs.extend((f"numeric:{row[0]}:{row[1]}:{row[3]} {row[2]}",
                        {"numeric": (NumericFilter(row[1], row[2], Decimal(row[3]),
                                                   Decimal(row[3]), source=row[0]),)})
                       for row in attrs)
    query_specs.extend([
        ("resistors:4.7kΩ", {"category": "Resistors", "numeric": (
            NumericFilter("Resistance", "ohm", Decimal("4700"), Decimal("4700")),)}),
        ("capacitors:100nF", {"category": "Capacitors", "numeric": (
            NumericFilter("Capacitance", "F", Decimal("1e-7"), Decimal("1e-7")),)}),
    ])
    measurements = []
    for label, kwargs in query_specs:
        durations = []
        matches = 0
        for _ in range(3):
            start = perf_counter()
            result = cat.search(snapshot=version, limit=100, **kwargs)
            durations.append(1000 * (perf_counter() - start))
            matches = len(result.candidates)
        measurements.append({"query": label, "returned": matches,
                             "median_ms": median(durations), "max_ms": max(durations)})
    directory = cat.snapshots / version
    report = {"snapshot": version, "source_sha256": metadata["source_sha256"],
              "part_count": int(metadata["part_count"]), "present": counts.get(1, 0),
              "absent": counts.get(0, 0), "import_seconds": import_seconds,
              "source_bytes": (directory / "source.sqlite3").stat().st_size,
              "index_bytes": (directory / "index.sqlite3").stat().st_size,
              "repeated_price_start_groups": repeated_starts,
              "import_events": import_events,
              "queries": measurements, "network_requests": 0}
    with sqlite3.connect(cat.root / "audit.sqlite3") as audit:
        report["audited_queries"] = audit.execute(
            "SELECT count(*) FROM queries WHERE snapshot=?", (version,)).fetchone()[0]
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
