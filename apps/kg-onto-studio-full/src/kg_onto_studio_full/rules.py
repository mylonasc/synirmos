"""Immutable versioned RulePacks and bounded read-time point reasoning.

Publishing a pack writes one approved RulePack artifact to the graph
(``kg.publish_rule_pack``); evaluating borrows a scoped reader and never
writes derived facts. Both actions are explicit (preview → publish pattern).
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from synirmos.core.reasoning import EqualityPolicy, HornRule, PointReasoningLimits, RulePack
from synirmos.core.temporal import ReadPoint
from synirmos.storage.composition import publish_items
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider
from synirmos.storage.mappings.rule_pack import RulePackMapper
from synirmos.storage.point_reasoning import GestaltPointReasoningSession

from .workspace import RUN, Workbench, now, point

KIND = "rulepack"
INFERRED = "inferred:"
PRESETS = Path(__file__).with_name("presets")
# Mirrors examples/drammar_sherlock/pipeline.py: bounded results and frozen bytes.
LIMITS = PointReasoningLimits(max_results=2_000, max_source_bytes=16 * 1024 * 1024)

_PRESET_NOTES = {
    "drammar-narrative-rules-v1": (
        "Drammar BDI/OCC/detective reasoning: hidden antagonism, inheritance motive, "
        "moral dilemma, dramatic irony (7 positive Horn rules)."
    ),
    "drammar-alibi-rules-v1": (
        "Spatio-temporal alibi comparison (2 typed rules). Point evaluation rejects "
        "typed packs; valid-time range evaluation is a deferred #131 follow-up."
    ),
}


def presets() -> list[dict]:
    """Static Horn-rule packs exported verbatim from examples/drammar_sherlock."""

    out = []
    for path in sorted(PRESETS.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        out.append(
            {
                "id": path.stem,
                "version": data["version"],
                "rules": data["rules"],
                "note": _PRESET_NOTES.get(path.stem, ""),
            }
        )
    return out


def list_packs(w: Workbench) -> dict:
    return {"packs": w.rows(KIND), "presets": presets()}


def publish(
    w: Workbench,
    *,
    preset: str | None = None,
    version: str | None = None,
    rules: list[dict] | None = None,
    activation: str | None = None,
) -> dict:
    """Validate against the pinned release, then publish one immutable RulePack."""

    if preset is not None and rules is not None:
        raise ValueError("Choose either a preset pack or hand-authored rules, not both")
    preset_id = preset
    if preset is not None:
        row = next((item for item in presets() if item["id"] == preset), None)
        if row is None:
            raise ValueError(f"Unknown rule preset: {preset}")
        version, raw_rules = row["version"], row["rules"]
    else:
        if not version or not rules:
            raise ValueError("Hand-authored packs need a version and at least one Horn rule")
        raw_rules = rules
    if any(row["version"] == version for row in w.rows(KIND)):
        raise ValueError("Choose a new immutable rule pack version")
    release = w.release(activation, at=point())
    object_properties = {
        item.property_id for item in release.release.properties if item.datatype is None
    }
    parsed = tuple(HornRule.model_validate(rule) for rule in raw_rules)
    used = {atom.predicate for rule in parsed for atom in (rule.head, *rule.body)}
    unknown = sorted(name for name in used - object_properties if not name.startswith(INFERRED))
    if unknown:
        raise ValueError(
            "Rule predicates must be release object properties or reserved "
            f"{INFERRED}* names; unknown: {', '.join(unknown)}"
        )
    pack = RulePack(
        version=version,
        ontology_activation=release.activation_id,
        created_at=now(),
        rules=parsed,
    )
    w.require_capacity(KIND)
    mapper = RulePackMapper()
    publish_items(
        w.store,
        (mapper.project(pack),),
        mapper=mapper,
        run_id=RUN,
        capture_id=pack.fingerprint,
    )
    pack_id = mapper.identifier(pack)
    return w.put(
        KIND,
        pack_id,
        {
            "id": pack_id,
            "version": pack.version,
            "fingerprint": pack.fingerprint,
            "activation": release.activation_id,
            "release_version": release.release.version,
            "created_at": pack.created_at.isoformat(),
            "preset": preset_id,
            "rules": [rule.model_dump(mode="json") for rule in pack.rules],
        },
    )


def evaluate(
    w: Workbench,
    pack_id: str,
    *,
    predicate: str | None = None,
    equality: bool = False,
    pin: str | None = None,
) -> dict:
    """Evaluate the pinned pack at the current or a saved read point; writes nothing."""

    row = w.get(KIND, pack_id)
    if predicate is not None and not predicate.strip():
        predicate = None
    if pin is not None:
        saved = w.get("pin", pin)
        snapshot = saved["scope"]["snapshot"]
        if snapshot["ontology_release"] != row["activation"]:
            raise ValueError("Choose a saved snapshot for this rule pack's ontology release")
        at = ReadPoint.model_validate(snapshot["point"])
        published_at = datetime.fromisoformat(row["created_at"])
        if at.info_horizon < published_at:
            raise ValueError(
                "This rule pack was published after the selected read point; "
                "save a newer snapshot or evaluate the current graph"
            )
        read = w.replay(pin, rule_pack_id=pack_id)
    else:
        read = w.session(row["activation"], rule_pack_id=pack_id)
    with read as (session, release):
        frozen = {source["id"]: source["text"].encode("utf-8") for source in w.rows("source")}
        try:
            result = GestaltPointReasoningSession(
                session.reader,
                GraphOntologyContextProvider(),
                frozen_reads=frozen,
                limits=LIMITS,
            ).evaluate(
                predicate=predicate,
                equality=EqualityPolicy() if equality else None,
            )
        except ValueError as exc:
            if "evaluate_range()" in str(exc):
                raise ValueError(
                    "This pack contains typed rules that need valid-time range "
                    "evaluation, which this pane does not expose yet"
                ) from exc
            raise
    report = result.model_dump(mode="json")
    report["complete"] = result.complete
    report["uncited"] = sum(
        1 for item in report["inferred"] if all(not leaf["citations"] for leaf in item["leaves"])
    )
    return {"pack": row, "release": release.release.version, **report}
