from datetime import datetime, timezone
from decimal import Decimal
import sqlite3

import pytest

from circuitcity.parts.catalog import Catalog, RetailOffer
from circuitcity.parts.evidence import PartIdentity
from circuitcity.parts.inventory import Demand, Inventory, Policy, allocate, plan_sourcing, supplier_offer
from test_parts_catalog import make_source

NOW = datetime(2026, 12, 13, tzinfo=timezone.utc)
PART = PartIdentity("Example", "R47")
HEADER = b"manufacturer,mpn,lot,location,quantity,observed_at\n"
RAW = HEADER + b"Example,R47,A,drawer,5,2026-12-12T00:00:00Z\nExample,R47,B,reel,3,2026-12-12T00:00:00Z\nExample,R47,C,old,100,2025-12-12T00:00:00Z\nExample,R47X,D,reel,100,2026-12-12T00:00:00Z\n"


def test_inventory_atomic_exact_snapshot_and_quantity(tmp_path):
    inventory = Inventory(tmp_path)
    snap = inventory.import_csv(RAW)
    assert inventory.current() == snap
    assert len(inventory.lots(snap)) == 4
    exported = inventory.export_csv(snap)
    assert Inventory(tmp_path).import_csv(exported) == inventory.current()
    newer = inventory.current()
    with pytest.raises(ValueError):
        inventory.import_csv(RAW + RAW.splitlines(keepends=True)[1])
    assert inventory.current() == newer
    demands = (Demand("R1", PART, 6, "0402"), Demand("R2", PART, 4, "0402"))
    a, b = allocate(inventory, snap, demands, Policy(), now=NOW)
    assert a.owned == (("A", 5), ("B", 1))
    assert a.remaining == 0 and b.remaining == 2 and b.owned == (("B", 2),)
    assert allocate(inventory, snap, demands, Policy(prefer_inventory=False), now=NOW)[0].remaining == 6
    assert allocate(inventory, snap, demands, Policy(assembly="jlc"), now=NOW)[0].remaining == 6
    assert allocate(inventory, snap, (Demand("R3", PART, 1, "0201"),), Policy(), now=NOW)[0].status == "BLOCKED_PACKAGE"
    assert allocate(inventory, snap, (Demand("R3", PART, 1, "0201"),),
                    Policy(min_passive_imperial="0201"), now=NOW)[0].status == "OWNED"
    assert len(inventory.lots(snap)) == 4  # Read-only plan, never consumes stock.


def test_supplier_channels_exact_identity_and_freshness(tmp_path):
    source = tmp_path / "source.db"
    make_source(source)
    with sqlite3.connect(source) as db:
        db.execute("UPDATE jlc_components SET fetched_at=?", (int(NOW.timestamp()),))
    cat = Catalog(tmp_path)
    snap = cat.refresh(source, source_url="fixture", retail=(
        RetailOffer("C1", 12, NOW.isoformat(), "fixture", ((1, None, "0.03"),)),))
    assembly = supplier_offer(cat, snap, "C1", PART, 20,
        Policy(assembly="jlc", setup_fee_usd=Decimal("3")), now=NOW)
    assert assembly.channel == "assembly" and assembly.status == "AVAILABLE"
    assert assembly.total_usd == Decimal("3.040")
    retail = supplier_offer(cat, snap, "C1", PART, 20, Policy(), now=NOW)
    assert retail.channel == "retail" and retail.status == "BLOCKED_INSUFFICIENT_STOCK"
    assert supplier_offer(cat, snap, "C1", PART, 10, Policy(), now=NOW).total_usd == Decimal("0.30")
    assert supplier_offer(cat, snap, "C2", PART, 10, Policy(), now=NOW).status == "BLOCKED_STALE_OR_UNKNOWN_STOCK"
    assert supplier_offer(cat, snap, "C1", PartIdentity("Example", "R47X"), 1, Policy(), now=NOW).status == "BLOCKED_IDENTITY"
    later = datetime(2027, 1, 1, tzinfo=timezone.utc)
    assert supplier_offer(cat, snap, "C1", PART, 1, Policy(assembly="jlc"), now=later).status == "BLOCKED_STALE_OR_UNKNOWN_STOCK"


def test_bom_aggregate_quantities_and_one_fee(tmp_path):
    src = tmp_path / "source.db"
    make_source(src)
    with sqlite3.connect(src) as db:
        db.execute("UPDATE jlc_components SET fetched_at=?, stock=12", (int(NOW.timestamp()),))
    catalog = Catalog(tmp_path)
    snapshot = catalog.refresh(src, source_url="fixture")
    inv = Inventory(tmp_path)
    inventory_snapshot = inv.import_csv(RAW)
    policy = Policy(assembly="jlc", setup_fee_usd=Decimal("3"))
    demands = (Demand("R1", PART, 6, "0402"), Demand("R2", PART, 6, "0402"))
    ids = {"R1": "C1", "R2": "C1"}
    plan = plan_sourcing(inv, inventory_snapshot, catalog, snapshot, demands, ids, policy, now=NOW)
    assert plan.complete and plan.estimated_usd == Decimal("3.024")
    assert len(plan.offers) == 1 and plan.offers[0].quantity == 12
    excess = plan_sourcing(inv, inventory_snapshot, catalog, snapshot,
        demands + (Demand("R3", PART, 1, "0402"),), {**ids, "R3": "C1"}, policy, now=NOW)
    assert not excess.complete and excess.estimated_usd is None
    assert excess.offers[0].status == "BLOCKED_INSUFFICIENT_STOCK"
    missing = plan_sourcing(inv, inventory_snapshot, catalog, snapshot, demands, {}, policy, now=NOW)
    assert not missing.complete and len(missing.unresolved) == 2
    with pytest.raises(ValueError, match="different exact MPNs"):
        plan_sourcing(inv, inventory_snapshot, catalog, snapshot,
                      (demands[0], Demand("R2", PartIdentity("Example", "R47X"), 1)),
                      ids, policy, now=NOW)
    with sqlite3.connect(src) as db:
        db.execute("UPDATE jlc_components SET price='1-:0.01,1-:0.02' WHERE lcsc=1")
    changed = catalog.refresh(src, source_url="fixture")
    assert supplier_offer(catalog, changed, "C1", PART, 1, policy, now=NOW).status == "BLOCKED_AMBIGUOUS_PRICE"
