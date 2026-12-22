"""Named, persistent extractor configurations with copy/edit/reset semantics.

The Studio tab extracts with whatever strategy state is on screen; this module
gives users durable, shareable presets instead. Built-ins are seeded from the
strategy registry defaults (CPU where a device choice exists) and can be
edited (marked ``edited``) and reset, but never deleted; user copies are full
CRUD. Configurations are validated through the same field descriptors the
browser renders, so a saved config can never carry a value the adapters would
reject.

The test endpoint answers "does this integrated API actually work?" without a
document: connectivity/model presence for Ollama, and one real probe
extraction through the full neutral validation boundary for the local GLiNER
runtimes. A probe may download a checkpoint on first use; that latency is the
point of the test, not a bug.
"""

from __future__ import annotations

import json
import logging
import secrets
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from synirmos.extraction.gliner import DEFAULT_MODEL_ID
from synirmos.extraction.gliner_relex import DEFAULT_RELEX_MODEL_ID

from . import strategies as strategy_registry
from .config import DATA_DIR, OLLAMA_DEFAULT_BASE_URL
from .documents import create_document
from .models import ClassSpec, PredicateSpec, RunConfig
from .pipeline import run_pipeline

logger = logging.getLogger("kg_studio")

CONFIGS_FILENAME = "extractor_configs.json"


class ExtractorConfigNotFound(KeyError):
    pass


class ProtectedConfig(ValueError):
    """A built-in preset cannot be deleted, only edited or reset."""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def seed_configs() -> list[dict[str, Any]]:
    """Built-in presets. Ids are stable so user stores merge new seeds in."""

    return [
        {
            "id": "builtin-heuristic",
            "name": "Lexical baseline",
            "strategy": "heuristic",
            "config": {},
        },
        {
            "id": "builtin-gliner-small-cpu",
            "name": "GLiNER2.5 small (CPU)",
            "strategy": "gliner",
            "config": {
                "model_id": "fastino/gliner2.5-small-v1",
                "threshold": 0.3,
                "device": "cpu",
            },
        },
        {
            "id": "builtin-gliner-multi-cpu",
            "name": "GLiNER2.5 multilingual (CPU)",
            "strategy": "gliner",
            "config": {
                "model_id": DEFAULT_MODEL_ID,
                "threshold": 0.3,
                "device": "cpu",
            },
        },
        {
            "id": "builtin-gliner-relex-cpu",
            "name": "GLiNER-Relex base (CPU)",
            "strategy": "gliner-relex",
            "config": {
                "model_id": DEFAULT_RELEX_MODEL_ID,
                "threshold": 0.3,
                "relation_threshold": 0.5,
                "entity_min_confidence": 0.4,
                "device": "cpu",
            },
        },
        {
            "id": "builtin-ollama-chat",
            "name": "Ollama chat LLM",
            "strategy": "ollama",
            "config": {"base_url": OLLAMA_DEFAULT_BASE_URL},
        },
    ]


