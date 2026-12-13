"""Deterministic, conservative scenario checks on reviewed SI bounds."""
from collections.abc import Mapping
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
import tempfile
from typing import Literal
from uuid import UUID, NAMESPACE_URL, uuid5

from circuitcity.cad.native import Netlist, read_netlist
from circuitcity.contracts.approval import CheckResult
from circuitcity.contracts.artifacts import ArtifactRef, ArtifactSet, EvidenceRef
from circuitcity.contracts.base import Digest, Record, load_record, sha256
from circuitcity.contracts.electrical import (
    AnalogPort, BusContract, DigitalPort, ElectricalContract, ElectricalReview,
    Interval, NetContract, PowerPort, Rated,
)
from circuitcity.contracts.quantities import Unit
from circuitcity.contracts.tasks import Finding, TaskResult, TaskSpec
from circuitcity.workflow.scheduler import Checker

CHECK_ID = "electrical_interfaces"
CHECK_VERSION = "1"
SCHEMA = "electrical_contract"
Qualifier = Literal["min", "max"]


class ElectricalReport(Record):
    contract_digest: Digest
    native_digest: Digest
    review_digest: Digest | None
    findings: tuple[Finding, ...]

    @property
    def passed(self) -> bool:
        return not any(f.blocking for f in self.findings)

    def check_result(self, inputs: ArtifactSet) -> CheckResult:
        return CheckResult(check_id=CHECK_ID, implementation_version=CHECK_VERSION,
                           inputs=inputs, status="passed" if self.passed else "violations",
                           findings=self.findings)


