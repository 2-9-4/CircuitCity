"""Offline electrical contract fixtures. Evidence and reviews are synthetic."""
from decimal import Decimal
from uuid import UUID

import pytest
from pydantic import ValidationError

from circuitcity.cad.native import Netlist, read_netlist
from circuitcity.contracts.artifacts import Artifact, ArtifactRef, ArtifactSet, EvidenceRef
from circuitcity.contracts.base import load_record, sha256
from circuitcity.contracts.electrical import (
    AnalogPort, BusContract, BusDevice, DifferentialContract, DigitalPort,
    ElectricalContract, ElectricalReview, Interval, NetContract, PhysicalEnvelope,
    Pin, PowerPort, Rated,
)
from circuitcity.contracts.electrical_checks import (
    SCHEMA, check_electrical, port_notes, scheduler_checker,
)
from circuitcity.contracts.tasks import Proposal
from test_contracts import task, result

CONDITIONS = ("25 C", "declared worst-case loaded scenario")
EVIDENCE = EvidenceRef(evidence_id=UUID(int=1),
    source=ArtifactRef(artifact_id=UUID(int=2), sha256=sha256(b"synthetic evidence")),
    source_kind="calculation", locator="fixture only")
E = (EVIDENCE,)


def q(value, unit, qualifier, **kwargs):
    return Rated(value=Decimal(str(value)) if value is not None else None,
                 unit=unit, qualifier=qualifier, conditions=kwargs.pop("conditions", CONDITIONS),
                 evidence=kwargs.pop("evidence", E),
                 unknown_reason="not specified" if value is None else None, **kwargs)


def interval(lo, hi, unit="V"):
    return Interval(minimum=q(lo, unit, "min"), maximum=q(hi, unit, "max"))


def pin(ref, number="1"):
    return Pin(ref=ref, pin=number)


def rail():
    source = PowerPort(name="regulator", pin=pin("U1"), evidence=E, role="source", enabled=True,
        voltage=interval("3.2", "3.4"), continuous=q("0.5", "A", "min"),
        peak=q("0.8", "A", "min"), peak_duration=q("0.02", "s", "min"),
        inrush=q("0.8", "A", "min"), ripple=q("0.02", "V", "max"),
        ready_time=q("0.001", "s", "max"))
    load = PowerPort(name="load", pin=pin("U2"), evidence=E, role="load", enabled=True,
        voltage=interval("3.0", "3.6"), continuous=q("0.2", "A", "max"),
        peak=q("0.35", "A", "max"), peak_duration=q("0.005", "s", "max"),
        inrush=q("0.3", "A", "max"), ripple=q("0.05", "V", "max"),
        ready_time=q("0.002", "s", "min"))
    other = load.model_copy(update={"name": "load2", "pin": pin("U3")})
    return NetContract(name="/3V3", ports=(source, load, other), evidence=E)


def digital():
    source = DigitalPort(name="tx", pin=pin("U1", "2"), evidence=E,
        drive="push_pull", powered=True, polarity="active_high", reset_state="low",
        voltage=interval("0", "3.4"), high=q("2.9", "V", "min"), low=q("0.3", "V", "max"),
        high_current=q("0.004", "A", "min"), low_current=q("0.004", "A", "min"),
        max_frequency=q("1000000", "Hz", "min"))
    load = DigitalPort(name="rx", pin=pin("U2", "2"), evidence=E,
        drive="input", powered=True, polarity="active_high", reset_state="low",
        input_voltage=interval("0", "3.6"), absolute=interval("-0.3", "3.6"),
        input_high=q("2.0", "V", "min"), input_low=q("0.8", "V", "max"),
        input_high_current=q("0.0001", "A", "max"),
        input_low_current=q("0.0001", "A", "max"), max_frequency=q("1000000", "Hz", "min"))
    return NetContract(name="/TX", ports=(source, load), evidence=E,
                       frequency=q("100000", "Hz", "max"))


