"""Metadata-driven strategy fields, defaults and defensive config coercion.

The browser renders these descriptors; the server validates the same descriptors
so an unknown strategy/config cannot silently reach an adapter. Keeping one
source of truth means adding a strategy does not require a bespoke form.
"""

from __future__ import annotations

from typing import Any, Literal

FieldType = Literal["text", "textarea", "number", "slider", "boolean", "select"]

MISSING = object()


def field(
    key: str,
    label: str,
    type: FieldType,
    default: Any,
    *,
    help: str = "",
    min: float | None = None,
    max: float | None = None,
    step: float | None = None,
    integer: bool = False,
    options: list[dict[str, str]] | None = None,
    options_source: str | None = None,
    placeholder: str | None = None,
    visible_when: dict[str, Any] | None = None,
    advanced: bool = False,
) -> dict[str, Any]:
    """Build one serialisable form field descriptor."""

    descriptor: dict[str, Any] = {
        "key": key,
        "label": label,
        "type": type,
        "default": default,
        "advanced": advanced,
    }
    if help:
        descriptor["help"] = help
    if min is not None:
        descriptor["min"] = min
    if max is not None:
        descriptor["max"] = max
    if step is not None:
        descriptor["step"] = step
    if integer:
        descriptor["integer"] = True
    if options is not None:
        descriptor["options"] = options
    if options_source is not None:
        descriptor["options_source"] = options_source
    if placeholder is not None:
        descriptor["placeholder"] = placeholder
    if visible_when is not None:
        descriptor["visible_when"] = visible_when
    return descriptor


def _option_list(options: list[dict[str, str]]) -> list[str]:
    return [str(item["value"]) for item in options]


def _as_bool(key: str, value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.lower() in {"true", "false"}:
        return value.lower() == "true"
    raise ValueError(f"{key} must be a boolean")


def _as_number(spec: dict[str, Any], value: Any) -> float | int:
    key = spec["key"]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        if isinstance(value, str):
            try:
                value = float(value)
            except ValueError as exc:
                raise ValueError(f"{key} must be numeric") from exc
        else:
            raise ValueError(f"{key} must be numeric")
    minimum = spec.get("min")
    maximum = spec.get("max")
    if minimum is not None and value < minimum:
        raise ValueError(f"{key} must be >= {minimum}")
    if maximum is not None and value > maximum:
        raise ValueError(f"{key} must be <= {maximum}")
    return int(value) if spec.get("integer") else float(value)


def normalize_config(
    fields: list[dict[str, Any]], supplied: dict[str, Any] | None
) -> tuple[dict[str, Any], list[str]]:
    """Merge defaults with supplied values; reject malformed values explicitly."""

    supplied = supplied or {}
    if not isinstance(supplied, dict):
        raise ValueError("strategy configuration must be an object")
    known = {spec["key"] for spec in fields}
    ignored = sorted(set(supplied) - known)
    result: dict[str, Any] = {}
    for spec in fields:
        key = spec["key"]
        value = supplied.get(key, MISSING)
        if value is MISSING:
            result[key] = spec["default"]
            continue
        kind = spec["type"]
        if kind == "boolean":
            result[key] = _as_bool(key, value)
        elif kind in {"number", "slider"}:
            result[key] = _as_number(spec, value)
        elif kind == "select":
            text = str(value).strip()
            options = _option_list(spec.get("options", []))
            if not text:
                raise ValueError(f"{key} must not be blank")
            # Options populated at runtime (for example installed Ollama models)
            # are free text here; the adapter re-validates against the live list.
            if options and text not in options and not spec.get("options_source"):
                raise ValueError(f"{key} must be one of {options}")
            result[key] = text
        elif kind in {"text", "textarea"}:
            text = str(value)
            if kind == "text" and "\n" in text:
                text = text.strip()
            result[key] = text
        else:  # pragma: no cover - descriptors are internal constants
            raise ValueError(f"unsupported field type {kind!r}")
    warnings = [f"ignored unknown configuration key {key!r}" for key in ignored]
    return result, warnings
