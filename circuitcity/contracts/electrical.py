"""Scenario-scoped electrical interface sidecars; native KiCad remains authoritative."""
from typing import Annotated, Literal

from pydantic import Field, model_validator

from circuitcity.contracts.artifacts import EvidenceRef
from circuitcity.contracts.base import Digest, Record, Text
from circuitcity.contracts.quantities import Quantity


class Rated(Quantity):
    """A value in SI units; a citation alone is not a trusted review."""
    evidence: tuple[EvidenceRef, ...] = ()


class Interval(Record):
    minimum: Rated
    maximum: Rated

    @model_validator(mode="after")
    def ordered(self) -> "Interval":
        a, b = self.minimum, self.maximum
        if a.unit != b.unit or (a.value is not None and b.value is not None and a.value > b.value):
            raise ValueError("Incompatible or inverted interval")
        return self


class Pin(Record):
    """Derived reference/pin projection of the exact exported native netlist."""
    ref: Text
    pin: Text


class Port(Record):
    name: Text
    pin: Pin
    evidence: tuple[EvidenceRef, ...] = ()


class PowerPort(Port):
    kind: Literal["power"] = "power"
    role: Literal["source", "load"]
    enabled: bool | None
    # True only if the disabled endpoint can tolerate the energized rail
    # without unsafe reverse current or unintended powering.
    safe_when_off: bool | None = None
    voltage: Interval | None = None
    continuous: Rated | None = None
    peak: Rated | None = None
    peak_duration: Rated | None = None
    inrush: Rated | None = None
    ripple: Rated | None = None
    ready_time: Rated | None = None


class DigitalPort(Port):
    kind: Literal["digital"] = "digital"
    drive: Literal["push_pull", "open_drain", "input", "pullup", "high_z"]
    powered: bool | None
    safe_when_off: bool | None = None
    polarity: Literal["active_high", "active_low", "none", "unknown"]
    reset_state: Literal["high", "low", "high_z", "any", "unknown"]
    # Open-drain pins may also receive (e.g. I2C SDA). Explicitly classify.
    receives: bool | None = None
    voltage: Interval | None = None
    absolute: Interval | None = None
    high: Rated | None = None
    low: Rated | None = None
    high_current: Rated | None = None
    low_current: Rated | None = None
    input_voltage: Interval | None = None
    input_high: Rated | None = None
    input_low: Rated | None = None
    input_high_current: Rated | None = None
    input_low_current: Rated | None = None
    max_frequency: Rated | None = None
    rise_time: Rated | None = None


class AnalogPort(Port):
    kind: Literal["analog"] = "analog"
    role: Literal["source", "input"]
    voltage: Interval | None = None
    absolute: Interval | None = None
    impedance: Rated | None = None
    noise: Rated | None = None
    bandwidth: Rated | None = None
    common_mode: Interval | None = None


ElectricalPort = Annotated[PowerPort | DigitalPort | AnalogPort, Field(discriminator="kind")]


class NetContract(Record):
    name: Text
    ports: tuple[ElectricalPort, ...]
    frequency: Rated | None = None
    min_impedance_ratio: Rated | None = None
    evidence: tuple[EvidenceRef, ...] = ()

    @model_validator(mode="after")
    def coherent(self) -> "NetContract":
        if not self.ports or len({p.kind for p in self.ports}) != 1:
            raise ValueError("A net needs at least one port of a single electrical kind")
        if len({p.name for p in self.ports}) != len(self.ports):
            raise ValueError("Duplicate port name")
        if len({(p.pin.ref, p.pin.pin) for p in self.ports}) != len(self.ports):
            raise ValueError("Duplicate native pin binding")
        return self


class BusDevice(Record):
    ref: Text
    role: Literal["controller", "target", "peer"]
    address: Annotated[int, Field(strict=True, ge=0, le=1023)] | None = None
    chip_select: Text | None = None


class BusContract(Record):
    name: Text
    protocol: Literal["i2c", "spi", "uart", "can", "rs485", "other"]
    lines: tuple[Text, ...]
    devices: tuple[BusDevice, ...]
    topology: Literal["point_to_point", "linear", "multi_drop", "unknown"]
    terminators: tuple[Text, ...] | None = None
    termination_ohm: Interval | None = None
    required_termination_ohm: Interval | None = None
    evidence: tuple[EvidenceRef, ...] = ()

    @model_validator(mode="after")
    def coherent(self) -> "BusContract":
        if not self.lines or len(set(self.lines)) != len(self.lines):
            raise ValueError("Bus lines must be nonempty and unique")
        if not self.devices or len({d.ref for d in self.devices}) != len(self.devices):
            raise ValueError("Bus devices must be nonempty and unique")
        if self.terminators is not None and len(set(self.terminators)) != len(self.terminators):
            raise ValueError("Duplicate terminator")
        return self


class DifferentialContract(Record):
    name: Text
    positive: Text
    negative: Text
    required_impedance: Interval | None = None
    actual_impedance: Interval | None = None
    max_skew: Rated | None = None
    actual_skew: Rated | None = None
    allowed_layers: tuple[Text, ...] = ()
    actual_layers: tuple[Text, ...] | None = None
    evidence: tuple[EvidenceRef, ...] = ()

    @model_validator(mode="after")
    def distinct(self) -> "DifferentialContract":
        if self.positive == self.negative:
            raise ValueError("Differential pair must use distinct nets")
        return self


class PhysicalEnvelope(Record):
    name: Text
    kind: Literal["mechanical", "thermal"]
    unit: Literal["m", "rad", "K", "W"]
    required: Interval | None = None
    actual: Interval | None = None
    evidence: tuple[EvidenceRef, ...] = ()

    @model_validator(mode="after")
    def dimension(self) -> "PhysicalEnvelope":
        if (self.kind == "mechanical" and self.unit not in ("m", "rad")
                or self.kind == "thermal" and self.unit not in ("K", "W")):
            raise ValueError("Invalid physical dimension")
        return self


class ElectricalContract(Record):
    name: Text
    phase: Literal["normal", "reset", "power_off"]
    conditions: tuple[Text, ...]
    netlist_digest: Digest
    nets: tuple[NetContract, ...]
    buses: tuple[BusContract, ...] = ()
    differential: tuple[DifferentialContract, ...] = ()
    envelopes: tuple[PhysicalEnvelope, ...] = ()

    @model_validator(mode="after")
    def coherent(self) -> "ElectricalContract":
        if not self.conditions or len(set(self.conditions)) != len(self.conditions):
            raise ValueError("Explicit unique operating conditions required")
        if not self.nets or len({n.name for n in self.nets}) != len(self.nets):
            raise ValueError("Contract must have unique named nets")
        pins = [(p.pin.ref, p.pin.pin) for n in self.nets for p in n.ports]
        if len(set(pins)) != len(pins):
            raise ValueError("Native pin bound to multiple nets")
        for names in (self.buses, self.differential, self.envelopes):
            if len({n.name for n in names}) != len(names):
                raise ValueError("Duplicate constraint name")
        return self


class ElectricalReview(Record):
    """Host-owned review input, never a field of the model's proposed contract.

    Claim digests refer to full NetContract/BusContract/DifferentialContract/
    PhysicalEnvelope records, including every scalar and its evidence.
    """
    contract_digest: Digest
    reviewer: Text
    reviewed_claims: tuple[Digest, ...]

    @model_validator(mode="after")
    def unique(self) -> "ElectricalReview":
        if len(set(self.reviewed_claims)) != len(self.reviewed_claims):
            raise ValueError("Duplicate reviewed claim")
        return self