def analog():
    source = AnalogPort(name="sensor", pin=pin("U1", "3"), role="source", evidence=E,
        voltage=interval("0.1", "2.9"), impedance=q("100", "ohm", "max"),
        noise=q("0.001", "V", "max"), bandwidth=q("10000", "Hz", "min"))
    load = AnalogPort(name="adc", pin=pin("U2", "3"), role="input", evidence=E,
        voltage=interval("0", "3.3"), absolute=interval("-0.3", "3.6"),
        impedance=q("10000", "ohm", "min"), noise=q("0.01", "V", "max"),
        bandwidth=q("1000", "Hz", "min"))
    return NetContract(name="/ADC", ports=(source, load), evidence=E,
                       min_impedance_ratio=q("10", "1", "min"))


def native_for(nets):
    return Netlist((), tuple(sorted((n.name, tuple(sorted((p.pin.ref, p.pin.pin)
                  for p in n.ports))) for n in nets)))


def contract(*nets, phase="normal", native=None, **kwargs):
    native = native if native is not None else native_for(nets)
    return ElectricalContract(name="fixture", phase=phase, conditions=CONDITIONS,
                              netlist_digest=native.digest, nets=nets, **kwargs), native


def reviewed(c):
    return ElectricalReview(contract_digest=c.digest(), reviewer="fixture-human",
        reviewed_claims=tuple(x.digest() for x in (*c.nets, *c.buses, *c.differential, *c.envelopes)))


def codes(c, native):
    report = check_electrical(c, native, reviewed(c))
    return {f.code for f in report.findings}


def change_port(net, index, **changes):
    ports = list(net.ports)
    ports[index] = ports[index].model_copy(update=changes)
    return net.model_copy(update={"ports": tuple(ports)})


def test_positive_mixed_contract_and_roundtrip():
    c, native = contract(rail(), digital(), analog())
    review = reviewed(c)
    rep = check_electrical(c, native, review)
    assert rep.passed, rep.findings
    assert load_record(ElectricalContract, c.canonical_bytes()) == c
    assert load_record(ElectricalReview, review.canonical_bytes()) == review
    assert check_electrical(c, native, review).canonical_bytes() == rep.canonical_bytes()
    notes = port_notes(c)
    assert "/3V3" in notes and "0.5 A" in notes and "U2.2" in notes
    assert "declared; verify independently" in notes
    assert not check_electrical(c, native).passed


@pytest.mark.parametrize("index,changes,code", [
    (1, {"continuous": q("0.4", "A", "max")}, "POWER_OVERLOAD"),
    (1, {"peak": q("0.6", "A", "max")}, "POWER_PEAK_OVERLOAD"),
    (1, {"inrush": q("0.6", "A", "max")}, "POWER_INRUSH_OVERLOAD"),
    (1, {"peak_duration": q("0.018", "s", "max")}, "PEAK_DURATION"),
    (1, {"ready_time": q("0.0001", "s", "min")}, "POWER_SEQUENCE"),
    (1, {"ripple": q("0.001", "V", "max")}, "POWER_RIPPLE"),
    (1, {"voltage": interval("3.3", "3.6")}, "POWER_VOLTAGE_RANGE"),
    (1, {"enabled": False, "safe_when_off": False}, "BACKFEED"),
    (1, {"enabled": False}, "UNKNOWN_BACKFEED"),
    (1, {"continuous": q(None, "A", "max")}, "UNKNOWN_LIMIT"),
    (1, {"continuous": q("0.2", "A", "typ")}, "INVALID_LIMIT"),
    (1, {"continuous": q("0.2", "A", "max", conditions=("different",))}, "CONDITION_MISMATCH"),
    (1, {"continuous": q("0.2", "A", "max", evidence=())}, "MISSING_EVIDENCE"),
    (1, {"role": "source"}, "POWER_SOURCE_CONFLICT"),
])
def test_power_negative_cases(index, changes, code):
    c, native = contract(change_port(rail(), index, **changes))
    assert code in codes(c, native)


