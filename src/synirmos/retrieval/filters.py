"""Validated metadata filter language with safe LanceDB SQL pushdown and Python matching."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import JsonValue

from ..embeddings.hybrid import MetadataFilter

_FIELD_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_.-]*$")
_OPERATORS: frozenset[str] = frozenset(
    {"$eq", "$ne", "$in", "$nin", "$prefix", "$gte", "$gt", "$lte", "$lt", "$exists"}
)

# Fixed, trusted LanceDB typed columns. User strings are NEVER interpolated as SQL identifiers.
SCALAR_COLUMNS: dict[str, str] = {
    "path": "col_path",
    "date": "col_date",
    "source_kind": "col_source_kind",
    "language": "col_language",
    "author": "col_author",
    "ontology_class": "col_ontology_class",
    "predicate": "col_predicate",
    "source_instance": "col_source_instance",
    "source_id": "col_source_id",
    "target_id": "col_target_id",
}
LIST_COLUMNS: dict[str, str] = {
    "project": "col_project",
    "repository": "col_repository",
    "labels": "col_labels",
}
TYPED_FILTER_FIELDS: frozenset[str] = frozenset(SCALAR_COLUMNS) | frozenset(LIST_COLUMNS)

# Fixed, trusted LanceDB typed columns for standalone TBox (ontology) indexes.
TBOX_SCALAR_COLUMNS: dict[str, str] = {
    "term_kind": "col_term_kind",
    "namespace": "col_namespace",
    "status": "col_status",
    "external_id": "col_external_id",
}
TBOX_LIST_COLUMNS: dict[str, str] = {
    "branch": "col_branch",
    "subset": "col_subset",
}
TBOX_TYPED_FILTER_FIELDS: frozenset[str] = frozenset(TBOX_SCALAR_COLUMNS) | frozenset(
    TBOX_LIST_COLUMNS
)


def _sql_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _check_scalar(value: Any, *, field: str, op: str) -> str | int | float | bool:
    if isinstance(value, bool):
        if op in {"$gte", "$gt", "$lte", "$lt", "$prefix"}:
            raise ValueError(f"Operator {op!r} on {field!r} does not accept boolean values")
        return value
    if isinstance(value, (str, int, float)):
        if op == "$prefix" and not isinstance(value, str):
            raise ValueError(f"Operator '$prefix' on {field!r} requires a string")
        return value
    raise ValueError(f"Unsupported value for {field!r} ({op}): {value!r}")


@dataclass(frozen=True)
class FilterClause:
    field: str
    op: str
    value: Any


@dataclass(frozen=True)
class CompiledFilter:
    """Validated filter plan split into safe LanceDB SQL pushdown and residual callback."""

    clauses: tuple[FilterClause, ...]
    sql_predicate: str | None
    residual_clauses: tuple[FilterClause, ...]

    @property
    def is_empty(self) -> bool:
        return not self.clauses

    def matches(self, metadata: Mapping[str, Any]) -> bool:
        """Evaluate all clauses against a record's metadata mapping."""
        return all(_match_clause(clause, metadata) for clause in self.clauses)

    def residual_callback(self) -> MetadataFilter | None:
        """Return a Python callback ONLY when non-pushable clauses remain."""
        if not self.residual_clauses:
            return None
        clauses = self.residual_clauses

        def _check(metadata: Mapping[str, JsonValue]) -> bool:
            return all(_match_clause(clause, metadata) for clause in clauses)

        return _check


def _normalize_spec(spec: Mapping[str, Any] | None) -> tuple[FilterClause, ...]:
    if not spec:
        return ()
    if not isinstance(spec, Mapping):
        raise TypeError("Filter specification must be a mapping")
    clauses: list[FilterClause] = []
    for field, raw in sorted(spec.items()):
        if not isinstance(field, str) or not _FIELD_RE.fullmatch(field):
            raise ValueError(f"Invalid filter field name: {field!r}")
        if raw is None:
            clauses.append(FilterClause(field, "$exists", False))
        elif isinstance(raw, Mapping):
            if not raw:
                raise ValueError(f"Empty operator mapping for filter field {field!r}")
            for op, val in sorted(raw.items()):
                if not isinstance(op, str) or op not in _OPERATORS:
                    raise ValueError(f"Unsupported filter operator {op!r} on field {field!r}")
                clauses.append(_validate_operator(field, op, val))
        elif isinstance(raw, (list, tuple, set, frozenset)):
            clauses.append(_validate_operator(field, "$in", list(raw)))
        else:
            clauses.append(_validate_operator(field, "$eq", raw))
    return tuple(clauses)


