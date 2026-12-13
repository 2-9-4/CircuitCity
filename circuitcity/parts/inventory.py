"""Local exact-MPN stock and deterministic sourcing policy (#11).

An allocation is a read-only plan against a pinned inventory snapshot, not a
reservation or purchase. Supplier assembly and retail observations are distinct.
"""
from __future__ import annotations

from collections import defaultdict
from contextlib import closing
import csv
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import io
from pathlib import Path
import sqlite3
from typing import Literal

from circuitcity.parts.catalog import Catalog
from circuitcity.parts.evidence import PartIdentity
from circuitcity.storage.workspace import default_knowledge_root

FIELDS = ("manufacturer", "mpn", "lot", "location", "quantity", "observed_at")
SIZES = ("01005", "0201", "0402", "0603", "0805", "1206", "1210", "1812", "2010", "2512")
MAX_CSV = 16 * 1024 * 1024


def _stamp(value: str) -> datetime:
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError("Stock timestamp requires explicit timezone")
    return stamp.astimezone(timezone.utc)


def _quantity(value: str) -> int:
    if not value.isascii() or not value.isdecimal() or len(value) > 12:
        raise ValueError("Quantity must be a nonnegative integer")
    return int(value)


@dataclass(frozen=True)
class Lot:
    part: PartIdentity
    lot: str
    location: str
    quantity: int
    observed_at: str

    def __post_init__(self) -> None:
        if not self.lot.strip() or not self.location.strip() or type(self.quantity) is not int or self.quantity < 0:
            raise ValueError("Invalid inventory lot")
        _stamp(self.observed_at)


def parse_csv(raw: bytes) -> tuple[Lot, ...]:
    if len(raw) > MAX_CSV:
        raise ValueError("Inventory CSV exceeds limit")
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    if tuple(reader.fieldnames or ()) != FIELDS:
        raise ValueError("Expected exact inventory CSV header: " + ",".join(FIELDS))
    lots: list[Lot] = []
    seen: set[tuple[str, str, str]] = set()
    for row in reader:
        if None in row or any(v is None for v in row.values()):
            raise ValueError("Malformed CSV row")
        lot = Lot(PartIdentity(row["manufacturer"], row["mpn"]), row["lot"], row["location"],
                  _quantity(row["quantity"]), _stamp(row["observed_at"]).isoformat())
        key = (lot.part.manufacturer, lot.part.mpn, lot.lot)
        if key in seen:
            raise ValueError("Duplicate exact-MPN lot")
        seen.add(key)
        lots.append(lot)
    return tuple(sorted(lots, key=lambda x: (x.part.manufacturer, x.part.mpn, x.lot)))