class _Check:
    def __init__(self, contract: ElectricalContract, native: Netlist,
                 review: ElectricalReview | None) -> None:
        self.contract = contract
        self.native = native
        self.review = review
        self.findings: list[Finding] = []
        self.native_nets = dict(native.nets)

    def fail(self, code: str, where: str, detail: str,
             evidence: tuple[EvidenceRef, ...] = ()) -> None:
        msg = where + ": " + detail
        uid = uuid5(NAMESPACE_URL, self.contract.digest() + ":" + code + ":" + msg)
        if not any(f.finding_id == uid for f in self.findings):
            self.findings.append(Finding(finding_id=uid, code=code, severity="error",
                blocking=True, message=msg, check_id=CHECK_ID, evidence=evidence))

    def reviewed(self, claim: Record, evidence: tuple[EvidenceRef, ...], where: str) -> None:
        if not evidence:
            self.fail("MISSING_EVIDENCE", where, "No claim provenance")
        if (self.review is None or self.review.contract_digest != self.contract.digest()
                or claim.digest() not in self.review.reviewed_claims):
            self.fail("UNREVIEWED_CLAIM", where, "No matching trusted review", evidence)

    def val(self, q: Rated | None, unit: Unit, qualifier: Qualifier, where: str,
            *, nonnegative: bool = False) -> Decimal | None:
        if q is None or q.value is None:
            self.fail("UNKNOWN_LIMIT", where, "Required guaranteed bound is unknown")
            return None
        if q.unit != unit or q.qualifier != qualifier:
            self.fail("INVALID_LIMIT", where, f"Expected {qualifier} bound in {unit}", q.evidence)
            return None
        if nonnegative and q.value < 0:
            self.fail("INVALID_LIMIT", where, "Expected a nonnegative magnitude", q.evidence)
            return None
        if set(q.conditions) != set(self.contract.conditions):
            self.fail("CONDITION_MISMATCH", where, "Bound does not cover the exact scenario", q.evidence)
            return None
        if not q.evidence:
            self.fail("MISSING_EVIDENCE", where, "No bound provenance")
            return None
        return q.value

    def interval(self, x: Interval | None, unit: Unit, where: str,
                 *, nonnegative: bool = False) -> tuple[Decimal, Decimal] | None:
        lo = self.val(x.minimum if x else None, unit, "min", where + ".min",
                      nonnegative=nonnegative)
        hi = self.val(x.maximum if x else None, unit, "max", where + ".max",
                      nonnegative=nonnegative)
        return (lo, hi) if lo is not None and hi is not None else None

    def fits(self, actual: tuple[Decimal, Decimal] | None,
             allowed: tuple[Decimal, Decimal] | None, where: str, code: str) -> None:
        if actual is not None and allowed is not None and (
                actual[0] < allowed[0] or actual[1] > allowed[1]):
            self.fail(code, where, f"Envelope {actual} outside allowed {allowed}")

    def le(self, actual: Decimal | Fraction | None, limit: Decimal | Fraction | None,
           where: str, code: str) -> None:
        if actual is not None and limit is not None and actual > limit:
            self.fail(code, where, f"Demand {actual} exceeds bound {limit}")

    @staticmethod
    def total(values: list[Decimal | None]) -> Fraction | None:
        # Exact rational addition, not Decimal context rounding or float.
        if any(v is None for v in values):
            return None
        return sum((Fraction(v) for v in values if v is not None), Fraction(0))

    def power(self, net: NetContract, ports: list[PowerPort]) -> None:
        active = []
        for p in ports:
            if p.enabled is None:
                self.fail("UNKNOWN_POWER_STATE", net.name + "/" + p.name, "Enable state unknown")
            elif p.enabled:
                active.append(p)
        sources = [p for p in active if p.role == "source"]
        loads = [p for p in active if p.role == "load"]
        if not sources:
            if loads or self.contract.phase != "power_off" or any(p.enabled is None for p in ports):
                self.fail("MISSING_POWER_SOURCE", net.name, "No enabled supply for this scenario")
            return
        if len(sources) != 1:
            self.fail("POWER_SOURCE_CONFLICT", net.name, "Parallel sources require a separate sharing model")
            return
        source = sources[0]
        if not loads:
            self.fail("MISSING_POWER_LOAD", net.name, "No declared enabled load")
        for p in ports:
            if p.enabled is False and p.safe_when_off is not True:
                self.fail("BACKFEED" if p.safe_when_off is False else "UNKNOWN_BACKFEED",
                          net.name + "/" + p.name, "Disabled endpoint on energized rail")
        supply = self.interval(source.voltage, "V", net.name + "/source.voltage")
        ratings: tuple[tuple[str, Unit, Qualifier], ...] = (
            ("continuous", "A", "min"), ("peak", "A", "min"),
            ("peak_duration", "s", "min"), ("inrush", "A", "min"),
            ("ripple", "V", "max"), ("ready_time", "s", "max"),
        )
        capacities = {
            key: self.val(getattr(source, key), unit, qual, net.name + "/source." + key,
                          nonnegative=True)
            for key, unit, qual in ratings
        }
        continuous: list[Decimal | None] = []
        peaks: list[Decimal | None] = []
        inrush: list[Decimal | None] = []
        durations: list[Decimal | None] = []
        for p in loads:
            where = net.name + "/" + p.name
            self.fits(supply, self.interval(p.voltage, "V", where + ".voltage"),
                      where, "POWER_VOLTAGE_RANGE")
            steady = self.val(p.continuous, "A", "max", where + ".continuous", nonnegative=True)
            peak = self.val(p.peak, "A", "max", where + ".peak", nonnegative=True)
            surge = self.val(p.inrush, "A", "max", where + ".inrush", nonnegative=True)
            duration = self.val(p.peak_duration, "s", "max", where + ".peak_duration",
                                nonnegative=True)
            continuous.append(steady)
            peaks.append(peak)
            inrush.append(surge)
            self.le(steady, peak, where, "INCONSISTENT_PEAK")
            self.le(surge, peak, where, "INCONSISTENT_PEAK")
            durations.append(duration)
            self.le(capacities["ripple"], self.val(p.ripple, "V", "max", where + ".ripple",
                    nonnegative=True), where, "POWER_RIPPLE")
            self.le(capacities["ready_time"], self.val(p.ready_time, "s", "min",
                    where + ".ready_time", nonnegative=True), where, "POWER_SEQUENCE")
        self.le(self.total(continuous), capacities["continuous"], net.name, "POWER_OVERLOAD")
        self.le(self.total(peaks), capacities["peak"], net.name, "POWER_PEAK_OVERLOAD")
        self.le(self.total(inrush), capacities["inrush"], net.name, "POWER_INRUSH_OVERLOAD")
        # At most one peak event per load in this declared scenario. Summing
        # durations conservatively covers staggered as well as coincident peaks.
        self.le(self.total(durations), capacities["peak_duration"], net.name, "PEAK_DURATION")

    def digital(self, net: NetContract, ports: list[DigitalPort]) -> None:
        for p in ports:
            where = net.name + "/" + p.name
            if p.powered is None:
                self.fail("UNKNOWN_POWER_STATE", where, "Digital power state unknown")
            if p.powered is False and p.drive in ("push_pull", "open_drain", "pullup"):
                self.fail("UNPOWERED_DRIVER", where, "Unpowered active driver")
            if p.polarity == "unknown" or p.reset_state == "unknown":
                self.fail("UNKNOWN_DIGITAL_STATE", where, "Polarity or reset state unknown")
        drivers = [p for p in ports if p.drive == "push_pull"]
        drains = [p for p in ports if p.drive == "open_drain"]
        pullups = [p for p in ports if p.drive == "pullup"]
        receivers = [p for p in ports if p.drive in ("input", "high_z") or p.receives is True]
        for p in drains:
            if p.receives is None:
                self.fail("UNKNOWN_DIGITAL_DIRECTION", net.name + "/" + p.name,
                          "Open-drain receive capability must be classified")
        if len(drivers) > 1 or (drivers and (drains or pullups)) or len(pullups) > 1:
            self.fail("DIGITAL_CONTENTION", net.name, "Multiple or incompatible active drivers")
            return
        if not drivers and (not drains or len(pullups) != 1):
            self.fail("UNDRIVEN_DIGITAL", net.name, "Need one push-pull driver or open-drain with one pullup")
            return
        if not receivers:
            self.fail("MISSING_DIGITAL_RECEIVER", net.name, "No declared receiving endpoint")
        high_driver = drivers[0] if drivers else pullups[0]
        low_drivers = drivers or drains
        high = self.val(high_driver.high, "V", "min", net.name + "/driver.high")
        physical = [self.interval(p.voltage, "V", net.name + "/" + p.name + ".voltage")
                    for p in (drivers or [*drains, *pullups])]
        swing = None if any(v is None for v in physical) else (
            min(v[0] for v in physical if v is not None),
            max(v[1] for v in physical if v is not None))
        lows = [self.val(p.low, "V", "max", net.name + "/" + p.name + ".low")
                for p in low_drivers]
        low = None if any(v is None for v in lows) else max(v for v in lows if v is not None)
        if high is not None and low is not None and high <= low:
            self.fail("INVALID_DRIVER_LEVELS", net.name, "No guaranteed separation of high and low")
        if swing is not None and ((high is not None and high > swing[1])
                                  or (low is not None and low < swing[0])):
            self.fail("INVALID_DRIVER_LEVELS", net.name, "Driver guarantees outside physical envelope")
        high_load: list[Decimal | None] = []
        low_load: list[Decimal | None] = []
        for p in receivers:
            where = net.name + "/" + p.name
            if p.powered is False and p.safe_when_off is not True:
                self.fail("BACKFEED" if p.safe_when_off is False else "UNKNOWN_BACKFEED",
                          where, "Unpowered digital input on driven net")
            if (p.polarity != "none" and high_driver.polarity != "none"
                    and p.polarity != high_driver.polarity):
                self.fail("POLARITY_MISMATCH", where, "Active polarity differs")
            vih = self.val(p.input_high, "V", "min", where + ".VIH")
            vil = self.val(p.input_low, "V", "max", where + ".VIL")
            self.le(vih, high, where, "LOGIC_HIGH_MARGIN")
            self.le(low, vil, where, "LOGIC_LOW_MARGIN")
            if vih is not None and vil is not None and vil >= vih:
                self.fail("INVALID_LOGIC_THRESHOLDS", where, "VIL must be less than VIH")
            self.fits(swing, self.interval(p.input_voltage, "V", where + ".input_voltage"),
                      where, "DIGITAL_OPERATING_RANGE")
            self.fits(swing, self.interval(p.absolute, "V", where + ".absolute"),
                      where, "DIGITAL_ABSOLUTE_MAX")
            high_load.append(self.val(p.input_high_current, "A", "max", where + ".input_high_current",
                                      nonnegative=True))
            low_load.append(self.val(p.input_low_current, "A", "max", where + ".input_low_current",
                                     nonnegative=True))
        if drains:
            # Reviewed pullup equivalent must include worst-case leakage of
            # released open-drain outputs; low_current is its sink burden.
            low_load.append(self.val(high_driver.low_current, "A", "max",
                                     net.name + "/pullup.low_current", nonnegative=True))
        self.le(self.total(high_load), self.val(high_driver.high_current, "A", "min",
                net.name + "/driver.high_current", nonnegative=True), net.name, "DIGITAL_DRIVE_HIGH")
        for p in low_drivers:
            self.le(self.total(low_load), self.val(p.low_current, "A", "min",
                net.name + "/" + p.name + ".low_current", nonnegative=True),
                net.name + "/" + p.name, "DIGITAL_DRIVE_LOW")
        frequency = self.val(net.frequency, "Hz", "max", net.name + ".frequency", nonnegative=True)
        for p in ports:
            self.le(frequency, self.val(p.max_frequency, "Hz", "min",
                    net.name + "/" + p.name + ".max_frequency", nonnegative=True),
                    net.name + "/" + p.name, "DIGITAL_FREQUENCY")
        if drains:
            # Pullup's rise_time is a reviewed worst-case loaded rise time;
            # receivers/drains specify guaranteed tolerable time.
            rise = self.val(high_driver.rise_time, "s", "max", net.name + "/pullup.rise_time",
                            nonnegative=True)
            for p in [*drains, *receivers]:
                self.le(rise, self.val(p.rise_time, "s", "max",
                        net.name + "/" + p.name + ".rise_time", nonnegative=True),
                        net.name + "/" + p.name, "OPEN_DRAIN_RISE_TIME")
        if self.contract.phase == "reset":
            if drains:
                if any(p.reset_state not in ("low", "high_z") for p in drains):
                    self.fail("RESET_STATE_UNKNOWN", net.name, "Open-drain reset drive unresolved")
                state = "low" if any(p.reset_state == "low" for p in drains) else "high"
            else:
                state = high_driver.reset_state
                if state not in ("high", "low"):
                    self.fail("RESET_STATE_UNKNOWN", net.name, "Reset driver not guaranteed high or low")
            for p in receivers:
                if p.drive in ("input", "high_z") and p.reset_state not in ("any", state):
                    self.fail("RESET_STATE_MISMATCH", net.name + "/" + p.name,
                              "Reset level does not meet receiver requirement")

    def analog(self, net: NetContract, ports: list[AnalogPort]) -> None:
        sources = [p for p in ports if p.role == "source"]
        inputs = [p for p in ports if p.role == "input"]
        if len(sources) != 1 or not inputs:
            self.fail("ANALOG_TOPOLOGY", net.name, "One source and at least one load required")
            return
        s = sources[0]
        signal = self.interval(s.voltage, "V", net.name + "/source.voltage")
        source_z = self.val(s.impedance, "ohm", "max", net.name + "/source.impedance", nonnegative=True)
        ratio = self.val(net.min_impedance_ratio, "1", "min", net.name + ".min_impedance_ratio",
                         nonnegative=True)
        if ratio is not None and ratio <= 0:
            self.fail("INVALID_IMPEDANCE_RATIO", net.name, "Ratio must be positive")
        noise = self.val(s.noise, "V", "max", net.name + "/source.noise", nonnegative=True)
        bw = self.val(s.bandwidth, "Hz", "min", net.name + "/source.bandwidth", nonnegative=True)
        common = any(p.common_mode is not None for p in ports)
        cm = self.interval(s.common_mode, "V", net.name + "/source.common_mode") if common else None
        loads: list[Decimal | None] = []
        for p in inputs:
            where = net.name + "/" + p.name
            self.fits(signal, self.interval(p.voltage, "V", where + ".voltage"), where,
                      "ANALOG_RANGE")
            self.fits(signal, self.interval(p.absolute, "V", where + ".absolute"), where,
                      "ANALOG_ABSOLUTE_MAX")
            z = self.val(p.impedance, "ohm", "min", where + ".impedance", nonnegative=True)
            if z is not None and z <= 0:
                self.fail("INVALID_ANALOG_IMPEDANCE", where, "Input impedance must be positive")
                z = None
            loads.append(z)
            self.le(noise, self.val(p.noise, "V", "max", where + ".noise", nonnegative=True),
                    where, "ANALOG_NOISE")
            self.le(self.val(p.bandwidth, "Hz", "min", where + ".bandwidth", nonnegative=True),
                    bw, where, "ANALOG_BANDWIDTH")
            if common:
                self.fits(cm, self.interval(p.common_mode, "V", where + ".common_mode"),
                          where, "ANALOG_COMMON_MODE")
        if source_z is not None and ratio is not None and all(z is not None for z in loads):
            equivalent = 1 / sum((1 / Fraction(z) for z in loads if z is not None), Fraction(0))
            self.le(Fraction(source_z) * Fraction(ratio), equivalent, net.name, "ANALOG_LOADING")

    def bus(self, bus: BusContract) -> None:
        where = "bus/" + bus.name
        self.reviewed(bus, bus.evidence, where)
        nets = {n.name: n for n in self.contract.nets}
        if not set(bus.lines) <= nets.keys():
            self.fail("BUS_UNKNOWN_LINE", where, "Bus line is not contracted")
            return
        members = {p.pin.ref for name in bus.lines for p in nets[name].ports}
        if any(d.ref not in members for d in bus.devices):
            self.fail("BUS_UNBOUND_DEVICE", where, "Declared device absent from bus lines")
        controllers = [d for d in bus.devices if d.role == "controller"]
        targets = [d for d in bus.devices if d.role == "target"]
        if bus.protocol in ("i2c", "spi"):
            if len(controllers) != 1 or not targets or len(controllers) + len(targets) != len(bus.devices):
                self.fail("BUS_CONTROLLER_CONFLICT", where, "Single controller and target(s) required")
        if bus.protocol == "i2c":
            addresses = [d.address for d in targets]
            if any(a is None for a in addresses):
                self.fail("UNKNOWN_BUS_ADDRESS", where, "Target address unknown")
            known = [a for a in addresses if a is not None]
            if any(not 8 <= a <= 0x77 for a in known):
                self.fail("UNSUPPORTED_I2C_ADDRESS", where, "Only ordinary 7-bit addresses supported")
            if len(set(known)) != len(known):
                self.fail("BUS_ADDRESS_CONFLICT", where, "Duplicate I2C target address")
            if len(bus.lines) != 2 or any(not any(isinstance(p, DigitalPort) and p.drive == "open_drain"
                    for p in nets[line].ports) for line in bus.lines):
                self.fail("I2C_DRIVE_TOPOLOGY", where, "Two open-drain lines required")
            for line in bus.lines:
                for d in bus.devices:
                    if not any(isinstance(p, DigitalPort) and p.pin.ref == d.ref and
                               (p.drive == "input" or (p.drive == "open_drain" and p.receives is True))
                               for p in nets[line].ports):
                        self.fail("I2C_DEVICE_UNBOUND", where, f"{d.ref} lacks a receiving endpoint on {line}")
            if bus.topology not in ("point_to_point", "multi_drop"):
                self.fail("BUS_TOPOLOGY", where, "Unsupported I2C topology")
        elif bus.protocol == "spi":
            selects = [d.chip_select for d in targets]
            if (any(cs is None or cs not in bus.lines for cs in selects)
                    or len(set(selects)) != len(selects)):
                self.fail("BUS_CHIP_SELECT_CONFLICT", where, "Unique bound chip selects required")
            for target in targets:
                if target.chip_select in nets and not any(
                        p.pin.ref == target.ref for p in nets[target.chip_select].ports):
                    self.fail("BUS_CHIP_SELECT_UNBOUND", where, "Target absent from its chip select")
            if bus.topology not in ("point_to_point", "multi_drop"):
                self.fail("BUS_TOPOLOGY", where, "Unsupported SPI topology")
        elif bus.protocol == "uart":
            if bus.topology != "point_to_point" or len(bus.devices) != 2:
                self.fail("BUS_TOPOLOGY", where, "Only two-endpoint UART supported")
        elif bus.protocol in ("can", "rs485"):
            if (bus.topology not in ("linear", "point_to_point") or len(bus.lines) != 2
                    or len(bus.devices) < 2):
                self.fail("BUS_TOPOLOGY", where, "Expected two-wire linear bus")
            if bus.terminators is None or len(bus.terminators) != 2:
                self.fail("BUS_TERMINATION", where, "Exactly two reviewed end terminations required")
            elif any(not all(t in {p.pin.ref for p in nets[line].ports}
                              for line in bus.lines) for t in bus.terminators):
                self.fail("BUS_TERMINATION_UNBOUND", where, "Terminator absent from a bus line")
            self.fits(self.interval(bus.termination_ohm, "ohm", where + ".actual_termination",
                                    nonnegative=True),
                      self.interval(bus.required_termination_ohm, "ohm", where + ".required_termination",
                                    nonnegative=True), where, "BUS_TERMINATION_VALUE")
        else:
            self.fail("UNSUPPORTED_BUS", where, "No checker for this protocol")

    def run(self) -> ElectricalReport:
        c = self.contract
        if c.netlist_digest != self.native.digest:
            self.fail("STALE_NATIVE_NETLIST", c.name, "Native netlist differs from contract revision")
        for net in c.nets:
            self.reviewed(net, net.evidence, net.name)
            expected = {(p.pin.ref, p.pin.pin) for p in net.ports}
            actual = set(self.native_nets.get(net.name, ()))
            if expected != actual:
                self.fail("NET_MEMBERSHIP_MISMATCH", net.name,
                          f"Missing {sorted(expected - actual)}; unexpected {sorted(actual - expected)}")
            for p in net.ports:
                if not p.evidence:
                    self.fail("MISSING_EVIDENCE", net.name + "/" + p.name, "No endpoint provenance")
            if isinstance(net.ports[0], PowerPort):
                self.power(net, [p for p in net.ports if isinstance(p, PowerPort)])
            elif isinstance(net.ports[0], DigitalPort):
                self.digital(net, [p for p in net.ports if isinstance(p, DigitalPort)])
            else:
                self.analog(net, [p for p in net.ports if isinstance(p, AnalogPort)])
        for bus in c.buses:
            self.bus(bus)
        names = {n.name for n in c.nets}
        for d in c.differential:
            where = "differential/" + d.name
            self.reviewed(d, d.evidence, where)
            if not {d.positive, d.negative} <= names:
                self.fail("DIFFERENTIAL_NET_MISSING", where, "Pair nets not contracted")
            self.fits(self.interval(d.actual_impedance, "ohm", where + ".actual", nonnegative=True),
                      self.interval(d.required_impedance, "ohm", where + ".required", nonnegative=True),
                      where, "DIFFERENTIAL_IMPEDANCE")
            self.le(self.val(d.actual_skew, "s", "max", where + ".actual_skew", nonnegative=True),
                    self.val(d.max_skew, "s", "max", where + ".max_skew", nonnegative=True),
                    where, "DIFFERENTIAL_SKEW")
            if not d.actual_layers or not d.allowed_layers:
                self.fail("UNKNOWN_DIFFERENTIAL_LAYERS", where, "Layer constraint or observation missing")
            elif not set(d.actual_layers) <= set(d.allowed_layers):
                self.fail("DIFFERENTIAL_LAYERS", where, "Routing layer not allowed")
        for e in c.envelopes:
            where = e.kind + "/" + e.name
            self.reviewed(e, e.evidence, where)
            self.fits(self.interval(e.actual, e.unit, where + ".actual"),
                      self.interval(e.required, e.unit, where + ".required"),
                      where, "PHYSICAL_ENVELOPE")
        return ElectricalReport(contract_digest=c.digest(), native_digest=self.native.digest,
                                review_digest=self.review.digest() if self.review else None,
                                findings=tuple(self.findings))