def _validate_operator(field: str, op: str, val: Any) -> FilterClause:
    if op == "$exists":
        if type(val) is not bool:
            raise ValueError(f"Operator '$exists' on {field!r} requires a bool")
        return FilterClause(field, op, val)
    if op in {"$in", "$nin"}:
        if not isinstance(val, Sequence) or isinstance(val, (str, bytes)) or not val:
            raise ValueError(f"Operator {op!r} on {field!r} requires a non-empty sequence")
        items = tuple(_check_scalar(item, field=field, op=op) for item in val)
        return FilterClause(field, op, items)
    checked = _check_scalar(val, field=field, op=op)
    if op == "$prefix" and not checked:
        raise ValueError(f"Operator '$prefix' on {field!r} requires a non-empty string")
    return FilterClause(field, op, checked)


def _push_scalar_clause(col: str, clause: FilterClause) -> str | None:
    op, val = clause.op, clause.value
    if op == "$exists":
        return f"{col} IS NOT NULL" if val else f"{col} IS NULL"
    if op in {"$in", "$nin"}:
        if not all(isinstance(v, str) for v in val):
            return None
        quoted = ", ".join(_sql_quote(v) for v in val)
        return (
            f"{col} IN ({quoted})" if op == "$in" else f"({col} IS NULL OR {col} NOT IN ({quoted}))"
        )
    if not isinstance(val, str):
        return None
    q = _sql_quote(val)
    if op == "$eq":
        return f"{col} = {q}"
    if op == "$ne":
        return f"({col} IS NULL OR {col} != {q})"
    if op == "$prefix":
        return f"left({col}, {len(val)}) = {q}"
    sql_op = {"$gte": ">=", "$gt": ">", "$lte": "<=", "$lt": "<"}[op]
    return f"{col} {sql_op} {q}"


def _push_list_clause(col: str, clause: FilterClause) -> str | None:
    op, val = clause.op, clause.value
    if op == "$exists":
        return f"array_length({col}) > 0" if val else f"array_length({col}) = 0"
    if op == "$eq" and isinstance(val, str):
        return f"array_has({col}, {_sql_quote(val)})"
    if op == "$ne" and isinstance(val, str):
        return f"NOT array_has({col}, {_sql_quote(val)})"
    if op == "$in" and all(isinstance(v, str) for v in val):
        parts = [f"array_has({col}, {_sql_quote(v)})" for v in val]
        return "(" + " OR ".join(parts) + ")"
    if op == "$nin" and all(isinstance(v, str) for v in val):
        parts = [f"NOT array_has({col}, {_sql_quote(v)})" for v in val]
        return "(" + " AND ".join(parts) + ")"
    return None


def _compile_filter_with_columns(
    spec: Mapping[str, Any] | None,
    scalar_columns: Mapping[str, str],
    list_columns: Mapping[str, str],
) -> CompiledFilter:
    clauses = _normalize_spec(spec)
    sql_parts: list[str] = []
    residual: list[FilterClause] = []
    for clause in clauses:
        pushed: str | None = None
        if clause.field in scalar_columns:
            pushed = _push_scalar_clause(scalar_columns[clause.field], clause)
        elif clause.field in list_columns:
            pushed = _push_list_clause(list_columns[clause.field], clause)
        if pushed is not None:
            sql_parts.append(pushed)
        else:
            residual.append(clause)
    return CompiledFilter(
        clauses=clauses,
        sql_predicate=" AND ".join(sql_parts) if sql_parts else None,
        residual_clauses=tuple(residual),
    )


