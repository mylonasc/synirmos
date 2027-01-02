"""Small versioned value primitives for the document-first contracts.

No runtime resources or implementation packages belong here. These contracts
are additive: legacy repository IDs and envelopes retain their existing rules.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from functools import cached_property
from typing import Annotated, Any, Literal, Self

from pydantic import ConfigDict, JsonValue, StringConstraints, TypeAdapter, field_validator

from .ids import stable_id
from .primitives import FrozenModel

NonBlank = Annotated[str, StringConstraints(min_length=1, pattern=r"\S")]
SHA256 = Annotated[str, StringConstraints(pattern=r"^sha256:[0-9a-f]{64}$")]
_JSON_VALUE = TypeAdapter(JsonValue)
_STRICT_JSON_SCALARS = frozenset((type(None), bool, int, str))


def _is_strict_json(value: object, depth: int = 0) -> bool:
    """Fast exact-type check matching ``TypeAdapter(JsonValue).validate_python(..., strict=True)``."""
    value_type = type(value)
    if value_type in _STRICT_JSON_SCALARS:
        return True
    if value_type is float:
        return math.isfinite(value)
    if depth >= 64:
        return False
    next_depth = depth + 1
    if value_type is list:
        for item in value:
            if not _is_strict_json(item, next_depth):
                return False
        return True
    if value_type is dict:
        for key, item in value.items():
            if type(key) is not str or not _is_strict_json(item, next_depth):
                return False
        return True
    return False


class ContractModel(FrozenModel):
    """Versioned, extra-forbidding values; containers use immutable tuples."""

    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True)
    schema_version: Literal[1] = 1

    @field_validator("schema_version", mode="before")
    @classmethod
    def integer_version(cls, value: object) -> object:
        if type(value) is not int:
            raise ValueError("schema_version must be an integer version, not a coerced value")
        return value

    def model_copy(self, *, update: Mapping[str, Any] | None = None, deep: bool = False) -> Self:
        copied = super().model_copy(update=update, deep=deep)
        if update:
            fields = type(self).model_fields
            for key in tuple(copied.__dict__):
                if key not in fields:
                    copied.__dict__.pop(key, None)
        return copied


def content_digest(content: bytes) -> str:
    return "sha256:" + hashlib.sha256(content).hexdigest()


def json_fingerprint(value: JsonValue) -> str:
    """Canonical JSON identity; NaN/infinity and non-JSON values fail explicitly."""

    return content_digest(canonical_json(value).encode("utf-8"))


def canonical_json(value: JsonValue) -> str:
    """A detached JSON representation, without key/type coercion."""

    if _is_strict_json(value):
        return json.dumps(
            value, sort_keys=True, ensure_ascii=True, allow_nan=False, separators=(",", ":")
        )
    validated = _JSON_VALUE.validate_python(value, strict=True)
    return json.dumps(
        validated, sort_keys=True, ensure_ascii=True, allow_nan=False, separators=(",", ":")
    )


def contract_id(kind: str, *parts: str) -> str:
    """Versioned framed identity, independent of incidental run/collection IDs."""

    if not parts or any(not isinstance(part, str) or not part.strip() for part in parts):
        raise ValueError("identity parts must be nonblank strings")
    return stable_id(kind, "synirmos-contracts-v1", *parts, size=64)


class SourceKey(ContractModel):
    """Caller-qualified source instance plus opaque, case-sensitive native key.

    Instances must be stable, credential-free identities, not display names.
    Key text is preserved exactly; transport-specific normalization is not core
    policy. The same key can qualify documents or collections without aliasing.
    """

    source_instance: NonBlank
    native_key: NonBlank

    def identifier(self, kind: str) -> str:
        return contract_id(kind, self.source_instance, self.native_key)


class ArtifactSpec(ContractModel):
    """Exact implementation/config identity; the caller retains its config manifest."""

    implementation: NonBlank
    implementation_version: NonBlank
    config_fingerprint: SHA256

    @cached_property
    def fingerprint(self) -> str:
        return json_fingerprint(self.model_dump(mode="json"))
