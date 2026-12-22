"""Request/response value objects shared by the HTTP layer and the pipeline."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .config import MAX_CHUNKS, MAX_TEXT_CHARS


class ApiModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ClassSpec(ApiModel):
    """One entity class exposed to proposers and rendered in the studio."""

    id: str = Field(min_length=1, max_length=200)
    name: str = Field(default="", max_length=200)
    color: str = Field(default="#7dd3fc", pattern=r"^#[0-9a-fA-F]{6}$")
    description: str = Field(default="", max_length=500)

    @field_validator("id", "name")
    @classmethod
    def strip_text(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def named(self) -> ClassSpec:
        if not self.id:
            raise ValueError("class id must not be blank")
        if not self.name:
            object.__setattr__(self, "name", local_name(self.id))
        return self


class PredicateSpec(ApiModel):
    """One relation predicate; endpoint class sets are optional constraints."""

    id: str = Field(min_length=1, max_length=200)
    name: str = Field(default="", max_length=200)
    color: str = Field(default="#a78bfa", pattern=r"^#[0-9a-fA-F]{6}$")
    description: str = Field(default="", max_length=500)
    subject_classes: list[str] = Field(default_factory=list)
    object_classes: list[str] = Field(default_factory=list)

    @field_validator("id", "name")
    @classmethod
    def strip_text(cls, value: str) -> str:
        return value.strip()

    @field_validator("subject_classes", "object_classes")
    @classmethod
    def unique_classes(cls, values: list[str]) -> list[str]:
        cleaned = [value.strip() for value in values if value.strip()]
        return list(dict.fromkeys(cleaned))

    @model_validator(mode="after")
    def named(self) -> PredicateSpec:
        if not self.id:
            raise ValueError("predicate id must not be blank")
        if not self.name:
            object.__setattr__(self, "name", local_name(self.id).replace("_", " "))
        return self


class ChunkingConfig(ApiModel):
    chunk_characters: int = Field(default=1200, ge=200, le=20_000)
    overlap_characters: int = Field(default=120, ge=0, le=5_000)
    max_chunks: int = Field(default=60, ge=1, le=MAX_CHUNKS)

    @model_validator(mode="after")
    def overlap_fits(self) -> ChunkingConfig:
        if self.overlap_characters >= self.chunk_characters:
            raise ValueError("overlap must be smaller than chunk size")
        return self


class RunConfig(ApiModel):
    ner_strategy: str = Field(default="heuristic", min_length=1, max_length=80)
    ner_config: dict = Field(default_factory=dict)
    resolution_strategy: str = Field(default="normalized", min_length=1, max_length=80)
    resolution_config: dict = Field(default_factory=dict)
    chunking: ChunkingConfig = Field(default_factory=ChunkingConfig)
    classes: list[ClassSpec] = Field(default_factory=list)
    predicates: list[PredicateSpec] = Field(default_factory=list)
    preset_id: str | None = None

    @field_validator("classes")
    @classmethod
    def unique_classes(cls, values: list[ClassSpec]) -> list[ClassSpec]:
        ids = [item.id for item in values]
        if len(set(ids)) != len(ids):
            raise ValueError("class IDs must be unique")
        return values

    @field_validator("predicates")
    @classmethod
    def unique_predicates(cls, values: list[PredicateSpec]) -> list[PredicateSpec]:
        ids = [item.id for item in values]
        if len(set(ids)) != len(ids):
            raise ValueError("predicate IDs must be unique")
        return values

    @model_validator(mode="after")
    def endpoint_classes_exist(self) -> RunConfig:
        class_ids = {item.id for item in self.classes}
        for predicate in self.predicates:
            unknown = sorted(
                (set(predicate.subject_classes) | set(predicate.object_classes)) - class_ids
            )
            if unknown:
                raise ValueError(f"predicate {predicate.id!r} references unknown classes {unknown}")
        if not self.classes and not self.predicates:
            raise ValueError("at least one class or predicate is required")
        return self


class CreateTextRequest(ApiModel):
    text: str = Field(min_length=1, max_length=MAX_TEXT_CHARS)
    title: str = Field(default="Pasted document", max_length=300)
    media_type: Literal["text/plain", "text/markdown"] = "text/plain"


class AddMentionRequest(ApiModel):
    action: Literal["add_mention"]
    name: str = Field(min_length=1, max_length=500)
    class_id: str = Field(min_length=1, max_length=200)
    start: int = Field(ge=0)
    end: int = Field(ge=1)


class AddRelationRequest(ApiModel):
    action: Literal["add_relation"]
    subject_id: str = Field(min_length=1)
    object_id: str = Field(min_length=1)
    predicate_id: str = Field(min_length=1)
    quote: str | None = Field(default=None, max_length=2000)


class RemoveAnnotationRequest(ApiModel):
    action: Literal["remove_annotation"]
    annotation_id: str = Field(min_length=1)


AnnotationRequest = Annotated[
    AddMentionRequest | AddRelationRequest | RemoveAnnotationRequest,
    Field(discriminator="action"),
]


class CreateRunRequest(ApiModel):
    document_id: str = Field(min_length=1)
    config: RunConfig


class ExtractorConfigCreate(ApiModel):
    name: str = Field(min_length=1, max_length=120)
    strategy: str = Field(min_length=1, max_length=80)
    config: dict = Field(default_factory=dict)


class ExtractorConfigUpdate(ApiModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    strategy: str | None = Field(default=None, min_length=1, max_length=80)
    config: dict | None = None


def local_name(identifier: str) -> str:
    """Last path/namespace/URI segment, preserved for display only."""

    text = identifier.strip()
    for separator in ("#", "/", ":"):
        if separator in text:
            text = text.rsplit(separator, 1)[-1]
    return text or identifier
