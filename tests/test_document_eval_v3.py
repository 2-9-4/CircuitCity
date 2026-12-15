import json
import sqlite3

import pytest

from benchmarks import document_evidence_v3 as r
from benchmarks import run_document_eval_v2 as v2


def test_counts_and_physical_units():
    assert r.count_supported(2,"Dual ARM Cortex-M0+ @ 133 MHz","core_count")
    assert r.count_supported(56,"QFN-56 package","pin_count")
    assert not r.count_supported(-56,"QFN-56 package","pin_count")
    assert not list(r.quantities("9:8 SPEED: LS=01 FS=10 WC 0x0","mbps"))
    assert 12 in list(r.quantities("Full speed 12 Mb/s","mbps"))
    assert 500 in list(r.quantities("Maximum 500 ksps","ksps"))
    assert 50 in list(r.quantities("0.05 V","mv"))
    assert 7 in list(r.quantities("7×7 mm","mm"))
    assert -40 in list(r.quantities("−40 to 85 °C","c"))
    assert 85 in list(r.quantities("−40 to 85 °C","c"))


def test_table_bounds_and_context():
    pages=[["Absolute maximum ratings",
            "Domain         Min       Max       Unit",
            "IOVDD          -0.5      3.63      V",
            "USB_VDD        3.3                 V",
            "USB_VDD nominal 3.3 V",
            "Recommended operating conditions",
            "Domain         Min       Max       Unit",
            "IOVDD          1.8       3.3       V"]]
    spans=[v2.render_span(1,1,8,pages)]
    src={"document_id":"test","sha256":"a"*64}
    row={"domain":"IOVDD","minimum_v":-0.5,"maximum_v":3.63,"conditions":[],"evidence":["p1l3"]}
    spec={"domain":"text","minimum_v":"number?","maximum_v":"number?"}
    result=r.evidence_cell(row,spec,"absolute_supply","limits",spans,pages,src)
    assert any("Absolute" in x["quote"] for x in result["table_context"])
    with pytest.raises(ValueError):
        r.evidence_cell({**row,"minimum_v":3.63,"maximum_v":-0.5},spec,"absolute_supply","limits",spans,pages,src)
    with pytest.raises(ValueError):
        r.evidence_cell({**row,"domain":"USB_VDD","minimum_v":3.3,"maximum_v":3.3,"evidence":["p1l5"]},
                        spec,"operating_supply","ranges",spans,pages,src)
    # A data row cannot borrow a heading outside the authorized supplied spans.
    with pytest.raises(ValueError):
        r.evidence_cell(row,spec,"absolute_supply","limits",[v2.render_span(1,3,3,pages)],pages,src)


def test_recovery_preserves_proposals_and_bounds_scope():
    contract=json.loads(v2.CONTRACT.read_text())
    qs=[{"field_id":"serial","question":"Serial counts"},{"field_id":"wrong_ordering_code","question":"Exact code"}]
    first=[{"field_id":"serial","members":{
        "uart_count":{"status":"proposed","value":2},
        "spi_count":{"status":"unresolved","value":None},
        "i2c_count":{"status":"rejected","value":None}}},
        {"field_id":"wrong_ordering_code","members":{"documented_capacity":{"status":"unresolved","value":None}}}]
    pending,sub=r.recovery_plan(first,qs,contract)
    assert [q["field_id"] for q in pending]==["serial"]
    assert set(sub["fields"]["serial"]["members"])=={"spi_count","i2c_count"}
    second=[{"field_id":"serial","members":{
        "spi_count":{"status":"proposed","value":2},
        "i2c_count":{"status":"unresolved","value":None}}}]
    merged,changes=r.merge_recovery(first,second,contract)
    assert merged[0]["members"]["uart_count"]==first[0]["members"]["uart_count"]
    assert merged[0]["members"]["spi_count"]["value"]==2
    assert len(changes)==1
    assert first[0]["members"]["spi_count"]["value"] is None


def test_coverage_and_table_conflicts():
    contract=json.loads(v2.CONTRACT.read_text())
    domains={"field_id":"supply_domains","members":{"domains":{"status":"proposed","value":[{"domain":"IOVDD"},{"domain":"DVDD"}]}}}
    row={"domain":"IOVDD","minimum_v":1.8,"maximum_v":3.3,"nominal_v":None,"conditions":[]}
    old={"field_id":"operating_supply","members":{"ranges":{"status":"proposed","value":[row]}}}
    r.coverage([domains,old])
    assert old["members"]["ranges"]["status"]=="partial"
    assert old["members"]["ranges"]["missing_discovered_domains"]==["dvdd"]
    new={"field_id":"operating_supply","members":{"ranges":{"status":"proposed","value":[{**row,"maximum_v":3.6}]}}}
    merged,_=r.merge_recovery([domains,old],[new],contract)
    assert merged[1]["members"]["ranges"]["value"]==[row]
    assert merged[1]["members"]["ranges"]["recovery_conflicts"]