def compile_filter(spec: Mapping[str, Any] | None) -> CompiledFilter:
    """Validate a filter mapping and compile safe SQL pushdown + residual clauses."""
    return _compile_filter_with_columns(spec, SCALAR_COLUMNS, LIST_COLUMNS)


def compile_tbox_filter(spec: Mapping[str, Any] | None) -> CompiledFilter:
    """Validate an ontology (TBox) filter mapping and compile safe SQL pushdown."""
    return _compile_filter_with_columns(spec, TBOX_SCALAR_COLUMNS, TBOX_LIST_COLUMNS)


def combine_sql(*parts: str | None) -> str | None:
    non_empty = [f"({p})" for p in parts if p]
    return " AND ".join(non_empty) if non_empty else None


def combine_callbacks(*callbacks: MetadataFilter | None) -> MetadataFilter | None:
    active = [cb for cb in callbacks if cb is not None]
    if not active:
        return None
    if len(active) == 1:
        return active[0]

    def _combined(metadata: Mapping[str, JsonValue]) -> bool:
        return all(cb(metadata) for cb in active)

    return _combined


def _values_for(field: str, metadata: Mapping[str, Any]) -> list[Any]:
    raw = metadata.get(field)
    if raw is None:
        return []
    if isinstance(raw, (list, tuple, set, frozenset)):
        return [item for item in raw if item is not None]
    return [raw]


def _compare_order(candidate: Any, target: Any, op: str) -> bool:
    if isinstance(candidate, bool) or isinstance(target, bool):
        return False
    if type(candidate) is not type(target) and not (
        isinstance(candidate, (int, float)) and isinstance(target, (int, float))
    ):
        return False
    if op == "$gte":
        return candidate >= target
    if op == "$gt":
        return candidate > target
    if op == "$lte":
        return candidate <= target
    return candidate < target


def _match_clause(clause: FilterClause, metadata: Mapping[str, Any]) -> bool:
    values = _values_for(clause.field, metadata)
    op, target = clause.op, clause.value
    if op == "$exists":
        return bool(values) if target else not values
    if op == "$eq":
        return any(v == target and type(v) is type(target) for v in values)
    if op == "$ne":
        return not any(v == target and type(v) is type(target) for v in values)
    if op == "$in":
        return any(any(v == item and type(v) is type(item) for item in target) for v in values)
    if op == "$nin":
        return not any(any(v == item and type(v) is type(item) for item in target) for v in values)
    if op == "$prefix":
        return any(isinstance(v, str) and v.startswith(target) for v in values)
    return any(_compare_order(v, target, op) for v in values)


def _extract_columns(
    metadata: Mapping[str, Any],
    scalar_columns: Mapping[str, str],
    list_columns: Mapping[str, str],
) -> dict[str, Any]:
    row: dict[str, Any] = {}
    for field, col in scalar_columns.items():
        raw = metadata.get(field)
        if isinstance(raw, str) and raw:
            row[col] = raw
        elif isinstance(raw, (list, tuple)) and len(raw) == 1 and isinstance(raw[0], str):
            row[col] = raw[0]
        else:
            row[col] = None
    for field, col in list_columns.items():
        raw = metadata.get(field)
        if isinstance(raw, str) and raw:
            row[col] = [raw]
        elif isinstance(raw, (list, tuple, set)):
            row[col] = sorted({item for item in raw if isinstance(item, str) and item})
        else:
            row[col] = []
    return row


def extract_typed_columns(metadata: Mapping[str, Any]) -> dict[str, Any]:
    """Extract normalized LanceDB typed column values from an ABox IndexItem's metadata."""
    return _extract_columns(metadata, SCALAR_COLUMNS, LIST_COLUMNS)


def extract_tbox_typed_columns(metadata: Mapping[str, Any]) -> dict[str, Any]:
    """Extract normalized LanceDB typed column values from a TBox IndexItem's metadata."""
    return _extract_columns(metadata, TBOX_SCALAR_COLUMNS, TBOX_LIST_COLUMNS)
