"""Small unit-bearing primitive; electrical dimensions and conversions belong to #12."""
from decimal import Decimal
from typing import Literal

from pydantic import model_validator

from circuitcity.contracts.base import Record, Text

Unit = Literal["V", "A", "W", "ohm", "F", "H", "s", "Hz", "m", "K", "rad", "1"]


class Quantity(Record):
    value: Decimal | None
    unit: Unit
    qualifier: Literal["min", "typ", "max", "nominal", "measured"]
    source_unit: Text | None = None
    conditions: tuple[Text, ...] = ()
    unknown_reason: Text | None = None

    @model_validator(mode="after")
    def check_unknown(self) -> "Quantity":
        if (self.value is None) != (self.unknown_reason is not None):
            raise ValueError("An unknown quantity requires a reason; a known one must not have one")
        if self.value is not None and not self.value.is_finite():
            raise ValueError("Quantity must be finite")
        return self
