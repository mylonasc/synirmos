"""Named, directional Horn declarations; only equivalences have a simple RDF form."""

from typing import Literal, Self

from pydantic import Field, model_validator

from ...core.contracts import NonBlank
from ...core.models import FrozenModel


class ClassGroup(FrozenModel):
    operator: Literal["intersection", "union"]
    members: tuple[str, ...] = Field(min_length=2, max_length=64)

    @model_validator(mode="after")
    def distinct(self) -> Self:
        if len(set(self.members)) != len(self.members):
            raise ValueError("group members must be distinct")
        return self


class Restriction(FrozenModel):
    kind: Literal["only", "has_value", "has_self", "from_value", "from_self"]
    property_id: str
    filler_class: str | None = None
    value: NonBlank | None = None

    @model_validator(mode="after")
    def arguments(self) -> Self:
        if (self.kind == "only") != (self.filler_class is not None):
            raise ValueError("only requires a filler class; other restrictions forbid it")
        if (self.kind in ("has_value", "from_value")) != (self.value is not None):
            raise ValueError("exactly the value restrictions require a named value")
        if self.value is not None and (
            self.value.startswith("_:")
            or ":" not in self.value
            or any(c.isspace() for c in self.value)
        ):
            raise ValueError("value must be a qualified named individual")
        return self


class ClassHorn(FrozenModel):
    equivalent_to: tuple[str, ...] = ()
    implied_by: tuple[ClassGroup, ...] = ()
    restrictions: tuple[Restriction, ...] = ()

    @model_validator(mode="after")
    def declarations(self) -> Self:
        if not (self.equivalent_to or self.implied_by or self.restrictions):
            raise ValueError("empty named class declaration")
        return self

    def class_refs(self) -> set[str]:
        refs = set(self.equivalent_to)
        refs.update(member for group in self.implied_by for member in group.members)
        refs.update(r.filler_class for r in self.restrictions if r.filler_class is not None)
        return refs


class PropertyHorn(FrozenModel):
    equivalent_to: tuple[str, ...] = ()
    reflexive_on: tuple[str, ...] = ()

    @model_validator(mode="after")
    def declarations(self) -> Self:
        if not (self.equivalent_to or self.reflexive_on):
            raise ValueError("empty named property declaration")
        return self