@pytest.mark.parametrize("index,changes,code", [
    (1, {"input_high": q("3.0", "V", "min")}, "LOGIC_HIGH_MARGIN"),
    (1, {"input_low": q("0.1", "V", "max")}, "LOGIC_LOW_MARGIN"),
    (1, {"absolute": interval("-0.3", "3.0")}, "DIGITAL_ABSOLUTE_MAX"),
    (1, {"input_voltage": interval("0", "3.0")}, "DIGITAL_OPERATING_RANGE"),
    (1, {"input_high_current": q("0.005", "A", "max")}, "DIGITAL_DRIVE_HIGH"),
    (1, {"input_low_current": q("0.005", "A", "max")}, "DIGITAL_DRIVE_LOW"),
    (1, {"powered": False, "safe_when_off": False}, "BACKFEED"),
    (1, {"drive": "push_pull"}, "DIGITAL_CONTENTION"),
    (1, {"max_frequency": q("50000", "Hz", "min")}, "DIGITAL_FREQUENCY"),
    (1, {"polarity": "active_low"}, "POLARITY_MISMATCH"),
])
def test_logic_negative_cases(index, changes, code):
    c, native = contract(change_port(digital(), index, **changes))
    assert code in codes(c, native)


def test_reset_and_analog():
    c, native = contract(change_port(digital(), 1, reset_state="high"), phase="reset")
    assert "RESET_STATE_MISMATCH" in codes(c, native)
    c, native = contract(change_port(analog(), 1, impedance=q("100", "ohm", "min")))
    assert "ANALOG_LOADING" in codes(c, native)
    c, native = contract(change_port(analog(), 1, noise=q("0.0001", "V", "max")))
    assert "ANALOG_NOISE" in codes(c, native)


def i2c_line(name, number):
    source = digital().ports[0]
    receiver = digital().ports[1]
    pullup = source.model_copy(update={"name":"pullup", "pin":pin("R" + number),
        "drive":"pullup", "polarity":"none", "reset_state":"high",
        "low_current":q("0.001", "A", "max"), "rise_time":q("1e-7", "s", "max")})
    def drain(ref, label):
        return source.model_copy(update={"name":label, "pin":pin(ref, number),
            "drive":"open_drain", "receives":True, "polarity":"none", "reset_state":"high_z",
            "input_voltage":receiver.input_voltage, "absolute":receiver.absolute,
            "input_high":receiver.input_high, "input_low":receiver.input_low,
            "input_high_current":receiver.input_high_current,
            "input_low_current":receiver.input_low_current, "rise_time":q("3e-7", "s", "max")})
    return NetContract(name=name, evidence=E, frequency=q("100000", "Hz", "max"),
        ports=(pullup, drain("U1","controller"), drain("U2","target1"), drain("U3","target2")))


def test_i2c_addresses_and_open_drain():
    sda, scl = i2c_line("/SDA","4"), i2c_line("/SCL","5")
    bus = BusContract(name="I2C", protocol="i2c", lines=(sda.name, scl.name), evidence=E,
        topology="multi_drop", devices=(BusDevice(ref="U1", role="controller"),
        BusDevice(ref="U2", role="target", address=0x20), BusDevice(ref="U3", role="target", address=0x21)))
    c, native = contract(sda, scl, buses=(bus,))
    assert not codes(c, native)
    collision = bus.model_copy(update={"devices": (*bus.devices[:2],
        BusDevice(ref="U3", role="target", address=0x20))})
    c, native = contract(sda, scl, buses=(collision,))
    assert "BUS_ADDRESS_CONFLICT" in codes(c, native)
    c, native = contract(change_port(sda, 0, rise_time=q("1e-6", "s", "max")), scl, buses=(bus,))
    assert "OPEN_DRAIN_RISE_TIME" in codes(c, native)