def check_electrical(contract: ElectricalContract, native: Netlist,
                     review: ElectricalReview | None = None) -> ElectricalReport:
    """Checks only the declared scenario and contracted nets, never whole-design approval."""
    return _Check(contract, native, review).run()


def port_notes(contract: ElectricalContract) -> str:
    """Deterministic plain text annotation; no native mutation and no implied approval."""
    lines = [f"{contract.name} [{contract.phase}]", "Conditions: " + "; ".join(contract.conditions),
             "Contract " + contract.digest()[:12] + " (declared; verify independently)"]
    for net in contract.nets:
        lines.append(net.name)
        for p in net.ports:
            fields = p.model_dump()
            summary = []
            for name, value in fields.items():
                if name in ("schema_version", "kind", "name", "pin", "evidence"):
                    continue
                original = getattr(p, name)
                if isinstance(original, Rated):
                    text = "UNKNOWN" if original.value is None else f"{original.qualifier} {original.value} {original.unit}"
                elif isinstance(original, Interval):
                    bounds = [f"{v.value} {v.unit}" if v.value is not None else "UNKNOWN"
                              for v in (original.minimum, original.maximum)]
                    text = " to ".join(bounds)
                else:
                    text = "UNKNOWN" if value is None else str(value)
                summary.append(name + "=" + text)
            lines.append(f"  {p.name} ({p.pin.ref}.{p.pin.pin}) " + "; ".join(summary))
    return "\n".join(lines) + "\n"


