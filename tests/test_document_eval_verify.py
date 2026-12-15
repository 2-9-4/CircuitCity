import asyncio
import json
from types import SimpleNamespace

from benchmarks import run_document_eval_verify as v


def test_fixture_balanced_and_prompt_excludes_label():
    fixture=json.loads(v.FIXTURE.read_text())
    cases=fixture["cases"]
    assert len(cases)==40
    assert len({c["id"] for c in cases})==len(cases)
    assert sum(c["expected"]=="supported" for c in cases)==20
    for c in cases:
        assert set(v.payload(c))=={"part","question","claim","evidence"}
    assert {c["suite"] for c in cases}=={"observed","synthetic"}


def test_metrics_separate_false_accept_and_abstention():
    rows=[{"expected":"unsupported","verdict":"supported"},
          {"expected":"unsupported","verdict":"uncertain"},
          {"expected":"supported","verdict":"supported"},
          {"expected":"supported","verdict":"unsupported"},
          {"expected":"supported","status":"failed"}]
    m=v.metrics(rows)
    assert m["false_accept_rate"]==0.5
    assert m["false_reject_rate"]==1/3
    assert m["accuracy"]==0.2
    assert m["uncertain"]==m["failed"]==1


def test_independent_request_and_strict_verdict():
    from circuitcity.contracts.tasks import Usage
    case=json.loads(v.FIXTURE.read_text())["cases"][0]
    class Fake:
        async def chat(self, request):
            assert json.loads(request.user)==v.payload(case)
            assert "expected" not in json.loads(request.user)
            return SimpleNamespace(content='{"verdict":"supported","reason":"explicit bound"}',
                                   usage=Usage(input_tokens=100,output_tokens=20))
    row=asyncio.run(v.verify(Fake(),case,context=8192,output=1024,seconds=10))
    assert row["status"]=="completed"
    assert row["verdict"]=="supported"
    class Bad(Fake):
        async def chat(self,request):
            r=await super().chat(request)
            r.content='{"verdict":"supported","verdict":"unsupported","reason":"x"}'
            return r
    row=asyncio.run(v.verify(Bad(),case,context=8192,output=1024,seconds=10))
    assert row["status"]=="failed"
    assert "verdict" not in row
