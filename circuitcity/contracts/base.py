"""Common validation and deterministic wire encoding for contract records."""
import hashlib
import json
from pathlib import PurePosixPath
from typing import Annotated, Literal, TypeVar

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Count = Annotated[int, Field(strict=True, ge=0)]
PositiveCount = Annotated[int, Field(strict=True, gt=0)]


def validate_path(value: str) -> str:
    path = PurePosixPath(value)
    if (not value or path.is_absolute() or path.as_posix() != value
            or any(p in (".", "..", ".git", ".state") for p in path.parts)
            or value == "." or "\\" in value or "\0" in value
            or any(c in value for c in "*?[]")):
        raise ValueError("Expected a normalized relative POSIX file path")
    return value


RelativePath = Annotated[str, AfterValidator(validate_path)]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    schema_version: Literal[1] = 1

    def canonical_bytes(self) -> bytes:
        """CircuitCity v1 canonical JSON, not a cross-language RFC 8785 implementation."""
        return json.dumps(
            self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        ).encode("utf-8")

    def digest(self) -> str:
        return sha256(self.canonical_bytes())


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


R = TypeVar("R", bound=Record)


def load_record(model: type[R], raw: str | bytes) -> R:
    """Strict version dispatch at persisted/wire boundaries; no implicit legacy upgrade."""
    def pairs(items: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in items:
            if key in result:
                raise ValueError(f"Duplicate JSON key: {key}")
            result[key] = value
        return result

    data = json.loads(raw, object_pairs_hook=pairs)
    if not isinstance(data, dict) or type(data.get("schema_version")) is not int:
        raise ValueError("An explicit integer schema_version is required")
    version = data["schema_version"]
    if version != 1:
        raise ValueError(f"Unsupported {model.__name__} schema version {version}")
    # Future versions add explicit, tested per-model migrations here. No guessing.
    return model.model_validate_json(raw, strict=True)