class Inventory:
    def __init__(self, root: Path | None = None) -> None:
        self.root = (root or default_knowledge_root()) / "inventory"
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = self.root / "inventory.sqlite3"
        with closing(sqlite3.connect(self.db)) as db, db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS snapshots(id TEXT PRIMARY KEY, raw BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS lots(snapshot TEXT NOT NULL, manufacturer TEXT NOT NULL,
                mpn TEXT NOT NULL, lot TEXT NOT NULL, location TEXT NOT NULL,
                quantity INTEGER NOT NULL, observed_at TEXT NOT NULL,
                PRIMARY KEY(snapshot,manufacturer,mpn,lot));
            CREATE TABLE IF NOT EXISTS current(singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                snapshot TEXT NOT NULL);
            """)

    def import_csv(self, raw: bytes) -> str:
        lots = parse_csv(raw)  # Validate everything before changing the current pointer.
        snapshot = hashlib.sha256(raw).hexdigest()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT raw FROM snapshots WHERE id=?", (snapshot,)).fetchone()
            if existing is None:
                db.execute("INSERT INTO snapshots VALUES (?,?)", (snapshot, raw))
                db.executemany("INSERT INTO lots VALUES (?,?,?,?,?,?,?)",
                    [(snapshot, x.part.manufacturer, x.part.mpn, x.lot, x.location,
                      x.quantity, x.observed_at) for x in lots])
            elif existing[0] != raw:
                raise ValueError("Inventory snapshot hash collision")
            db.execute("INSERT OR REPLACE INTO current VALUES (1,?)", (snapshot,))
        return snapshot

    def current(self) -> str:
        with closing(sqlite3.connect(self.db)) as db:
            row = db.execute("SELECT snapshot FROM current WHERE singleton=1").fetchone()
            if row is None:
                raise ValueError("No inventory snapshot imported")
            return str(row[0])

    def lots(self, snapshot: str) -> tuple[Lot, ...]:
        with closing(sqlite3.connect(self.db)) as db:
            if db.execute("SELECT 1 FROM snapshots WHERE id=?", (snapshot,)).fetchone() is None:
                raise ValueError("Unknown inventory snapshot")
            return tuple(Lot(PartIdentity(m, p), lot, loc, qty, stamp)
                         for m, p, lot, loc, qty, stamp in db.execute(
                "SELECT manufacturer,mpn,lot,location,quantity,observed_at FROM lots "
                "WHERE snapshot=? ORDER BY manufacturer,mpn,lot", (snapshot,)))

    def export_csv(self, snapshot: str) -> bytes:
        out = io.StringIO(newline="")
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(FIELDS)
        for x in self.lots(snapshot):
            writer.writerow((x.part.manufacturer, x.part.mpn, x.lot, x.location,
                             x.quantity, x.observed_at))
        return out.getvalue().encode()


@dataclass(frozen=True)
class Policy:
    assembly: Literal["self", "jlc", "other"] = "self"
    prefer_inventory: bool = True
    min_passive_imperial: str = "0402"
    inventory_max_age_days: int = 30
    supplier_max_age_days: int = 7
    setup_fee_usd: Decimal = Decimal("0")

    def __post_init__(self) -> None:
        if self.assembly not in ("self", "jlc", "other") or self.min_passive_imperial not in SIZES:
            raise ValueError("Invalid assembly/package policy")
        if (self.inventory_max_age_days < 0 or self.supplier_max_age_days < 0
                or not self.setup_fee_usd.is_finite() or self.setup_fee_usd < 0):
            raise ValueError("Invalid freshness or setup fee")

    @property
    def use_inventory(self) -> bool:
        return self.assembly == "self" and self.prefer_inventory


@dataclass(frozen=True)
class Demand:
    ref: str
    part: PartIdentity
    quantity: int
    # Explicit caller-reviewed imperial package for chip passives. Never infer
    # from an ambiguous supplier string such as 0402 (metric vs imperial).
    passive_imperial: str | None = None

    def __post_init__(self) -> None:
        if not self.ref.strip() or type(self.quantity) is not int or self.quantity <= 0:
            raise ValueError("Positive demand with reference required")
        if self.passive_imperial is not None and self.passive_imperial not in SIZES:
            raise ValueError("Unknown imperial passive size")


@dataclass(frozen=True)
class Allocation:
    ref: str
    part: PartIdentity
    requested: int
    owned: tuple[tuple[str, int], ...]
    remaining: int
    status: str


def _fresh(stamp: datetime, now: datetime, days: int) -> bool:
    return timedelta(0) <= now - stamp <= timedelta(days=days)


def allocate(inventory: Inventory, snapshot: str, demands: tuple[Demand, ...],
             policy: Policy, *, now: datetime) -> tuple[Allocation, ...]:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Timezone-aware evaluation time required")
    if len({d.ref for d in demands}) != len(demands):
        raise ValueError("Duplicate demand reference")
    by_part: dict[PartIdentity, list[Lot]] = defaultdict(list)
    available: dict[tuple[PartIdentity, str], int] = {}
    for lot in inventory.lots(snapshot):
        if policy.use_inventory and _fresh(_stamp(lot.observed_at), now, policy.inventory_max_age_days):
            by_part[lot.part].append(lot)
            available[(lot.part, lot.lot)] = lot.quantity
    result = []
    for d in demands:
        if d.passive_imperial is not None and SIZES.index(d.passive_imperial) < SIZES.index(policy.min_passive_imperial):
            result.append(Allocation(d.ref, d.part, d.quantity, (), d.quantity, "BLOCKED_PACKAGE"))
            continue
        remaining = d.quantity
        owned = []
        # Oldest verified observation first, then lot ID; no double counting
        # between demands in the same plan.
        for lot in sorted(by_part[d.part], key=lambda x: (x.observed_at, x.lot)):
            key = (lot.part, lot.lot)
            count = min(remaining, available[key])
            if count:
                owned.append((lot.lot, count))
                remaining -= count
                available[key] -= count
            if not remaining:
                break
        result.append(Allocation(d.ref, d.part, d.quantity, tuple(owned), remaining,
                                 "OWNED" if not remaining else "NEEDS_SOURCING"))
    return tuple(result)


@dataclass(frozen=True)
class Offer:
    lcsc: str
    channel: Literal["assembly", "retail"]
    quantity: int
    stock: int | None
    observed_at: str | None
    unit_usd: Decimal | None
    total_usd: Decimal | None
    status: str


def supplier_offer(catalog: Catalog, snapshot: str, lcsc: str, part: PartIdentity,
                   quantity: int, policy: Policy, *, now: datetime) -> Offer:
    if type(quantity) is not int or quantity <= 0 or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Positive quantity and timezone-aware evaluation time required")
    row = catalog.details(snapshot, lcsc)
    channel: Literal["assembly", "retail"] = "assembly" if policy.assembly == "jlc" else "retail"
    stock: int | None = None
    observed: str | None = None
    status = "AVAILABLE"
    if (row["manufacturer"], row["mpn"]) != (part.manufacturer, part.mpn):
        status = "BLOCKED_IDENTITY"
    elif policy.assembly == "other":
        status = "BLOCKED_UNSUPPORTED_ASSEMBLER"
    elif channel == "assembly":
        stock = int(row["assembly_stock"])
        observed = datetime.fromtimestamp(row["fetched_at"], timezone.utc).isoformat()
        if not row["present"] or not row["assembly"]:
            status = "BLOCKED_ASSEMBLY"
    elif row["retail"] is not None:
        stock = row["retail"]["stock"]
        observed = row["retail"]["observed_at"]
    if status == "AVAILABLE":
        if observed is None or not _fresh(_stamp(observed), now, policy.supplier_max_age_days):
            status = "BLOCKED_STALE_OR_UNKNOWN_STOCK"
        elif stock is None or stock < quantity:
            status = "BLOCKED_INSUFFICIENT_STOCK"
    prices = [Decimal(p["usd"]) for p in row["prices"] if p["channel"] == channel
              and p["qty_from"] <= quantity and (p["qty_to"] is None or quantity <= p["qty_to"])]
    unit = prices[0] if len(prices) == 1 else None
    if status == "AVAILABLE" and unit is None:
        status = "BLOCKED_AMBIGUOUS_PRICE" if len(prices) > 1 else "BLOCKED_UNKNOWN_PRICE"
    total = (unit * quantity + (policy.setup_fee_usd if channel == "assembly" else Decimal(0))
             if unit is not None and status == "AVAILABLE" else None)
    return Offer(lcsc, channel, quantity, stock, observed, unit, total, status)


@dataclass(frozen=True)
class SourcingPlan:
    inventory_snapshot: str
    catalog_snapshot: str
    evaluated_at: str
    policy: Policy
    allocations: tuple[Allocation, ...]
    offers: tuple[Offer, ...]
    unresolved: tuple[str, ...]

    @property
    def complete(self) -> bool:
        return not self.unresolved and all(o.status == "AVAILABLE" for o in self.offers)

    @property
    def estimated_usd(self) -> Decimal | None:
        if not self.complete:
            return None
        return sum((o.total_usd for o in self.offers if o.total_usd is not None), Decimal(0))


def plan_sourcing(inventory: Inventory, inventory_snapshot: str, catalog: Catalog,
                  catalog_snapshot: str, demands: tuple[Demand, ...],
                  supplier_ids: dict[str, str], policy: Policy, *,
                  now: datetime) -> SourcingPlan:
    """Read-only BOM plan; group remaining units by supplier SKU before quoting.

    Caller provides explicit supplier candidates for exact parts; this is not
    substitution or optimization. No implicit network, reservations or purchases.
    """
    if set(supplier_ids) - {d.ref for d in demands}:
        raise ValueError("Supplier mapping contains unknown demand reference")
    # Even an all-owned plan must bind a real catalog snapshot.
    with closing(catalog._open(catalog_snapshot)) as db:
        if db.execute("SELECT value FROM meta WHERE key='snapshot'").fetchone()[0] != catalog_snapshot:
            raise ValueError("Catalog snapshot mismatch")
    allocations = allocate(inventory, inventory_snapshot, demands, policy, now=now)
    grouped: dict[str, tuple[PartIdentity, int]] = {}
    unresolved: list[str] = []
    for a in allocations:
        if a.status == "BLOCKED_PACKAGE":
            unresolved.append(a.ref + ":BLOCKED_PACKAGE")
            continue
        if not a.remaining:
            continue
        lcsc = supplier_ids.get(a.ref)
        if not lcsc:
            unresolved.append(a.ref + ":MISSING_SUPPLIER")
            continue
        part, count = grouped.get(lcsc, (a.part, 0))
        if part != a.part:
            raise ValueError("One supplier ID cannot identify different exact MPNs")
        grouped[lcsc] = (part, count + a.remaining)
    offers: list[Offer] = []
    for lcsc, (part, count) in sorted(grouped.items()):
        try:
            offers.append(supplier_offer(catalog, catalog_snapshot, lcsc, part, count, policy,
                                         now=now))
        except KeyError:
            unresolved.append(lcsc + ":UNKNOWN_SUPPLIER")
    return SourcingPlan(inventory_snapshot, catalog_snapshot, now.isoformat(), policy,
                        allocations, tuple(offers), tuple(unresolved))