def test_retrieval_keeps_header_with_row():
    pages=[["Introduction"],["Absolute maximum ratings","Domain         Min       Max       Unit"]+
            [""]*20+["IOVDD          -0.5      3.63      V"]]
    qs=[{"field_id":"absolute_supply","question":"IOVDD absolute maximum ratings"}]
    contract=json.loads(v2.CONTRACT.read_text())
    with sqlite3.connect(":memory:") as db:
        v2.v1.index_pages(db,pages)
        spans,_=r.candidate_spans(db,pages,qs,contract,10000)
        assert any(s.page==2 and s.first<=2 and s.last>=23 for s in spans)
        assert not r.candidate_spans(db,pages,qs,contract,1)[0]


def test_rating_context_cannot_be_borrowed_from_another_table():
    pages=[["Absolute maximum ratings",
            "Domain         Min       Max       Unit",
            "IOVDD          -0.5      3.63      V",
            "Recommended operating conditions",
            "Domain         Min       Max       Unit",
            "IOVDD          1.8       3.3       V"]]
    spans=[v2.render_span(1,1,6,pages)]
    row={"domain":"IOVDD","minimum_v":1.8,"maximum_v":3.3,
         "conditions":[],"evidence":["p1l6","p1l1"]}
    spec={"domain":"text","minimum_v":"number?","maximum_v":"number?"}
    src={"document_id":"test","sha256":"a"*64}
    with pytest.raises(ValueError,match="SUPPLY_BOUND_COLUMN_NOT_SUPPORTED"):
        r.evidence_cell(row,spec,"absolute_supply","limits",spans,pages,src)
    assert r.evidence_cell(row,spec,"operating_supply","ranges",spans,pages,src)
    assert not list(r.quantities("12 MB/s","mbps"))


def test_split_supply_specifications_caption():
    pages=[["5.6. Power Supplies",
            "",
            "Table 655.",
            "Power Supply Specifications",
            "    Power Supply                Supplies               Min                    Typ                    Max                   Units",
            "            a",
            "    IOVDD                       Digital IO             1.62                 1.8 / 3.3                3.63                    V",
            "            b",
            "    DVDD                      Digital core             1.05                   1.1                    1.16                    V",
            "    VREG_VIN                Voltage regulator          1.62                 1.8 / 3.3                3.63                    V",
            "    USB_VDD                    USB PHY                 3.135                  3.3                    3.63                    V",
            "                 c",
            "    ADC_AVDD                      ADC                  1.62                   3.3                    3.63                    V"]]
    spans=[v2.render_span(1,1,13,pages)]
    spec={"domain":"text","minimum_v":"number?","maximum_v":"number?","nominal_v":"number?"}
    src={"document_id":"test","sha256":"a"*64}
    for line,domain,lo,hi in [(7,"IOVDD",1.62,3.63),(9,"DVDD",1.05,1.16),
                              (10,"VREG_VIN",1.62,3.63),(11,"USB_VDD",3.135,3.63),
                              (13,"ADC_AVDD",1.62,3.63)]:
        row={"domain":domain,"minimum_v":lo,"maximum_v":hi,"nominal_v":None,
             "conditions":[],"evidence":[f"p1l{line}"]}
        accepted=r.evidence_cell(row,spec,"operating_supply","ranges",spans,pages,src)
        assert any(c["quote"]=="Power Supply Specifications" for c in accepted["table_context"])
        with pytest.raises(ValueError,match="SUPPLY_BOUND_COLUMN_NOT_SUPPORTED"):
            r.evidence_cell(row,spec,"absolute_supply","limits",spans,pages,src)
    # A bare Min/Typ/Max header without the supply-specification label
    # cannot establish operating-rating semantics.
    pages[0][3]="Unclassified measurements"
    with pytest.raises(ValueError,match="SUPPLY_BOUND_COLUMN_NOT_SUPPORTED"):
        r.evidence_cell(row,spec,"operating_supply","ranges",spans,pages,src)