def scheduler_checker(native_ref: ArtifactRef, review_ref: ArtifactRef) -> Checker:
    """Bind authoritative KiCad XML and trusted review to immutable task inputs.

    Trusted host selects both references; never accept a review or native export
    proposed by the agent as an independent input.
    """
    def checked(spec: TaskSpec, result: TaskResult, data: Mapping[UUID, bytes],
                inputs: ArtifactSet) -> CheckResult:
        try:
            if native_ref == review_ref or native_ref not in spec.inputs.artifacts or review_ref not in spec.inputs.artifacts:
                raise ValueError("Native export and review must be distinct trusted task inputs")
            if result.proposal is None or result.proposal.schema_name != SCHEMA:
                raise ValueError("Expected electrical contract proposal")
            payload = result.proposal.payload
            if payload in spec.inputs.artifacts:
                raise ValueError("Expected separate proposed contract")
            for ref in (native_ref, review_ref, payload):
                if ref not in inputs.artifacts or sha256(data[ref.artifact_id]) != ref.sha256:
                    raise ValueError("Input artifact mismatch")
            contract = load_record(ElectricalContract, data[payload.artifact_id])
            review = load_record(ElectricalReview, data[review_ref.artifact_id])
            with tempfile.TemporaryDirectory(prefix="cc-contract-") as temp:
                path = Path(temp) / "netlist.xml"
                path.write_bytes(data[native_ref.artifact_id])
                native = read_netlist(path)
            return check_electrical(contract, native, review).check_result(inputs)
        except (ValueError, KeyError, OSError, SyntaxError) as exc:
            return CheckResult(check_id=CHECK_ID, implementation_version=CHECK_VERSION,
                               inputs=inputs, status="execution_failed", detail=str(exc))
    return checked
