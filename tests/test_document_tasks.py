import pytest

from benchmarks import document_tasks as t


CONTRACT={"fields":{"x":{"members":{"width":"number","count":"int"}},"y":{"members":{"mode":"text"}}}}
BATCHES=[("g-1",[{"field_id":"x","question":"Width and count"},{"field_id":"y","question":"Mode"}])]


def test_partition_without_dropping_members():
    for level,n in (("batch",1),("field",2),("member",3)):
        jobs=t.plan(BATCHES,CONTRACT,level)
        assert len(jobs)==n
        all_members=[m for job in jobs for m in job.members]
        assert sorted(all_members)==[("x","count"),("x","width"),("y","mode")]
        assert all(job.parent=="g-1" for job in jobs)
    job=t.plan(BATCHES,CONTRACT,"member")[0]
    assert set(job.contract["fields"])=={"x"}
    assert job.contract["fields"]["x"]["members"]=={"width":"number"}
    assert "width" in job.questions[0]["question"]
    assert CONTRACT["fields"]["x"]["members"]=={"width":"number","count":"int"}


def test_aggregate_and_repair():
    rows=[{"answers":[{"field_id":"x","members":{"width":{"status":"proposed","value":7}}}]},
          {"answers":[{"field_id":"x","members":{"count":{"status":"rejected","value":None}}}]}]
    agg=t.aggregate(rows)
    assert len(agg)==1 and agg[0]["status"]=="partial"
    assert t.repair_targets({"benchmark":"docling_unified","batches":rows},
                            {("x","width"),("x","count")})=={("x","count")}
    with pytest.raises(ValueError,match="Overlapping"):
        t.aggregate(rows+rows)


def test_aggregate_restores_supply_domain_coverage():
    rows=[{"answers":[{"field_id":"supply_domains","members":{"domains":{"status":"proposed","value":[{"domain":"DVDD"},{"domain":"IOVDD"}]}}}]},
          {"answers":[{"field_id":"operating_supply","members":{"ranges":{"status":"proposed","value":[{"domain":"DVDD","minimum_v":1,"maximum_v":1.2}]}}}]}]
    result=t.aggregate(rows)
    member=result[1]["members"]["ranges"]
    assert member["status"]=="partial"
    assert member["missing_discovered_domains"]==["iovdd"]
    assert rows[1]["answers"][0]["members"]["ranges"]["status"]=="proposed"


def test_partial_selection_does_not_mark_field_found():
    rows=[{"answers":[{"field_id":"x","members":{"width":{"status":"proposed","value":7}}}]}]
    a=t.aggregate(rows,CONTRACT)[0]
    assert a["status"]=="partial"
    assert a["unattempted_members"]==["count"]
    assert set(a["members"])=={"width"}
