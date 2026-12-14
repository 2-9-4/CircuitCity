from decimal import Decimal

import pytest

from benchmarks import api_cost as c


def test_luna_historical_estimate():
    rates=c.rate_card("codex","gpt-6-luna")
    rows=[{"pi_metering":{"input_tokens":19828,"cached_input_tokens":10496,
                          "output_tokens":244,"complete":True}},
          {"pi_metering":{"input_tokens":132816,"cached_input_tokens":92928,
                          "output_tokens":940,"complete":True}}]
    result=c.summarize(rows,rates)
    assert Decimal(result["estimated_usd"])==Decimal("0.00654824")
    assert not result["complete"]
    assert "cache_writes_unreported_assumed_zero" in result["notes"]


def test_cache_writes_and_failed_requests():
    rates=c.rate_card("codex","gpt-6-luna")
    row={"pi_metering":{"input_tokens":1000,"cached_input_tokens":300,
                         "cache_write_input_tokens":100,"output_tokens":100,
                         "complete":True}}
    est=c.estimate(row,rates)
    assert Decimal(est["estimated_usd"])==Decimal("0.0001255")
    assert est["status"]=="estimated"
    direct={"total_reported_usage":{},"navigation":[
        {"usage":{"input_tokens":1000,"cached_input_tokens":300,
                  "cache_creation_input_tokens":100,"output_tokens":100}},
        {"error":"TIMEOUT"}]}
    est=c.estimate(direct,rates)
    assert est["status"]=="partial_estimate"
    assert Decimal(est["estimated_usd"])==Decimal("0.0001255")


def test_unknown_and_override():
    assert c.rate_card("openai","unlisted") is None
    assert c.estimate({},None)["estimated_usd"] is None
    assert c.rate_card("ollama","anything") is None
    with pytest.raises(ValueError):
        c.rate_card("openai","unlisted",'{"input":-1,"cached_input":0,"output":1,"cache_write":1}')
    rates=c.rate_card("anthropic","custom",'{"input":2,"cached_input":0.2,"output":10,"cache_write":2.5}')
    assert rates["source"]=="operator_override"
    assert c.estimate({"usage":{"input_tokens":5,"cached_input_tokens":6,"output_tokens":2}},rates)["estimated_usd"] is None


def test_long_context_is_flagged():
    rates=c.rate_card("codex","gpt-6-luna")
    est=c.estimate({"pi_metering":{"input_tokens":300000,"cached_input_tokens":0,
        "cache_write_input_tokens":0,"output_tokens":1,"max_request_input_tokens":280000}},rates)
    assert "long_context_possible_standard_short_context_rates_only" in est["notes"]
