"""Offline standard-rate API-equivalent estimates, never actual billing.

Rates are USD per million tokens. Unknown models require an explicit rate
card; no fuzzy model matching, live price lookup, or paid fallback.
"""
from __future__ import annotations

import argparse
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path

KEYS=("input","cached_input","output","cache_write")
SOURCE="https://developers.openai.com/api/docs/pricing"
# Verified 2026-12-13, standard short-context text token rates.
CARDS={
    "gpt-6-luna":("0.10","0.01","0.50","0.125"),
    "gpt-6.1-terra":("1.00","0.05","5.00","1.25"),
    "gpt-6.2-sol":("2.00","0.10","10.00","2.50"),
    "gpt-6.3-astra":("8.00","0.40","40.00","10.00"),
}


def rate_card(provider,model,override=None):
    if provider in ("ollama","vllm"):
        if override is not None:
            raise ValueError("Local models do not have API-equivalent rates")
        return None
    if override is not None:
        data=json.loads(override)
        if not isinstance(data,dict) or set(data)!=set(KEYS):
            raise ValueError("Rates must specify input, cached_input, output, cache_write")
        source="operator_override"
    elif provider in ("codex","openai") and model in CARDS:
        data=dict(zip(KEYS,CARDS[model],strict=True))
        source=SOURCE
    else:
        return None
    try:
        values={k:Decimal(str(data[k])) for k in KEYS}
        if any(not n.is_finite() or n<0 for n in values.values()):
            raise ValueError("Rates must be finite and nonnegative")
    except InvalidOperation:
        raise ValueError("Invalid rate") from None
    return {"provider":provider,"model":model,"currency":"USD",
            "unit":"per_million_tokens","source":source,
            "verified_on":"2026-12-13" if source==SOURCE else None,
            "tier":"standard_short_context","rates":{k:str(n) for k,n in values.items()}}


def count(x):
    return x if type(x) is int and x>=0 else None


def usage_records(row):
    if "pi_metering" in row:
        return [row["pi_metering"] or {}]
    if "navigation" in row and "total_reported_usage" in row:
        # Unified direct transports record usage on each generation, including
        # incomplete generations. Missing usage is not a zero-token request.
        return [e.get("usage") or {} for e in row["navigation"]] or [{}]
    return [row.get("usage") or {}]


def estimate(row,card):
    if card is None:
        return {"status":"RATE_UNAVAILABLE","estimated_usd":None}
    total=Decimal(0)
    tokens=dict.fromkeys(KEYS,0)
    notes=set()
    known=0
    rates={k:Decimal(v) for k,v in card["rates"].items()}
    for u in usage_records(row):
        i,o=count(u.get("input_tokens")),count(u.get("output_tokens"))
        if i is None or o is None:
            notes.add("missing_token_usage")
            continue
        c=count(u.get("cached_input_tokens"))
        w=count(u.get("cache_creation_input_tokens"))
        if w is None:
            w=count(u.get("cache_write_input_tokens"))
        if c is None:
            notes.add("cache_reads_unreported_assumed_zero")
            c=0
        if w is None:
            notes.add("cache_writes_unreported_assumed_zero")
            w=0
        if c+w>i:
            notes.add("inconsistent_cache_counts")
            continue
        values={"input":i-c-w,"cached_input":c,"output":o,"cache_write":w}
        for k,n in values.items():
            tokens[k]+=n
        known+=1
        total+=sum(Decimal(n)*rates[k] for k,n in values.items())/Decimal(1_000_000)
        if u.get("complete") is False:
            notes.add("incomplete_provider_metering")
        if card["source"]==SOURCE:
            largest=count(u.get("max_request_input_tokens"))
            if largest is None:
                largest=i # conservative for aggregate historical reports
            if largest>272000:
                notes.add("long_context_possible_standard_short_context_rates_only")
    if not known:
        notes.add("missing_token_usage")
    return {"status":"estimated" if known and not notes else ("partial_estimate" if known else "USAGE_UNAVAILABLE"),
            "estimated_usd":str(total) if known else None,"tokens":tokens,
            "notes":sorted(notes),"basis":"API-equivalent, not actual billed cost"}


def summarize(rows,card):
    estimates=[estimate(row,card) for row in rows]
    known=[Decimal(x["estimated_usd"]) for x in estimates if x["estimated_usd"] is not None]
    return {"estimated_usd":str(sum(known)) if known else None,
            "batches_with_estimate":len(known),"batches":len(rows),
            "complete":bool(rows) and all(x["status"]=="estimated" for x in estimates),
            "scope":"latest reported attempt per batch; excludes superseded/interrupted attempts",
            "notes":sorted({n for x in estimates for n in x.get("notes",[])}),
            "rate_card":card}


def display(cost):
    val=cost.get("estimated_usd")
    if val is None:
        return "API-equivalent cost: unavailable (missing rates or usage)"
    suffix=" (partial/assumptions; see report)" if (
        cost.get("status")=="partial_estimate" or cost.get("complete") is False) else ""
    return f"API-equivalent cost: ${Decimal(val):.6f}"+suffix


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("report",type=Path)
    p.add_argument("--api-rates",help="JSON object with four USD-per-million-token rates")
    a=p.parse_args()
    obj=json.loads(a.report.read_text())
    card=rate_card(obj["provider"],obj["model"],a.api_rates)
    if obj["provider"] in ("ollama","vllm"):
        print("Local model: no API cost estimate.")
        return 0
    if a.api_rates is None and "api_rate_card" in obj:
        card=obj["api_rate_card"]
    for row in obj["batches"]:
        print(row["batch_id"]+": "+display(estimate(row,card)))
    print("Total: "+display(summarize(obj["batches"],card)))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