def test_physical_constraints_and_termination():
    a, b = digital(), digital()
    b = b.model_copy(update={"name":"/OTHER", "ports":tuple(p.model_copy(update={
        "pin":pin(p.pin.ref, "8")}) for p in b.ports)})
    diff = DifferentialContract(name="pair", positive=a.name, negative=b.name, evidence=E,
        required_impedance=interval("90","110","ohm"), actual_impedance=interval("95","105","ohm"),
        max_skew=q("1e-10","s","max"), actual_skew=q("5e-11","s","max"),
        allowed_layers=("F.Cu",), actual_layers=("F.Cu",))
    envelope = PhysicalEnvelope(name="temperature", kind="thermal", unit="K", evidence=E,
        required=interval("273","358","K"), actual=interval("290","320","K"))
    c, native = contract(a, b, differential=(diff,), envelopes=(envelope,))
    assert not codes(c, native)
    bad = diff.model_copy(update={"actual_impedance":interval("110","120","ohm"),
                                   "actual_layers":("B.Cu",)})
    hot = envelope.model_copy(update={"actual":interval("290","400","K")})
    bus = BusContract(name="CAN", protocol="can", lines=(a.name,b.name),
        topology="linear", evidence=E, devices=(BusDevice(ref="U1",role="peer"),
        BusDevice(ref="U2",role="peer")), terminators=("R1",),
        termination_ohm=interval("110","130","ohm"), required_termination_ohm=interval("115","125","ohm"))
    c, native = contract(a,b,differential=(bad,),envelopes=(hot,),buses=(bus,))
    assert {"DIFFERENTIAL_IMPEDANCE","DIFFERENTIAL_LAYERS","PHYSICAL_ENVELOPE",
            "BUS_TERMINATION","BUS_TERMINATION_VALUE"} <= codes(c,native)


def test_netlist_revision_membership_and_unreviewed_changes(tmp_path):
    xml = tmp_path / "netlist.xml"
    xml.write_text('<export><components><comp ref="U1"/><comp ref="U2"/></components>'
        '<nets><net name="/TX"><node ref="U1" pin="2"/><node ref="U2" pin="2"/>'
        '</net></nets></export>')
    native = read_netlist(xml)
    c, _ = contract(digital(), native=native)
    review = reviewed(c)
    assert check_electrical(c,native,review).passed
    xml.write_text(xml.read_text().replace('ref="U2" pin="2"', 'ref="U2" pin="9"'))
    assert {"STALE_NATIVE_NETLIST","NET_MEMBERSHIP_MISMATCH"} <= codes(c,read_netlist(xml))
    changed = c.model_copy(update={"nets": (change_port(digital(),1,input_high=q("2.1","V","min")),)})
    assert "UNREVIEWED_CLAIM" in {f.code for f in check_electrical(changed,native,review).findings}
    with pytest.raises(ValidationError):
        ElectricalContract(name="empty",phase="normal",conditions=CONDITIONS,
                           netlist_digest=native.digest,nets=())


def test_scheduler_adapter_trusted_artifacts(tmp_path):
    xml = b'<export><components><comp ref="U1"/><comp ref="U2"/></components><nets><net name="/TX"><node ref="U1" pin="2"/><node ref="U2" pin="2"/></net></nets></export>'
    path = tmp_path / "netlist.xml"
    path.write_bytes(xml)
    c, _ = contract(digital(),native=read_netlist(path))
    raw, review = c.canonical_bytes(), reviewed(c).canonical_bytes()
    def ref(n, data):
        return ArtifactRef(artifact_id=UUID(int=n),sha256=sha256(data))
    nr, rr, pr = ref(10,xml),ref(11,review),ref(12,raw)
    spec = task(payload_schema=SCHEMA,inputs=ArtifactSet(artifacts=(nr,rr)))
    proposal = Proposal(payload=pr,schema_name=SCHEMA,payload_schema_version=1,format="structured_json")
    artifact = Artifact(ref=pr,kind="proposal",media_type="application/json",size_bytes=len(raw),
                        path="scratch/patch.json")
    res = result(spec,proposal=proposal,artifacts=(artifact,))
    inputs = ArtifactSet(artifacts=(nr,rr,pr))
    data = {nr.artifact_id:xml,rr.artifact_id:review,pr.artifact_id:raw}
    checker = scheduler_checker(nr,rr)
    assert checker(spec,res,data,inputs).status == "passed"
    assert checker(spec,res,{**data,rr.artifact_id:b"forged"},inputs).status == "execution_failed"
    untrusted = spec.model_copy(update={"inputs":ArtifactSet(artifacts=(nr,))})
    assert checker(untrusted,res,data,inputs).status == "execution_failed"