def test_operating_nominal_from_typical_column():
    pages=[["Power supply specifications",
            "Table 1. Power Supply Specifications",
            "Domain         Min       Typ       Max       Unit",
            "CORE           1.05      1.1       1.16      V",
            "IO             1.62      1.8 / 3.3 3.63      V"]]
    spans=[v2.render_span(1,1,5,pages)]
    spec={"domain":"text","minimum_v":"number?","maximum_v":"number?","nominal_v":"number?"}
    src={"document_id":"test","sha256":"a"*64}
    row={"domain":"CORE","minimum_v":1.05,"maximum_v":1.16,"nominal_v":1.1,
         "conditions":[],"evidence":["p1l4"]}
    assert r.evidence_cell(row,spec,"operating_supply","ranges",spans,pages,src)
    with pytest.raises(ValueError,match="NOMINAL_VALUE_CONTEXT_REQUIRED"):
        r.evidence_cell({**row,"nominal_v":1.16},spec,"operating_supply","ranges",spans,pages,src)
    with pytest.raises(ValueError,match="NOMINAL_VALUE_CONTEXT_REQUIRED"):
        r.evidence_cell({**row,"nominal_v":3.3,"evidence":["p1l4","p1l5"]},
                        spec,"operating_supply","ranges",spans,pages,src)


def test_prose_shared_unit_between_range():
    assert set(r.quantities("Designed for crystals between 5 and 15 MHz","mhz"))=={5,15}
    assert 5 not in set(r.quantities("There are 5 pins and 15 MHz clock","mhz"))
    assert -40 in set(r.quantities("between −40 and 85 °C","c"))


def test_dma_transfer_width_is_not_channel_capacity():
    pages=[["The DMA can perform one read access and one write access, up to 32 bits in size, every clock cycle. There are 12 independent",
            "channels, each which supervise a sequence of bus transfers.",
            "The DMA IP supports up to 12 channels."]]
    spans=[v2.render_span(1,1,3,pages)]
    src={"document_id":"test","sha256":"a"*64}
    cell={"value":12,"conditions":[],"evidence":["p1l1-p1l2"]}
    assert r.evidence_cell(cell,{"value":"int"},"dma","implemented_channel_count",spans,pages,src)["value"]==12
    with pytest.raises(ValueError,match="GENERIC_IP_CAPACITY"):
        r.evidence_cell({**cell,"evidence":["p1l3"]},{"value":"int"},
                        "dma","implemented_channel_count",spans,pages,src)


def test_usb_same_role_multiple_rates():
    contract=json.loads(v2.CONTRACT.read_text())
    rule=contract["fields"]["usb"]["members"]["signalling_rates"]
    assert r.row_key({"mode":"Host","rate_mbps":12},rule)!=r.row_key({"mode":"Host","rate_mbps":1.5},rule)


def test_crystal_range_requires_role_and_endpoint():
    pages=[["The RP2040 supports 1 MHz to",
            "15 MHz crystals and the Hardware design with RP2040 uses a 12 MHz crystal.",
            "The crystal oscillator on RP2040 is designed for crystals between 5 and 15 MHz,",
            "so typically REFDIV should be 1."]]
    spans=[v2.render_span(1,1,4,pages)]
    src={"document_id":"test","sha256":"a"*64}
    def validate(member,value,ids):
        return r.evidence_cell({"value":value,"conditions":[],"evidence":ids},
            {"value":"number"},"crystal",member,spans,pages,src)
    assert validate("supported_minimum_mhz",1,["p1l1-p1l2"])
    assert validate("supported_maximum_mhz",15,["p1l1-p1l2"])
    assert validate("designed_minimum_mhz",5,["p1l3"])
    assert validate("designed_maximum_mhz",15,["p1l3"])
    for member,value,ids in [
        ("designed_minimum_mhz",12,["p1l1-p1l2"]),
        ("designed_maximum_mhz",12,["p1l1-p1l2"]),
        ("designed_maximum_mhz",15,["p1l1-p1l2"]),
        ("designed_minimum_mhz",15,["p1l3"]),
        ("supported_minimum_mhz",5,["p1l3"]),
        ("supported_maximum_mhz",12,["p1l1-p1l2"]),
    ]:
        with pytest.raises(ValueError,match="CRYSTAL_RANGE_ROLE_OR_BOUND_NOT_SUPPORTED"):
            validate(member,value,ids)


def test_dedicated_flash_io_count_alias():
    assert r.count_supported(6,"6 dedicated IO for SPI Flash (supporting XIP)","qspi_gpio_count")
    assert r.count_supported(8,"Eight dedicated I/O for QSPI flash","qspi_gpio_count")
    assert not r.count_supported(6,"6 SRAM banks and dedicated IO for SPI Flash","qspi_gpio_count")