class ExtractorConfigStore:
    """JSON-persisted presets behind a lock; last writer wins."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path if path is not None else DATA_DIR / CONFIGS_FILENAME
        self._lock = threading.Lock()
        self._records: dict[str, dict[str, Any]] | None = None
        self._seeds = {item["id"]: item for item in seed_configs()}

    # -- persistence --------------------------------------------------------

    def _load(self) -> dict[str, dict[str, Any]]:
        if self._records is not None:
            return self._records
        records: dict[str, dict[str, Any]] = {}
        if self._path.is_file():
            try:
                payload = json.loads(self._path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                logger.warning("ignoring unreadable extractor configs: %s", exc)
                payload = {}
            for item in payload.get("configs", []):
                if isinstance(item, dict) and item.get("id"):
                    records[str(item["id"])] = item
        for config_id, seed in self._seeds.items():
            if config_id not in records:
                records[config_id] = self._new_record(
                    name=seed["name"],
                    strategy=seed["strategy"],
                    config=seed["config"],
                    builtin=True,
                    config_id=config_id,
                )
        self._records = records
        return records

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"configs": list(self._load().values())}
        self._path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    # -- validation ---------------------------------------------------------

    def _validate(self, strategy: str, config: dict[str, Any]) -> dict[str, Any]:
        if strategy not in strategy_registry.ner_ids():
            raise ValueError(f"unknown extraction strategy {strategy!r}")
        normalized, _warnings = strategy_registry.normalize_ner_config(strategy, config)
        return normalized

    def _new_record(
        self,
        *,
        name: str,
        strategy: str,
        config: dict[str, Any],
        builtin: bool,
        config_id: str | None = None,
    ) -> dict[str, Any]:
        name = str(name).strip()
        if not name or len(name) > 120:
            raise ValueError("configuration name must be between 1 and 120 characters")
        return {
            "id": config_id or f"cfg-{secrets.token_hex(4)}",
            "name": name,
            "strategy": strategy,
            "config": self._validate(strategy, config),
            "builtin": builtin,
            "edited": False,
            "created_at": _now(),
            "updated_at": _now(),
        }

    # -- queries and mutations -----------------------------------------------

    def list_configs(self) -> list[dict[str, Any]]:
        with self._lock:
            records = list(self._load().values())
        records.sort(key=lambda item: (not item.get("builtin"), str(item.get("name"))))
        return [dict(item) for item in records]

    def get(self, config_id: str) -> dict[str, Any]:
        with self._lock:
            record = self._load().get(config_id)
        if record is None:
            raise ExtractorConfigNotFound(config_id)
        return dict(record)

    def create(self, *, name: str, strategy: str, config: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            record = self._new_record(name=name, strategy=strategy, config=config, builtin=False)
            self._load()[record["id"]] = record
            self._save()
        return dict(record)

    def update(
        self,
        config_id: str,
        *,
        name: str | None = None,
        strategy: str | None = None,
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            record = self._load().get(config_id)
            if record is None:
                raise ExtractorConfigNotFound(config_id)
            next_strategy = strategy or record["strategy"]
            next_config = config if config is not None else record["config"]
            updated = self._new_record(
                name=name if name is not None else record["name"],
                strategy=next_strategy,
                config=next_config,
                builtin=bool(record.get("builtin")),
                config_id=config_id,
            )
            updated["created_at"] = record.get("created_at", updated["created_at"])
            updated["edited"] = bool(record.get("edited")) or bool(record.get("builtin"))
            self._load()[config_id] = updated
            self._save()
        return dict(updated)

    def delete(self, config_id: str) -> None:
        with self._lock:
            record = self._load().get(config_id)
            if record is None:
                raise ExtractorConfigNotFound(config_id)
            if record.get("builtin"):
                raise ProtectedConfig("built-in presets can be edited or reset, not deleted")
            del self._load()[config_id]
            self._save()

    def reset(self, config_id: str) -> dict[str, Any]:
        with self._lock:
            record = self._load().get(config_id)
            if record is None:
                raise ExtractorConfigNotFound(config_id)
            seed = self._seeds.get(config_id)
            if seed is None or not record.get("builtin"):
                raise ProtectedConfig("only built-in presets can be reset")
            restored = self._new_record(
                name=seed["name"],
                strategy=seed["strategy"],
                config=seed["config"],
                builtin=True,
                config_id=config_id,
            )
            restored["created_at"] = record.get("created_at", restored["created_at"])
            self._load()[config_id] = restored
            self._save()
        return dict(restored)


# -- connection/runtime probes ----------------------------------------------

PROBE_TEXT = (
    "Ada Lovelace works for Acme Analytics in London. "
    "Acme Analytics opened a research office in Berlin in 2019. "
    "Bob Smith leads the Atlas project at Acme Analytics."
)

_PROBE_CLASSES = [
    ClassSpec(id="onto:person", name="Person", description="A named natural person."),
    ClassSpec(id="onto:organization", name="Organisation", description="A company or institution."),
    ClassSpec(
        id="onto:location", name="Location", description="A city, country or geographic place."
    ),
    ClassSpec(
        id="onto:product", name="Product", description="A product, project or named artefact."
    ),
]

_PROBE_PREDICATES = [
    PredicateSpec(
        id="onto:works_for",
        name="works for",
        description="The person is employed by the organisation.",
        subject_classes=["onto:person"],
        object_classes=["onto:organization"],
    ),
    PredicateSpec(
        id="onto:located_in",
        name="located in",
        description="The organisation has an office or base in the place.",
        subject_classes=["onto:organization"],
        object_classes=["onto:location"],
    ),
]


def _probe_extraction(record: dict[str, Any]) -> dict[str, Any]:
    """Run one real extraction through the full validation boundary."""

    document = create_document(PROBE_TEXT, title="Extractor test probe", media_type="text/plain")
    config = RunConfig(
        ner_strategy=str(record["strategy"]),
        ner_config=dict(record["config"]),
        resolution_strategy="none",
        classes=[item.model_copy() for item in _PROBE_CLASSES],
        predicates=[item.model_copy() for item in _PROBE_PREDICATES],
    )
    result = run_pipeline(document, config, run_id=f"probe-{secrets.token_hex(4)}")
    chunk_reports = result["diagnostics"]["chunk_reports"]
    backend_calls = sum(
        int((report.get("diagnostics") or {}).get("backend_calls") or 0) for report in chunk_reports
    )
    abstained = [
        (report.get("diagnostics") or {})
        for report in chunk_reports
        if (report.get("diagnostics") or {}).get("abstained")
    ]
    probe = {
        "chunks": result["diagnostics"]["chunk_count"],
        "entities": len(result["extraction_entities"]),
        "relations": len(result["relations"]),
        "backend_calls": backend_calls,
        "duration_ms": result["diagnostics"]["duration_ms"],
        "warnings": list(result["warnings"])[:8],
    }
    model_backed = str(record["strategy"]) not in ("heuristic",)
    ok = bool(probe["backend_calls"]) if model_backed else True
    detail = (
        f"{probe['entities']} entities / {probe['relations']} relations over "
        f"{probe['chunks']} chunk(s) in {probe['duration_ms']} ms"
    )
    if abstained:
        reason = next((item.get("reason") for item in abstained if item.get("reason")), "abstained")
        detail = f"the model abstained: {reason}"
    return {"name": "probe extraction", "ok": ok, "detail": detail, "probe": probe}


def probe(record: dict[str, Any]) -> dict[str, Any]:
    """Answer 'can this configuration actually run here?' with concrete checks."""

    strategy = str(record["strategy"])
    checks: list[dict[str, Any]] = []
    models: list[str] = []
    error: str | None = None

    if strategy == "ollama":
        from .strategies.ollama import list_models

        base_url = str(record["config"].get("base_url") or OLLAMA_DEFAULT_BASE_URL)
        models, list_error = list_models(base_url, timeout=4.0)
        checks.append(
            {
                "name": "Ollama API reachable",
                "ok": list_error is None,
                "detail": list_error or f"{base_url} answered with {len(models)} model(s)",
            }
        )
        wanted = str(record["config"].get("model") or "")
        if list_error is None and wanted:
            checks.append(
                {
                    "name": f"model {wanted!r} installed",
                    "ok": wanted in models,
                    "detail": "found" if wanted in models else "not installed; pull it first",
                }
            )
        ok = all(item["ok"] for item in checks)
        return {"ok": ok, "strategy": strategy, "checks": checks, "models": models}

    if strategy in ("gliner", "gliner-relex"):
        module = (
            strategy_registry.__dict__.get("gliner")
            if strategy == "gliner"
            else strategy_registry.__dict__.get("gliner_relex")
        )
        installed = bool(module and module.available())
        checks.append(
            {
                "name": "backend package installed",
                "ok": installed,
                "detail": (
                    "importable in this environment"
                    if installed
                    else f"missing; run: {module.INSTALL_HINT if module else 'install the extra'}"
                ),
            }
        )
        if not installed:
            return {"ok": False, "strategy": strategy, "checks": checks}
        try:
            checks.append(_probe_extraction(record))
        except Exception as exc:  # checkpoint download/load failures surface here
            logger.warning("extractor probe failed for %s: %s", record.get("id"), exc)
            error = str(exc)
            checks.append({"name": "probe extraction", "ok": False, "detail": error})
        ok = all(item["ok"] for item in checks)
        return {"ok": ok, "strategy": strategy, "checks": checks, "error": error}

    # The lexical baseline has no external dependency; still run the probe so
    # the user sees real counts through the same boundary.
    checks.append({"name": "no external dependency", "ok": True, "detail": "pure lexical"})
    try:
        checks.append(_probe_extraction(record))
    except Exception as exc:  # pragma: no cover - defensive
        error = str(exc)
        checks.append({"name": "probe extraction", "ok": False, "detail": error})
    return {"ok": all(item["ok"] for item in checks), "strategy": strategy, "checks": checks}


__all__ = [
    "ExtractorConfigNotFound",
    "ExtractorConfigStore",
    "ProtectedConfig",
    "probe",
    "seed_configs",
]
