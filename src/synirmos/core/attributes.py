"""Transport-independent scalar datatype and attribute admission contracts."""

from datetime import datetime
from typing import Literal, Self

from pydantic import field_validator, model_validator

from .contracts import ContractModel, NonBlank
from .primitives import ensure_utc

DatatypeKind = Literal["string", "integer", "float", "boolean", "datetime"]


class DatatypeProperty(ContractModel):
    kind: DatatypeKind
    enum_values: tuple[NonBlank, ...] = ()
    relation_predicates: tuple[NonBlank, ...] = ()

    @field_validator("enum_values", "relation_predicates")
    @classmethod
    def canonical(cls, values):
        return tuple(sorted(set(values)))

    @model_validator(mode="after")
    def string_enum(self) -> Self:
        if self.enum_values and self.kind != "string":
            raise ValueError("datatype enumeration requires a string range")
        return self

    def check_value(self, value) -> None:
        if self.kind == "datetime":
            if not isinstance(value, str) or "T" not in value:
                raise ValueError(
                    "datetime attribute requires an ISO 8601 timestamp with UTC offset"
                )
            ensure_utc(datetime.fromisoformat(value))
            return
        expected = {"string": str, "integer": int, "float": float, "boolean": bool}[self.kind]
        if type(value) is not expected:
            raise ValueError(f"attribute requires an exact {self.kind} value")
        if self.enum_values and value not in self.enum_values:
            raise ValueError("attribute is outside its enumeration")
