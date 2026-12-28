"""Interactive offline HTML workbench for inspecting the Drammar Sherlock KG across time.

Zero direct ``gestaltdb`` imports and zero external CDN dependencies: exports
real pinned snapshots from Synirmos 0.6.1's LMDB store (observed records,
inferred entailments with proof trees, read-time ``EqualityPolicy`` classes,
spatio-temporal ``evaluate_range`` alibis, ``evaluate_epistemic`` dramatic
irony, and verbatim novel byte spans) into one self-contained HTML workbench
modeled after ``apps/kg-studio``.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

from synirmos.core.context import ContextRequest
from synirmos.core.limits import ReadLimits
from synirmos.core.reasoning import EqualityPolicy, PointReasoningLimits

# Ordered reading/information-horizon milestones exposed on the UI timeline scrubber.
# (chapter_number, label, milestone_note, extra_hours)
TIMELINE_MILESTONES: tuple[tuple[int, str, str, int], ...] = (
    (2, "Ch. 2", "Sir Charles's death & gigantic hound footprints", 0),
    (3, "Ch. 3", "Baskerville succession & Rodger Baskerville line", 0),
    (4, "Ch. 4", "London warning letter & Regent St. shadowing (Oct 3)", 0),
    (5, "Ch. 5", "Barrymore telegram alibi at Baskerville Hall", 0),
    (7, "Ch. 7", "Stapleton's sister deception (Watson belief) & Beryl's warning", 0),
    (9, "Ch. 9", "Barrymore's Selden subplot conflicts with Holmes", 0),
    (12, "Ch. 12", "Beryl revealed as Stapleton's wife (pre-portrait revelation)", 0),
    (13, "Ch. 13", "Hugo portrait revelation & reviewed SameAs merge", 12),
    (14, "Ch. 14", "Merripit House ambush shoots the hound & frustrates plot", 0),
    (15, "Ch. 15", "Retrospection: Grimpen Mire kennel & Mexborough Hotel flashback", 0),
)

# Domain predicates shown as inferred graph edges (suppressing verbose rdf:type links on canvas).
_GRAPH_INFERRED_PREDICATES: frozenset[str] = frozenset(
    {
        "onto:precedes",
        "onto:intends_plan",
        "onto:is_intended_by",
        "onto:in_conflict_with",
        "onto:executes_action",
        "onto:opposes_agent",
    }
)


def _byte_to_char_span(raw: bytes, byte_start: int, byte_end: int) -> tuple[int, int]:
    """Convert UTF-8 byte offsets from SourceSpan into exact JS/Python character offsets."""

    char_start = len(raw[:byte_start].decode("utf-8"))
    char_len = len(raw[byte_start:byte_end].decode("utf-8"))
    return char_start, char_start + char_len


def _citation_dict(
    *,
    evidence_id: str,
    quote: str,
    revision_id: str,
    byte_start: int,
    byte_end: int,
    chapter_by_revision: dict[str, int],
    frozen_reads: dict[str, bytes],
) -> dict[str, Any]:
    chapter = chapter_by_revision.get(revision_id)
    raw = frozen_reads.get(revision_id)
    if raw is not None and 0 <= byte_start <= byte_end <= len(raw):
        char_start, char_end = _byte_to_char_span(raw, byte_start, byte_end)
    else:
        char_start, char_end = 0, 0
    return {
        "evidence_id": evidence_id,
        "chapter": chapter,
        "revision_id": revision_id,
        "byte_start": byte_start,
        "byte_end": byte_end,
        "char_start": char_start,
        "char_end": char_end,
        "quote": quote,
    }


def _record_citations(
    evidence_ids: tuple[str, ...],
    evidence_by_id: dict[str, Any],
    chapter_by_revision: dict[str, int],
    frozen_reads: dict[str, bytes],
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen: set[tuple[str, int, int]] = set()
    for ev_id in evidence_ids:
        rec = evidence_by_id.get(ev_id)
        if rec is None or rec.span is None:
            continue
        quote = rec.properties.to_dict().get("quote", "")
        if not isinstance(quote, str) or not quote:
            continue
        key = (rec.span.revision_id, rec.span.start, rec.span.end)
        if key in seen:
            continue
        seen.add(key)
        items.append(
            _citation_dict(
                evidence_id=ev_id,
                quote=quote,
                revision_id=rec.span.revision_id,
                byte_start=rec.span.start,
                byte_end=rec.span.end,
                chapter_by_revision=chapter_by_revision,
                frozen_reads=frozen_reads,
            )
        )
    return sorted(items, key=lambda c: (c["chapter"] or 0, c["byte_start"]))


def _proof_citations(
    leaves: tuple[Any, ...],
    chapter_by_revision: dict[str, int],
    frozen_reads: dict[str, bytes],
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen: set[tuple[str, int, int]] = set()
    for leaf in leaves:
        for cit in leaf.citations:
            key = (cit.span.revision_id, cit.span.start, cit.span.end)
            if key in seen:
                continue
            seen.add(key)
            items.append(
                _citation_dict(
                    evidence_id=cit.evidence_id,
                    quote=cit.quote,
                    revision_id=cit.span.revision_id,
                    byte_start=cit.span.start,
                    byte_end=cit.span.end,
                    chapter_by_revision=chapter_by_revision,
                    frozen_reads=frozen_reads,
                )
            )
    return sorted(items, key=lambda c: (c["chapter"] or 0, c["byte_start"]))


def _serialize_reasoning(
    res: Any,
    *,
    names_by_id: dict[str, str],
    chapter_by_revision: dict[str, int],
    frozen_reads: dict[str, bytes],
    existing_entity_ids: set[str],
) -> dict[str, Any]:
    inferred_edges: list[dict[str, Any]] = []
    inferred_types: dict[str, list[str]] = {}
    for idx, item in enumerate(res.inferred):
        fact = item.fact
        if fact.predicate == "rdf:type":
            inferred_types.setdefault(fact.subject, []).append(fact.object)
            continue
        if (
            not fact.predicate.startswith("inferred:")
            and fact.predicate not in _GRAPH_INFERRED_PREDICATES
        ):
            continue
        if fact.subject not in existing_entity_ids or fact.object not in existing_entity_ids:
            continue
        root_rule = next(
            (step.rule_id for step in item.steps if step.conclusion == fact),
            item.steps[0].rule_id if item.steps else "native-ontology",
        )
        steps = [
            {
                "rule_id": step.rule_id,
                "conclusion": {
                    "subject": names_by_id.get(step.conclusion.subject, step.conclusion.subject),
                    "predicate": step.conclusion.predicate,
                    "object": names_by_id.get(step.conclusion.object, step.conclusion.object),
                },
                "premises": [
                    {
                        "subject": names_by_id.get(p.subject, p.subject),
                        "predicate": p.predicate,
                        "object": names_by_id.get(p.object, p.object),
                    }
                    for p in step.premises
                ],
            }
            for step in item.steps
        ]
        citations = _proof_citations(item.leaves, chapter_by_revision, frozen_reads)
        inferred_edges.append(
            {
                "id": f"inf:{idx}:{fact.subject}:{fact.predicate}:{fact.object}",
                "source": fact.subject,
                "target": fact.object,
                "predicate": fact.predicate,
                "inferred": True,
                "rule_id": root_rule,
                "steps": steps,
                "citations": citations,
                "gaps": [g.code for g in item.gaps],
            }
        )
    eq_classes = []
    if res.equality is not None:
        support_by_pair = {
            tuple(sorted((s.decision.left_id, s.decision.right_id))): {
                "decision_id": s.decision.decision_id,
                "actor_id": s.decision.actor_id,
                "rationale": s.decision.rationale,
                "decided_at": s.decision.decided_at.isoformat(),
            }
            for s in res.equality.supports
        }
        for eq_cls in res.equality.classes:
            members = list(eq_cls.members)
            support = support_by_pair.get(tuple(sorted(members[:2]))) if len(members) >= 2 else None
            eq_classes.append(
                {
                    "representative": eq_cls.representative,
                    "members": members,
                    "member_names": [names_by_id.get(m, m) for m in members],
                    "support": support,
                }
            )
    return {
        "inferred_edges": inferred_edges,
        "inferred_types": {k: sorted(set(v)) for k, v in inferred_types.items()},
        "equality_classes": eq_classes,
        "observed_fact_count": len(res.observed),
        "inferred_fact_count": len(res.inferred),
    }


def collect_explorer_payload(
    *,
    kg: Any,
    published: Any,
    read_limits: ReadLimits,
    narrative_pack_id: str,
    reading_base: Any,
    oct_15: Any,
    chapters: tuple[Any, ...],
    ingested_by_chapter: dict[int, Any],
    frozen_reads: dict[str, bytes],
    canonical_by_role: dict[str, str],
    names_by_id: dict[str, str],
    reasoning_limits: PointReasoningLimits,
    summary: dict[str, Any],
    alibi_evidence_by_horizon: dict[int, list[dict[str, Any]]],
    epistemic_citations: dict[str, list[dict[str, Any]]],
    synthesis_details: dict[str, Any],
) -> dict[str, Any]:
    """Read real pinned snapshots across all 10 story milestones from the live LMDB store."""

    role_by_canonical = {cid: role for role, cid in canonical_by_role.items()}
    chapter_by_revision = {
        doc.revision.revision_id: ch_num for ch_num, doc in ingested_by_chapter.items()
    }
    cited_chapter_nums = sorted({m[0] for m in TIMELINE_MILESTONES})
    chapter_map = {ch.number: ch for ch in chapters}
    chapter_texts = {
        str(num): {
            "number": num,
            "title": chapter_map[num].title,
            "revision_id": ingested_by_chapter[num].revision.revision_id,
            "text": chapter_map[num].text,
        }
        for num in cited_chapter_nums
    }

    snapshots: list[dict[str, Any]] = []
    for chapter_num, label, note, extra_hours in TIMELINE_MILESTONES:
        horizon = reading_base + timedelta(days=chapter_num, hours=extra_hours)
        with kg.read_view(
            valid_time=oct_15,
            info_horizon=horizon,
            ontology_release=published.activation_id,
            rule_pack_id=narrative_pack_id,
            limits=read_limits,
        ) as session:
            ctx = session.reader.read(ContextRequest(subject_id="ui:snapshot", scope=session.scope))
            evidence_by_id = {ev.evidence_id: ev for ev in ctx.evidence}
            nodes: list[dict[str, Any]] = []
            entity_ids: set[str] = set()
            for ent in ctx.entities:
                if "Entity" not in ent.labels:
                    continue
                props = ent.properties.to_dict()
                class_id = props.get("class_id")
                if not isinstance(class_id, str):
                    continue
                entity_ids.add(ent.entity_id)
                attrs = props.get("attributes", {})
                nodes.append(
                    {
                        "id": ent.entity_id,
                        "role_id": role_by_canonical.get(ent.entity_id, ent.entity_id),
                        "name": str(props.get("name", ent.entity_id)),
                        "class_id": class_id,
                        "attributes": attrs if isinstance(attrs, dict) else {},
                        "info_horizon": ent.visibility.timing.info_horizon.isoformat(),
                        "citations": _record_citations(
                            ent.evidence_ids, evidence_by_id, chapter_by_revision, frozen_reads
                        ),
                    }
                )
            nodes.sort(key=lambda n: (n["class_id"], n["name"]))

            observed_edges: list[dict[str, Any]] = []
            for rel in ctx.relationships:
                if rel.source_id not in entity_ids or rel.target_id not in entity_ids:
                    continue
                if rel.predicate_id == "MENTIONS":
                    continue
                props = rel.properties.to_dict()
                valid = rel.visibility.timing.valid
                observed_edges.append(
                    {
                        "id": rel.relationship_id,
                        "source": rel.source_id,
                        "target": rel.target_id,
                        "predicate": rel.predicate_id,
                        "inferred": False,
                        "polarity": props.get("polarity", "positive"),
                        "epistemic_world": props.get("epistemic_world", "world"),
                        "holder_agent_id": props.get("holder_agent_id"),
                        "valid_start": valid.start.date().isoformat(),
                        "valid_end": valid.end.date().isoformat() if valid.end else None,
                        "info_horizon": rel.visibility.timing.info_horizon.isoformat(),
                        "citations": _record_citations(
                            rel.evidence_ids, evidence_by_id, chapter_by_revision, frozen_reads
                        ),
                    }
                )
            observed_edges.sort(key=lambda e: (e["predicate"], e["source"], e["target"]))

            reasoner = kg.reasoning(session, frozen_reads=frozen_reads, limits=reasoning_limits)
            res_raw = reasoner.evaluate(equality=None)
            raw_view = _serialize_reasoning(
                res_raw,
                names_by_id=names_by_id,
                chapter_by_revision=chapter_by_revision,
                frozen_reads=frozen_reads,
                existing_entity_ids=entity_ids,
            )
            if chapter_num >= 13:
                res_eq = reasoner.evaluate(equality=EqualityPolicy())
                eq_view = _serialize_reasoning(
                    res_eq,
                    names_by_id=names_by_id,
                    chapter_by_revision=chapter_by_revision,
                    frozen_reads=frozen_reads,
                    existing_entity_ids=entity_ids,
                )
            else:
                eq_view = raw_view

            alibi_rows = alibi_evidence_by_horizon.get(
                15 if chapter_num >= 15 else (5 if chapter_num >= 5 else 0), []
            )
            snapshots.append(
                {
                    "chapter": chapter_num,
                    "label": label,
                    "note": note,
                    "info_horizon": horizon.isoformat(),
                    "valid_time": oct_15.date().isoformat(),
                    "nodes": nodes,
                    "observed_edges": observed_edges,
                    "reasoning_raw": raw_view,
                    "reasoning_eq": eq_view,
                    "alibi_conclusions": alibi_rows,
                }
            )

    qa_pairs = _build_qa_pairs(
        snapshots=snapshots,
        canonical_by_role=canonical_by_role,
        summary=summary,
        alibi_evidence_by_horizon=alibi_evidence_by_horizon,
        epistemic_citations=epistemic_citations,
        synthesis_details=synthesis_details,
    )

    return {
        "meta": {
            "title": "The Hound of the Baskervilles — Drammar Narrative KG Explorer",
            "synirmos_version": "0.6.1",
            "novel_sha256": summary["novel_sha256"],
            "chapters": summary["chapter_count"],
            "chunks": summary["total_chunks"],
            "ontology_classes": summary["ontology_classes"],
            "ontology_properties": summary["ontology_properties"],
            "native_compiled_rules": summary["native_compiled_rules"],
            "extraction_only_constraints": list(summary["extraction_only_constraints"]),
            "schema_rejection_gaps": list(summary["schema_rejection_gaps"]),
            "merge_decision_id": summary["merge_decision_id"],
            "synthesis_claim_id": summary["synthesis_claim_id"],
        },
        "chapters": chapter_texts,
        "snapshots": snapshots,
        "qa_pairs": qa_pairs,
    }


def _find_edge(
    snapshot: dict[str, Any],
    *,
    predicate: str,
    use_eq: bool = True,
    subject: str | None = None,
    obj: str | None = None,
) -> dict[str, Any] | None:
    pool = (
        snapshot["reasoning_eq"]["inferred_edges"]
        if use_eq
        else snapshot["reasoning_raw"]["inferred_edges"]
    )
    for edge in pool:
        if edge["predicate"] != predicate:
            continue
        if subject is not None and edge["source"] != subject:
            continue
        if obj is not None and edge["target"] != obj:
            continue
        return edge
    return None


def _build_qa_pairs(
    *,
    snapshots: list[dict[str, Any]],
    canonical_by_role: dict[str, str],
    summary: dict[str, Any],
    alibi_evidence_by_horizon: dict[int, list[dict[str, Any]]],
    epistemic_citations: dict[str, list[dict[str, Any]]],
    synthesis_details: dict[str, Any],
) -> list[dict[str, Any]]:
    by_ch = {s["chapter"]: s for s in snapshots}
    ch15 = by_ch[15]
    ch14 = by_ch[14]

    stapleton = canonical_by_role["agent:stapleton"]
    rodger = canonical_by_role["agent:rodger_baskerville_heir"]
    charles = canonical_by_role["agent:sir_charles"]
    henry = canonical_by_role["agent:sir_henry"]
    holmes = canonical_by_role["agent:holmes"]
    beryl = canonical_by_role["agent:beryl_stapleton"]
    barrymore = canonical_by_role["agent:barrymore"]
    shadowing = canonical_by_role["action:regent_street_shadowing"]
    p_murder = canonical_by_role["plan:murder_heirs"]
    p_protect = canonical_by_role["plan:protect_sir_henry"]
    val_life = canonical_by_role["value:human_life"]
    u1 = canonical_by_role["unit:1_charles_death"]
    u6 = canonical_by_role["unit:6_merripit_ambush"]

    # Determine canonical representative of {stapleton, rodger} in Ch. 15 equality view.
    stap_rep = stapleton
    for cls in ch15["reasoning_eq"]["equality_classes"]:
        if stapleton in cls["members"]:
            stap_rep = cls["representative"]
            break

    prime_edge = _find_edge(
        ch15, predicate="inferred:prime_suspect_against", use_eq=True, subject=stap_rep, obj=henry
    )
    dilemma_edge = _find_edge(
        ch15, predicate="inferred:moral_dilemma_over", use_eq=True, subject=beryl, obj=p_murder
    )
    frustrates_edge = _find_edge(
        ch14, predicate="inferred:frustrates_plan", use_eq=True, subject=p_protect, obj=p_murder
    )
    precedes_edge = _find_edge(ch14, predicate="onto:precedes", use_eq=True, subject=u1, obj=u6)

    ch15_alibis = alibi_evidence_by_horizon.get(15, [])
    alibi_citations: list[dict[str, Any]] = []
    seen_alibi: set[tuple[Any, int, int]] = set()
    for row in ch15_alibis:
        for c in row.get("citation_items", []):
            key = (c["chapter"], c["byte_start"], c["byte_end"])
            if key not in seen_alibi:
                seen_alibi.add(key)
                alibi_citations.append(c)

    return [
        {
            "id": "qa-prime-suspect",
            "capability": "Bitemporal Reviewed SameAs + RulePack",
            "capability_tip": (
                "Synirmos keeps raw mentions separate until a human approves a ReviewedEqualityMerge. "
                "Read-time EqualityPolicy() applies SameAs at Ch. 13+ without mutating Ch. 12 history."
            ),
            "question": (
                "Who has both an inheritance motive and physical means against Sir Charles and "
                "Sir Henry — and when does that become knowable?"
            ),
            "answer": (
                "At Chapter 12 (before the portrait revelation), the reasoner derives ZERO "
                "inheritance motives because 'Jack Stapleton' and 'Rodger Baskerville Line' remain "
                "separate entities. Even at Chapter 15 with EqualityPolicy OFF, raw observations "
                "still yield zero motives. Once EqualityPolicy is enabled at Chapter 13+, the "
                "reviewed SameAs link unlocks inferred:has_inheritance_motive and "
                "inferred:prime_suspect_against for Jack Stapleton against both Sir Charles and "
                "Sir Henry."
            ),
            "why_it_matters": (
                "Proves conservative identity + bitemporal replay in ONE LMDB store: reviewers "
                "never overwrite historical facts, and toggling EqualityPolicy immediately shows "
                "which conclusions depend on the identity merge."
            ),
            "target": {
                "chapter": 15,
                "use_equality": True,
                "show_inferred": True,
                "show_epistemic": False,
                "select_edge_id": prime_edge["id"] if prime_edge else None,
                "highlight_nodes": [stapleton, rodger, charles, henry],
            },
            "steps": prime_edge["steps"] if prime_edge else [],
            "citations": prime_edge["citations"] if prime_edge else [],
        },
        {
            "id": "qa-alibi-range",
            "capability": "Finite-Range Temporal Closure + Typed Attributes",
            "capability_tip": (
                "evaluate_range() slices the LMDB graph across story-world ValidInterval segments "
                "(1889) while still enforcing the reading info_horizon (Ch. 5 vs Ch. 15 flashback), "
                "comparing typed onto:region DatatypeProperty literals with !=."
            ),
            "question": (
                "Could Barrymore or Jack Stapleton have shadowed Sir Henry down Regent Street on "
                "October 3, 1889?"
            ),
            "answer": (
                "At Chapter 5's reading horizon, Barrymore's telegram places him at Baskerville "
                "Hall ('Devonshire') on [Oct 1, Oct 5), clearing him (inferred:alibi_clears) of the "
                "Oct 3 London shadowing ('Devonshire' != 'London'). Stapleton's presence is not yet "
                "knowable at Ch. 5. At Chapter 15, Holmes's retrospection reveals Stapleton lodged "
                "at the Mexborough Private Hotel in London on [Oct 2, Oct 5), firing "
                "inferred:present_for_event(Jack Stapleton, Regent Street Shadowing) on [Oct 3, Oct 4)."
            ),
            "why_it_matters": (
                "Showcases Synirmos's separation of valid time (Oct 1889 story dates) from "
                "information horizon (Ch. 15 flashback) plus typed DatatypeProperty comparisons."
            ),
            "target": {
                "chapter": 15,
                "use_equality": True,
                "show_inferred": True,
                "show_epistemic": False,
                "select_node_id": shadowing,
                "highlight_nodes": [barrymore, stapleton, shadowing],
            },
            "steps": [
                {
                    "rule_id": "rule-pack:drammar:alibi_clears_agent",
                    "conclusion": {
                        "subject": "Barrymore",
                        "predicate": "inferred:alibi_clears",
                        "object": "Regent Street Shadowing [1889-10-03..10-04)",
                    },
                    "premises": [
                        {
                            "subject": "Barrymore",
                            "predicate": "onto:located_at",
                            "object": "Baskerville Hall (onto:region='Devonshire')",
                        },
                        {
                            "subject": "Regent Street Shadowing",
                            "predicate": "onto:takes_place_at",
                            "object": "London (onto:region='London')",
                        },
                    ],
                },
                {
                    "rule_id": "rule-pack:drammar:present_for_event",
                    "conclusion": {
                        "subject": "Jack Stapleton",
                        "predicate": "inferred:present_for_event",
                        "object": "Regent Street Shadowing [1889-10-03..10-04)",
                    },
                    "premises": [
                        {
                            "subject": "Jack Stapleton",
                            "predicate": "onto:located_at",
                            "object": "London [1889-10-02..10-05) (Ch. 15 flashback)",
                        },
                        {
                            "subject": "Regent Street Shadowing",
                            "predicate": "onto:takes_place_at",
                            "object": "London [1889-10-03..10-04)",
                        },
                    ],
                },
            ],
            "citations": alibi_citations,
        },
        {
            "id": "qa-epistemic-irony",
            "capability": "Epistemic Worlds & Four-Valued Polarity",
            "capability_tip": (
                "evaluate_epistemic() evaluates 1-step modal BELIEVES over explicit "
                "WorldAccessibility links and isolates belief-world or NEGATIVE claims from "
                "positive shared-world retrieval."
            ),
            "question": (
                "Is Miss Stapleton really Jack Stapleton's sister? What does Dr. Watson believe "
                "versus shared world truth?"
            ),
            "answer": (
                "Dramatic irony is modeled natively without contaminating world truth: "
                "BELIEVES(Dr. Watson, Beryl sibling_of Stapleton) evaluates to 'supported' (citing "
                "Ch. 7 'introducing you to my sister'), while shared world evaluation returns "
                "'refuted' (citing Ch. 12 'in reality his wife.' with ClaimPolarity.NEGATIVE). "
                "Ordinary cited retrieval never traverses the refuted or belief-scoped edge."
            ),
            "why_it_matters": (
                "Prevents false character beliefs and refuted rumors from polluting positive graph "
                "retrieval while keeping them queryable under explicit modal semantics."
            ),
            "target": {
                "chapter": 12,
                "use_equality": False,
                "show_inferred": True,
                "show_epistemic": True,
                "select_node_id": beryl,
                "highlight_nodes": [beryl, stapleton, canonical_by_role["agent:watson"]],
            },
            "steps": [
                {
                    "rule_id": "modal:BELIEVES(agent:watson)",
                    "conclusion": {
                        "subject": "Beryl Stapleton",
                        "predicate": "onto:sibling_of [belief:watson]",
                        "object": "Jack Stapleton → supported",
                    },
                    "premises": [
                        {
                            "subject": "world",
                            "predicate": "WorldAccessibility(belief, watson)",
                            "object": "belief:watson",
                        }
                    ],
                },
                {
                    "rule_id": "epistemic:world-truth",
                    "conclusion": {
                        "subject": "Beryl Stapleton",
                        "predicate": "onto:sibling_of [world]",
                        "object": "Jack Stapleton → refuted (NEGATIVE)",
                    },
                    "premises": [],
                },
            ],
            "citations": [
                *epistemic_citations.get("watson", []),
                *epistemic_citations.get("world", []),
            ],
        },
        {
            "id": "qa-occ-dilemma",
            "capability": "PropertyChain + OCC Moral Appraisal RulePack",
            "capability_tip": (
                "Native PropertyChainDeclaration(has_goal, motivates_plan -> intends_plan) feeds "
                "directly into Drammar's OCC RulePack to infer emotional distress."
            ),
            "question": (
                "Why does Beryl Stapleton risk her safety to warn Sir Henry away from Dartmoor?"
            ),
            "answer": (
                "Combining native PropertyChain entailment (Stapleton intends_plan Murder Plan) "
                "with Beryl's coercive marriage bond (bound_to Stapleton), her moral commitment "
                "(engages_value Sanctity of Innocent Human Life), and the plan's threat to that "
                "value, the reasoner derives inferred:moral_dilemma_over and "
                "inferred:appraised_distress_for for Beryl Stapleton."
            ),
            "why_it_matters": (
                "Demonstrates composing OWL-style native ontology chains with custom domain "
                "Datalog rules — every step backed by verbatim chapter quotes."
            ),
            "target": {
                "chapter": 13,
                "use_equality": True,
                "show_inferred": True,
                "show_epistemic": False,
                "select_edge_id": dilemma_edge["id"] if dilemma_edge else None,
                "highlight_nodes": [beryl, stapleton, p_murder, val_life],
            },
            "steps": dilemma_edge["steps"] if dilemma_edge else [],
            "citations": dilemma_edge["citations"] if dilemma_edge else [],
        },
        {
            "id": "qa-plan-frustration",
            "capability": "Symmetric Axioms + Multi-Hop Causal Frustration",
            "capability_tip": (
                "Symmetric(onto:in_conflict_with) derives bidirectional opposition across plans; "
                "a 4-premise causal Horn rule traces how Holmes's ambush action frustrates Stapleton."
            ),
            "question": (
                "Whose plans oppose Sherlock Holmes, and how does the Merripit House ambush defeat "
                "Stapleton's plot?"
            ),
            "answer": (
                "Symmetric(in_conflict_with) + PropertyChain(intends_plan) infer that both "
                "Jack Stapleton and Barrymore are in hidden dramatic conflict with Sherlock Holmes "
                "(inferred:agent_in_conflict). At Chapter 14, shooting the hound produces the "
                "effect 'hound destroyed', which frustrates Stapleton's estate goal — deriving "
                "inferred:frustrates_plan(Holmes's Ambush Plan, Stapleton's Murder Plan)."
            ),
            "why_it_matters": (
                "Shows how multi-hop causal inference over Drammar's STRIPS-style Plan -> Action -> "
                "Effect -> Goal links explains plot resolution automatically."
            ),
            "target": {
                "chapter": 14,
                "use_equality": True,
                "show_inferred": True,
                "show_epistemic": False,
                "select_edge_id": frustrates_edge["id"] if frustrates_edge else None,
                "highlight_nodes": [holmes, p_protect, p_murder, stapleton],
            },
            "steps": frustrates_edge["steps"] if frustrates_edge else [],
            "citations": frustrates_edge["citations"] if frustrates_edge else [],
        },
        {
            "id": "qa-transitive-timeline",
            "capability": "Native Transitive Closure (onto:precedes)",
            "capability_tip": (
                "PropertyEntailment(transitive=True) on onto:precedes compiles directly into "
                "GestaltDB Datalog via NativeOntologyCompiler — zero custom rules required."
            ),
            "question": (
                "Does Sir Charles's death in Chapter 2 causally precede the Merripit House ambush "
                "in Chapter 14?"
            ),
            "answer": (
                "Yes. Only adjacent unit transitions (Unit 1→2→3→4→5→6) are extracted from the "
                "novel, yet native Transitive(onto:precedes) automatically derives the 5-hop "
                "ordering Unit 1 (Ch. 2) --[onto:precedes]--> Unit 6 (Ch. 14) with full proof "
                "witnesses across chapters."
            ),
            "why_it_matters": (
                "Illustrates native ontology closure compiled straight from the canonical "
                "drammar.ttl + drammar.policy.json release bundle."
            ),
            "target": {
                "chapter": 14,
                "use_equality": False,
                "show_inferred": True,
                "show_epistemic": False,
                "select_edge_id": precedes_edge["id"] if precedes_edge else None,
                "highlight_nodes": [u1, u6],
            },
            "steps": precedes_edge["steps"] if precedes_edge else [],
            "citations": precedes_edge["citations"] if precedes_edge else [],
        },
        {
            "id": "qa-synthesis-and-guard",
            "capability": "Closed-World Guard + Cross-Chapter Synthesis",
            "capability_tip": (
                "validate_proposal() rejects schema violations before staging (never silently "
                "inserting bad triples), while record_synthesis() explicitly links >=2 chunks "
                "with per-revision byte verification."
            ),
            "question": (
                "How does Synirmos reject invalid Drammar claims while still allowing cross-chapter "
                "evidence synthesis?"
            ),
            "answer": (
                f"When an extractor proposes an invalid triple (PhysicalClue --[has_goal]--> Goal), "
                f"Synirmos rejects it with an explicit CoverageGap ({summary['schema_rejection_gaps'][0]}). "
                "Meanwhile, multi-chapter readings that cannot fit in one extraction chunk (Ch. 2 "
                "hound footprints + Ch. 13 Hugo portrait) are persisted explicitly via "
                f"kg.record_synthesis() ({summary['synthesis_claim_id'][:34]}...) with independent "
                "per-chunk byte verification, and cited retrieval with include_inferred=True "
                f"returns {len(summary['retrieval_hound']['citations'])}+{len(summary['retrieval_portrait']['citations'])} "
                "verified citations with zero uncited records."
            ),
            "why_it_matters": (
                "Separates strict single-chunk extraction trust boundaries from audited "
                "multi-document synthesis and cited retrieval."
            ),
            "target": {
                "chapter": 13,
                "use_equality": True,
                "show_inferred": True,
                "show_epistemic": False,
                "select_node_id": stapleton,
                "highlight_nodes": [stapleton, charles, canonical_by_role["clue:gigantic_hound"]],
            },
            "steps": [
                {
                    "rule_id": "validation:closed-world-guard",
                    "conclusion": {
                        "subject": "The Gigantic Hound (PhysicalClue)",
                        "predicate": "onto:has_goal [REJECTED]",
                        "object": "Spurious Clue Goal → extraction-schema-violation",
                    },
                    "premises": [],
                },
                {
                    "rule_id": "synthesis:reviewed-cross-chapter",
                    "conclusion": {
                        "subject": "Jack Stapleton",
                        "predicate": "onto:opposes_agent [SynthesisClaim]",
                        "object": "Sir Charles Baskerville (Ch. 2 + Ch. 13 chunks)",
                    },
                    "premises": [],
                },
            ],
            "citations": synthesis_details.get("citations", []),
        },
    ]


def render_explorer_html(payload: dict[str, Any]) -> str:
    """Render one standalone offline HTML workbench embedding the temporal KG payload."""

    safe_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return _HTML_TEMPLATE.replace("__DRAMMAR_PAYLOAD__", safe_json)


def write_explorer_html(payload: dict[str, Any], output_path: str | Path) -> Path:
    """Write the standalone interactive explorer HTML file and return its resolved path."""

    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_explorer_html(payload), encoding="utf-8")
    return path.resolve()


_HTML_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Synirmos 0.6.1 · Drammar Narrative KG Explorer (The Hound of the Baskervilles)</title>
<style>
  :root {
    color-scheme: dark;
    --bg: #070b14;
    --bg-raised: #0c1322;
    --bg-panel: #101828;
    --bg-panel-soft: #0b1220;
    --bg-input: #0a101c;
    --border: rgba(148, 163, 184, 0.16);
    --border-strong: rgba(148, 163, 184, 0.32);
    --text: #e2e8f0;
    --text-muted: #94a3b8;
    --text-dim: #64748b;
    --accent: #5eead4;
    --accent-strong: #2dd4bf;
    --info: #60a5fa;
    --violet: #c084fc;
    --ok: #4ade80;
    --warn: #fbbf24;
    --danger: #f87171;
    --radius: 12px;
    --radius-sm: 8px;
    --font: "Inter", "Segoe UI", system-ui, -apple-system, sans-serif;
    --mono: "JetBrains Mono", "SFMono-Regular", "Menlo", monospace;
  }
  * { box-sizing: border-box; }
  html, body { height: 100%; margin: 0; overflow: hidden; }
  body {
    background:
      radial-gradient(1100px 620px at 6% -10%, rgba(45, 212, 191, 0.10), transparent 60%),
      radial-gradient(900px 520px at 96% 0%, rgba(96, 165, 250, 0.09), transparent 62%),
      var(--bg);
    color: var(--text);
    font-family: var(--font);
    font-size: 13.5px;
    line-height: 1.5;
    display: flex;
    flex-direction: column;
  }
  button, input { font: inherit; color: inherit; }
  code, .mono { font-family: var(--mono); font-size: 0.9em; }
  .muted { color: var(--text-muted); }
  .tiny { font-size: 11.5px; line-height: 1.4; }

  /* Header */
  .app-header {
    display: flex; align-items: center; justify-content: space-between; gap: 14px;
    padding: 9px 16px; border-bottom: 1px solid var(--border);
    background: rgba(7, 11, 20, 0.9); backdrop-filter: blur(10px);
    flex: none;
  }
  .brand { display: flex; align-items: center; gap: 10px; min-width: 0; }
  .brand-mark {
    width: 28px; height: 28px; border-radius: 8px; display: grid; place-items: center;
    background: linear-gradient(135deg, rgba(94, 234, 212, 0.25), rgba(96, 165, 250, 0.22));
    border: 1px solid rgba(94, 234, 212, 0.45); color: var(--accent); font-weight: 700;
    font-family: var(--mono); font-size: 13px; flex: none;
  }
  .brand h1 { margin: 0; font-size: 15px; font-weight: 650; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .brand .sub { font-size: 11.5px; color: var(--text-muted); }
  .header-kpis { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .kpi-pill {
    display: inline-flex; align-items: center; gap: 6px; padding: 3px 9px;
    border-radius: 999px; background: var(--bg-panel); border: 1px solid var(--border);
    font-size: 11.5px; white-space: nowrap;
  }
  .kpi-pill strong { font-family: var(--mono); color: var(--accent); }
  .btn {
    background: var(--bg-panel); border: 1px solid var(--border-strong); color: var(--text);
    padding: 5px 10px; border-radius: var(--radius-sm); cursor: pointer; font-size: 12px;
    display: inline-flex; align-items: center; gap: 6px; transition: all 0.14s ease;
  }
  .btn:hover { border-color: var(--accent); color: var(--accent); }
  .btn.primary {
    background: rgba(94, 234, 212, 0.14); border-color: rgba(94, 234, 212, 0.5); color: var(--accent);
  }
  .btn.active {
    background: rgba(94, 234, 212, 0.18); border-color: var(--accent); color: var(--accent);
  }

  /* Help Tooltips */
  .help-tip {
    position: relative; display: inline-flex; align-items: center; justify-content: center;
    width: 16px; height: 16px; border-radius: 50%; font-size: 10.5px; font-weight: 700;
    font-family: var(--mono); background: rgba(148, 163, 184, 0.14);
    border: 1px solid var(--border-strong); color: var(--text-muted); cursor: help;
    vertical-align: middle; flex: none;
  }
  .help-tip:hover, .help-tip:focus { color: var(--accent); border-color: var(--accent); outline: none; }
  #floating-tooltip {
    position: fixed; z-index: 9999; max-width: 310px; padding: 8px 11px;
    border-radius: 8px; background: #0b1324; border: 1px solid rgba(94, 234, 212, 0.45);
    box-shadow: 0 12px 32px rgba(0, 0, 0, 0.65); color: var(--text);
    font-size: 12px; line-height: 1.45; pointer-events: none; opacity: 0;
    transition: opacity 0.12s ease;
  }
  #floating-tooltip.visible { opacity: 1; }

  /* Temporal & Filter Toolbar */
  .controls-bar {
    display: flex; flex-direction: column; gap: 8px; padding: 9px 16px;
    background: var(--bg-raised); border-bottom: 1px solid var(--border); flex: none;
  }
  .timeline-row {
    display: flex; align-items: center; gap: 12px; flex-wrap: wrap;
  }
  .timeline-label {
    display: inline-flex; align-items: center; gap: 6px; font-weight: 600; font-size: 12px;
    color: var(--accent); white-space: nowrap;
  }
  .milestone-strip {
    display: flex; align-items: center; gap: 4px; flex: 1; min-width: 320px; overflow-x: auto;
  }
  .ms-btn {
    padding: 4px 8px; border-radius: 6px; border: 1px solid var(--border);
    background: var(--bg-panel-soft); color: var(--text-muted); cursor: pointer;
    font-size: 11.5px; font-family: var(--mono); white-space: nowrap; position: relative;
    transition: all 0.13s ease;
  }
  .ms-btn:hover { border-color: var(--border-strong); color: var(--text); }
  .ms-btn.active {
    background: rgba(94, 234, 212, 0.18); border-color: var(--accent); color: var(--accent); font-weight: 700;
  }
  .ms-btn.key-event::after {
    content: ""; position: absolute; top: 3px; right: 3px; width: 5px; height: 5px;
    border-radius: 50%; background: var(--warn);
  }
  .timeline-note {
    font-size: 12px; color: var(--text); background: var(--bg-panel);
    border: 1px solid var(--border); border-radius: 6px; padding: 3px 10px;
    max-width: 440px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }
  .toggles-row {
    display: flex; align-items: center; gap: 10px; flex-wrap: wrap; justify-content: space-between;
  }
  .toggle-group { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .switch-pill {
    display: inline-flex; align-items: center; gap: 6px; padding: 3px 9px;
    border-radius: 999px; border: 1px solid var(--border); background: var(--bg-panel);
    font-size: 12px; cursor: pointer; user-select: none;
  }
  .switch-pill input { accent-color: var(--accent); cursor: pointer; margin: 0; }
  .switch-pill.on { border-color: rgba(94, 234, 212, 0.45); background: rgba(94, 234, 212, 0.08); }
  .switch-pill.violet.on { border-color: rgba(192, 132, 252, 0.55); background: rgba(192, 132, 252, 0.12); }
  .filter-chip {
    display: inline-flex; align-items: center; gap: 5px; padding: 3px 8px;
    border-radius: 6px; border: 1px solid var(--border); background: var(--bg-panel-soft);
    font-size: 11.5px; cursor: pointer; color: var(--text);
  }
  .filter-chip.off { opacity: 0.42; }
  .swatch { width: 8px; height: 8px; border-radius: 50%; display: inline-block; }
  .search-input {
    background: var(--bg-input); border: 1px solid var(--border); border-radius: 7px;
    padding: 4px 10px; font-size: 12px; width: 190px;
  }
  .search-input:focus { outline: none; border-color: var(--accent); }

  /* Main Split Workbench */
  .workbench {
    display: grid; grid-template-columns: minmax(0, 1fr) 435px;
    flex: 1; min-height: 0; overflow: hidden;
  }
  .left-column {
    display: grid; grid-template-rows: minmax(0, 1.32fr) minmax(210px, 0.88fr);
    min-height: 0; border-right: 1px solid var(--border);
  }

  /* Graph Canvas Panel */
  .graph-panel {
    position: relative; overflow: hidden; border-bottom: 1px solid var(--border);
    background:
      radial-gradient(circle at 50% 45%, rgba(96, 165, 250, 0.05), transparent 65%),
      var(--bg);
  }
  .graph-toolbar {
    position: absolute; top: 10px; left: 12px; right: 12px; z-index: 5;
    display: flex; align-items: center; justify-content: space-between; pointer-events: none;
  }
  .graph-toolbar > * { pointer-events: auto; }
  .graph-legend {
    display: flex; align-items: center; gap: 10px; padding: 4px 10px;
    border-radius: 8px; background: rgba(16, 24, 40, 0.86); border: 1px solid var(--border);
    backdrop-filter: blur(8px); font-size: 11px; color: var(--text-muted); flex-wrap: wrap;
  }
  .leg-item { display: inline-flex; align-items: center; gap: 5px; }
  .leg-line { width: 18px; height: 2px; display: inline-block; }
  .leg-line.obs { background: #64748b; }
  .leg-line.inf { border-top: 2px dashed var(--accent); height: 0; }
  .leg-line.epi { border-top: 2px dotted var(--violet); height: 0; }
  .leg-line.neg { border-top: 2px dashed var(--danger); height: 0; }
  svg#graph-svg { width: 100%; height: 100%; display: block; cursor: grab; user-select: none; }
  svg#graph-svg:active { cursor: grabbing; }
  .edge-path { fill: none; transition: opacity 0.15s ease, stroke-width 0.15s ease; cursor: pointer; }
  .edge-hit { fill: none; stroke: transparent; stroke-width: 14px; cursor: pointer; }
  .edge-label {
    font-family: var(--mono); font-size: 9.5px; pointer-events: none;
    paint-order: stroke; stroke: #070b14; stroke-width: 3px;
  }
  .node-g { cursor: pointer; transition: opacity 0.15s ease; }
  .node-rect { transition: stroke-width 0.12s ease, filter 0.12s ease; }
  .node-g.selected .node-rect { stroke-width: 2.6px; filter: drop-shadow(0 0 10px rgba(94, 234, 212, 0.55)); }
  .node-g.highlighted .node-rect { stroke-width: 2.4px; filter: drop-shadow(0 0 10px rgba(251, 191, 36, 0.6)); }
  .dimmed { opacity: 0.16; }

  /* Bottom KG-Studio Citation Reader */
  .reader-panel {
    display: flex; flex-direction: column; min-height: 0; background: var(--bg-panel-soft);
  }
  .reader-header {
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
    padding: 7px 12px; border-bottom: 1px solid var(--border); background: var(--bg-panel);
    flex: none;
  }
  .chapter-tabs { display: flex; align-items: center; gap: 4px; overflow-x: auto; }
  .ch-tab {
    padding: 3px 8px; border-radius: 6px; border: 1px solid var(--border);
    background: var(--bg-panel-soft); color: var(--text-muted); font-size: 11.5px;
    font-family: var(--mono); cursor: pointer; display: inline-flex; align-items: center; gap: 5px;
    white-space: nowrap;
  }
  .ch-tab.active { border-color: var(--accent); color: var(--accent); background: rgba(94, 234, 212, 0.12); }
  .ch-badge {
    font-size: 10px; padding: 0 5px; border-radius: 999px;
    background: rgba(251, 191, 36, 0.2); color: var(--warn); font-weight: 700;
  }
  .minimap-wrap {
    padding: 5px 12px; border-bottom: 1px solid var(--border); background: rgba(7, 11, 20, 0.6);
    flex: none;
  }
  .minimap-meta {
    display: flex; justify-content: space-between; font-size: 11px; color: var(--text-muted); margin-bottom: 4px;
  }
  .minimap-bar {
    position: relative; height: 10px; border-radius: 999px; background: #141d31;
    border: 1px solid var(--border); overflow: hidden; cursor: pointer;
  }
  .minimap-mark {
    position: absolute; top: 0; bottom: 0; min-width: 4px; border-radius: 2px;
    background: rgba(94, 234, 212, 0.72); cursor: pointer;
  }
  .minimap-mark.focused { background: var(--warn); z-index: 2; }
  .reader-body {
    flex: 1; overflow-y: auto; padding: 8px 0; font-family: var(--mono); font-size: 12px;
    line-height: 1.55;
  }
  .doc-line {
    display: grid; grid-template-columns: 44px minmax(0, 1fr); padding: 0 12px 0 6px;
    border-left: 2px solid transparent;
  }
  .doc-line.flash {
    background: rgba(251, 191, 36, 0.16); border-left-color: var(--warn);
    animation: lineFlash 1.5s ease-out;
  }
  @keyframes lineFlash {
    0% { background: rgba(251, 191, 36, 0.38); }
    100% { background: rgba(251, 191, 36, 0.10); }
  }
  .line-no { color: var(--text-dim); text-align: right; padding-right: 10px; user-select: none; font-size: 11px; }
  .line-txt { white-space: pre-wrap; word-break: break-word; color: #cbd5e1; }
  mark.cite-mark {
    background: rgba(94, 234, 212, 0.24); color: #f8fafc; border-bottom: 1.5px solid var(--accent);
    border-radius: 3px; padding: 0 2px; cursor: pointer;
  }
  mark.cite-mark.focused {
    background: rgba(251, 191, 36, 0.34); border-bottom-color: var(--warn);
  }

  /* Right Sidebar: QA + KG-Studio Inspector */
  .sidebar {
    display: flex; flex-direction: column; min-height: 0; background: var(--bg-panel);
  }
  .sidebar-tabs {
    display: grid; grid-template-columns: 1fr 1fr; border-bottom: 1px solid var(--border);
    background: var(--bg-raised); flex: none;
  }
  .side-tab {
    padding: 10px 12px; border: none; border-bottom: 2px solid transparent; background: transparent;
    color: var(--text-muted); font-weight: 600; font-size: 12.5px; cursor: pointer;
    display: inline-flex; align-items: center; justify-content: center; gap: 6px;
  }
  .side-tab.active { color: var(--accent); border-bottom-color: var(--accent); background: rgba(94, 234, 212, 0.06); }
  .sidebar-scroll { flex: 1; overflow-y: auto; padding: 12px 14px 28px; }

  /* Inspector Cards (KG-Studio style) */
  .badge {
    display: inline-flex; align-items: center; gap: 4px; padding: 2px 7px; border-radius: 999px;
    font-size: 11px; font-family: var(--mono); font-weight: 600; white-space: nowrap;
  }
  .b-teal { background: rgba(94, 234, 212, 0.14); color: var(--accent); border: 1px solid rgba(94, 234, 212, 0.35); }
  .b-blue { background: rgba(96, 165, 250, 0.14); color: var(--info); border: 1px solid rgba(96, 165, 250, 0.35); }
  .b-amber { background: rgba(251, 191, 36, 0.15); color: var(--warn); border: 1px solid rgba(251, 191, 36, 0.35); }
  .b-violet { background: rgba(192, 132, 252, 0.15); color: var(--violet); border: 1px solid rgba(192, 132, 252, 0.38); }
  .b-red { background: rgba(248, 113, 113, 0.15); color: var(--danger); border: 1px solid rgba(248, 113, 113, 0.38); }

  .endpoint-flow {
    display: grid; grid-template-columns: 1fr auto 1fr; align-items: center; gap: 8px; margin: 10px 0;
  }
  .endpoint {
    text-align: left; padding: 8px 10px; border-radius: 8px; border: 1px solid var(--border);
    background: var(--bg-panel-soft); cursor: pointer; display: flex; flex-direction: column; gap: 2px;
  }
  .endpoint:hover { border-color: var(--accent); }
  .endpoint small { font-size: 10px; text-transform: uppercase; letter-spacing: 0.05em; color: var(--text-dim); }
  .endpoint strong { font-size: 12.5px; color: var(--text); }
  .stat-grid {
    display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 7px; margin: 10px 0;
  }
  .stat-box {
    background: var(--bg-panel-soft); border: 1px solid var(--border); border-radius: 8px;
    padding: 7px 9px; display: flex; flex-direction: column; gap: 2px;
  }
  .stat-box span { font-size: 10.5px; color: var(--text-muted); text-transform: uppercase; letter-spacing: 0.04em; }
  .stat-box strong { font-size: 12px; font-family: var(--mono); word-break: break-all; }
  .subhead {
    margin: 14px 0 6px; font-size: 11.5px; text-transform: uppercase; letter-spacing: 0.06em;
    color: var(--text-muted); display: flex; align-items: center; gap: 6px;
  }
  .evidence-list { list-style: none; padding: 0; margin: 0; display: flex; flex-direction: column; gap: 6px; }
  .evidence-btn {
    width: 100%; text-align: left; padding: 8px 10px; border-radius: 8px;
    border: 1px solid var(--border); background: var(--bg-panel-soft); cursor: pointer;
    display: flex; flex-direction: column; gap: 4px; transition: all 0.12s ease;
  }
  .evidence-btn:hover { border-color: var(--accent); background: rgba(94, 234, 212, 0.06); }
  .evidence-meta { display: flex; justify-content: space-between; font-family: var(--mono); font-size: 11px; color: var(--accent); }
  .evidence-quote { font-size: 12.5px; color: var(--text); }
  .proof-step {
    padding: 8px 10px; border-radius: 8px; border-left: 2.5px solid var(--accent);
    background: rgba(94, 234, 212, 0.05); margin-bottom: 6px; font-size: 12px;
  }
  .proof-rule { font-family: var(--mono); font-size: 11px; color: var(--accent); margin-bottom: 3px; }
  .proof-premise { font-size: 11.5px; color: var(--text-muted); padding-left: 10px; }

  /* QA Cards */
  .qa-card {
    background: var(--bg-panel-soft); border: 1px solid var(--border); border-radius: 10px;
    padding: 11px 12px; margin-bottom: 10px; transition: border-color 0.14s ease;
  }
  .qa-card.active { border-color: var(--accent); box-shadow: 0 0 0 1px rgba(94, 234, 212, 0.25); }
  .qa-head { display: flex; align-items: center; justify-content: space-between; gap: 6px; margin-bottom: 6px; }
  .qa-q { font-weight: 650; font-size: 13px; color: var(--text); margin: 0 0 6px; }
  .qa-a { font-size: 12.5px; color: #cbd5e1; margin: 0 0 8px; }
  .qa-why {
    font-size: 11.5px; color: var(--text-muted); padding: 6px 9px; margin-bottom: 8px;
    border-left: 2px solid rgba(96, 165, 250, 0.55); background: rgba(96, 165, 250, 0.06);
    border-radius: 0 6px 6px 0;
  }
  .qa-actions { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; }

  /* Modal Guide */
  .modal-backdrop {
    position: fixed; inset: 0; background: rgba(2, 6, 16, 0.78); backdrop-filter: blur(4px);
    display: none; place-items: center; z-index: 500; padding: 20px;
  }
  .modal-backdrop.open { display: grid; }
  .modal-card {
    max-width: 680px; width: 100%; max-height: 85vh; overflow-y: auto;
    background: var(--bg-panel); border: 1px solid var(--border-strong); border-radius: 14px;
    padding: 20px 22px; box-shadow: 0 24px 60px rgba(0, 0, 0, 0.65);
  }
  .modal-card h2 { margin: 0 0 8px; font-size: 17px; }
  .guide-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin: 12px 0; }
  .guide-item {
    background: var(--bg-panel-soft); border: 1px solid var(--border); border-radius: 8px; padding: 10px;
  }
  .guide-item strong { color: var(--accent); display: block; margin-bottom: 3px; font-size: 12.5px; }
  .guide-item p { margin: 0; font-size: 12px; color: var(--text-muted); }
  @media (max-width: 980px) {
    .workbench { grid-template-columns: 1fr; grid-template-rows: 1fr 1fr; }
    .guide-grid { grid-template-columns: 1fr; }
  }
</style>
</head>
<body>

<header class="app-header">
  <div class="brand">
    <div class="brand-mark">S</div>
    <div style="min-width:0">
      <h1>Drammar Narrative KG Explorer — <em>The Hound of the Baskervilles</em></h1>
      <div class="sub">Synirmos 0.6.1 + GestaltDB 0.18.1 · Single LMDB Store · Zero Direct Backend Bypasses</div>
    </div>
  </div>
  <div class="header-kpis">
    <span class="kpi-pill">Entities <strong id="kpi-nodes">0</strong></span>
    <span class="kpi-pill">Observed <strong id="kpi-obs">0</strong></span>
    <span class="kpi-pill">Inferred <strong id="kpi-inf">0</strong></span>
    <span class="kpi-pill">SameAs <strong id="kpi-eq">0</strong></span>
    <button type="button" class="btn primary" id="open-guide-btn">? Concept Guide</button>
  </div>
</header>

<section class="controls-bar">
  <div class="timeline-row">
    <span class="timeline-label">
      Info Horizon
      <span class="help-tip" tabindex="0" data-tip="Information Horizon (discourse/reading clock): controls which chapters and review decisions are knowable at this point in time. Strictly independent from 1889 story valid time — e.g., Ch. 15's flashback describes Oct 2–5, 1889 but only becomes knowable at Ch. 15.">?</span>
    </span>
    <div class="milestone-strip" id="milestone-strip"></div>
    <div class="timeline-note" id="timeline-note"></div>
  </div>
  <div class="toggles-row">
    <div class="toggle-group">
      <label class="switch-pill on" id="pill-eq">
        <input type="checkbox" id="toggle-eq" checked>
        <span>Reviewed SameAs (EqualityPolicy)</span>
        <span class="help-tip" tabindex="0" data-tip="Opt-in read-time equivalence: applies the Ch. 13 human-reviewed SameAs link between Jack Stapleton and Rodger Baskerville Line without mutating stored history. Toggle OFF at Ch. 15 to verify that raw unmerged facts yield zero inheritance motives.">?</span>
      </label>
      <label class="switch-pill on" id="pill-inf">
        <input type="checkbox" id="toggle-inf" checked>
        <span>Inferred Edges</span>
        <span class="help-tip" tabindex="0" data-tip="Dashed edges derived at query time by GestaltDB Datalog from Synirmos's native ontology axioms (Transitive, Symmetric, InverseOf, PropertyChain) and pinned RulePacks — kept strictly distinct from approved observed edges.">?</span>
      </label>
      <label class="switch-pill violet" id="pill-epi">
        <input type="checkbox" id="toggle-epi">
        <span>Epistemic &amp; Refuted</span>
        <span class="help-tip" tabindex="0" data-tip="Show non-world belief claims (epistemic_world='belief:watson') and explicit ClaimPolarity.NEGATIVE refutations. Ordinary retrieval and positive Datalog exclude these automatically.">?</span>
      </label>
    </div>
    <div class="toggle-group">
      <div id="layer-filters" style="display:flex;gap:5px;flex-wrap:wrap"></div>
      <input type="search" id="search-input" class="search-input" placeholder="Filter entities or predicates…">
    </div>
  </div>
</section>

<div class="workbench">
  <div class="left-column">
    <section class="graph-panel">
      <div class="graph-toolbar">
        <div class="graph-legend">
          <span class="leg-item"><span class="leg-line obs"></span>Observed</span>
          <span class="leg-item"><span class="leg-line inf"></span>Inferred (RulePack / Axiom)</span>
          <span class="leg-item"><span class="leg-line epi"></span>Belief world</span>
          <span class="leg-item"><span class="leg-line neg"></span>Refuted (NEGATIVE)</span>
          <span class="help-tip" tabindex="0" data-tip="Drag any node to rearrange, drag background to pan, scroll wheel to zoom, and click any node or edge to inspect its typed attributes, derivation proofs, and verbatim novel citations.">?</span>
        </div>
        <div style="display:flex;gap:5px">
          <button type="button" class="btn" id="btn-fit">Fit</button>
          <button type="button" class="btn" id="btn-reset-layout">Reset Layout</button>
        </div>
      </div>
      <svg id="graph-svg" aria-label="Interactive Drammar Knowledge Graph"></svg>
    </section>

    <section class="reader-panel">
      <div class="reader-header">
        <div style="display:flex;align-items:center;gap:8px;min-width:0">
          <strong style="font-size:12.5px;white-space:nowrap">Novel Citation Reader</strong>
          <span class="help-tip" tabindex="0" data-tip="Byte-authoritative source viewer (modeled on KG Studio). Every citation stores exact UTF-8 byte offsets (SourceSpan) into the SHA-256-pinned public-domain novel. Click any evidence button in the Inspector or Q&A panel to jump and highlight its exact passage.">?</span>
          <div class="chapter-tabs" id="chapter-tabs"></div>
        </div>
        <span class="tiny muted mono" id="reader-span-info">Select any entity, edge, or Q&amp;A card</span>
      </div>
      <div class="minimap-wrap">
        <div class="minimap-meta">
          <span id="minimap-summary">0 highlighted citations in chapter</span>
          <span>Click minimap markers to jump</span>
        </div>
        <div class="minimap-bar" id="minimap-bar"></div>
      </div>
      <div class="reader-body" id="reader-body"></div>
    </section>
  </div>

  <aside class="sidebar">
    <div class="sidebar-tabs">
      <button type="button" class="side-tab active" id="tab-qa" data-tab="qa">
        Reasoning Q&amp;A (<span id="qa-count">0</span>)
      </button>
      <button type="button" class="side-tab" id="tab-inspector" data-tab="inspector">
        Selection Inspector
      </button>
    </div>
    <div class="sidebar-scroll" id="sidebar-scroll"></div>
  </aside>
</div>

<div class="modal-backdrop" id="guide-modal">
  <div class="modal-card">
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
      <h2>Synirmos 0.6.1 + GestaltDB 0.18.1 — Interactive Concept Guide</h2>
      <button type="button" class="btn" id="close-guide-btn">Close</button>
    </div>
    <p class="muted" style="font-size:12.5px">
      This workbench renders real snapshots exported from one pinned LMDB store built over
      Arthur Conan Doyle's complete 15-chapter novel <em>The Hound of the Baskervilles</em>.
    </p>
    <div class="guide-grid">
      <div class="guide-item">
        <strong>1. Three Independent Clocks</strong>
        <p><strong>Valid time</strong> (1889 story dates), <strong>information horizon</strong> (chapter reading order), and <strong>LMDB commit pin</strong> stay separate. Scrub Ch. 5 → Ch. 15 to see how flashbacks reveal 1889 alibis without rewriting Ch. 5's view.</p>
      </div>
      <div class="guide-item">
        <strong>2. Reviewed SameAs (EqualityPolicy)</strong>
        <p>Names are never entity identity. Scrub to Ch. 12 vs. Ch. 13+ and toggle <em>Reviewed SameAs</em> ON/OFF to watch Stapleton's inheritance motive appear and disappear without mutating stored records.</p>
      </div>
      <div class="guide-item">
        <strong>3. Native Ontology + Pinned RulePacks</strong>
        <p>Transitive, Symmetric, InverseOf, and PropertyChain axioms compile directly from <code>drammar.ttl</code>. Domain BDI/OCC &amp; alibi rules live in versioned <code>RulePack</code>s with full proof trees.</p>
      </div>
      <div class="guide-item">
        <strong>4. Epistemic Worlds &amp; Byte Citations</strong>
        <p>Enable <em>Epistemic &amp; Refuted</em> to view Dr. Watson's false belief (<code>belief:watson</code>) alongside Ch. 12's world refutation (<code>NEGATIVE</code>). Click any quote to jump to its exact UTF-8 byte span in the novel.</p>
      </div>
    </div>
    <div class="tiny muted mono" id="guide-meta"></div>
  </div>
</div>

<div id="floating-tooltip" role="tooltip"></div>

<script id="drammar-data" type="application/json">__DRAMMAR_PAYLOAD__</script>
<script>
(function() {
  const DATA = JSON.parse(document.getElementById("drammar-data").textContent);

  const CLASS_META = {
    "onto:investigator":    { group: "agents", label: "Investigator", color: "#5eead4" },
    "onto:suspect":         { group: "agents", label: "Suspect",      color: "#fb7185" },
    "onto:victim":          { group: "agents", label: "Victim",       color: "#fbbf24" },
    "onto:conflicted_ally": { group: "agents", label: "ConflictedAlly", color: "#c084fc" },
    "onto:agent":           { group: "agents", label: "Agent",        color: "#f472b6" },
    "onto:goal":            { group: "mental", label: "Goal",         color: "#38bdf8" },
    "onto:plan":            { group: "mental", label: "Plan",         color: "#818cf8" },
    "onto:executable_plan": { group: "mental", label: "ExecPlan",     color: "#818cf8" },
    "onto:belief":          { group: "mental", label: "Belief",       color: "#a78bfa" },
    "onto:value":           { group: "mental", label: "Value",        color: "#e879f9" },
    "onto:timeline":        { group: "plot",   label: "Timeline",     color: "#60a5fa" },
    "onto:unit":            { group: "plot",   label: "Unit",         color: "#60a5fa" },
    "onto:action":          { group: "plot",   label: "Action",       color: "#3b82f6" },
    "onto:state_of_affairs":{ group: "plot",   label: "State",        color: "#93c5fd" },
    "onto:physical_clue":   { group: "world",  label: "Clue",         color: "#34d399" },
    "onto:estate_asset":    { group: "world",  label: "EstateAsset",  color: "#4ade80" },
    "onto:location":        { group: "world",  label: "Location",     color: "#2dd4bf" },
  };
  const GROUPS = [
    { id: "agents", label: "Agents", color: "#5eead4", col: 0 },
    { id: "mental", label: "Mental & Plans", color: "#818cf8", col: 1 },
    { id: "plot",   label: "Plot & Actions", color: "#60a5fa", col: 2 },
    { id: "world",  label: "Clues & Places", color: "#34d399", col: 3 },
  ];

  const state = {
    snapIdx: DATA.snapshots.length - 1,
    useEq: true,
    showInferred: true,
    showEpistemic: false,
    visibleGroups: new Set(GROUPS.map(g => g.id)),
    search: "",
    sidebarTab: "qa",
    activeQaId: DATA.qa_pairs[0]?.id || null,
    selection: null, // { kind: "node"|"edge", id: string }
    highlightNodes: new Set(),
    activeChapter: "15",
    focusedCite: null, // { chapter, char_start, char_end }
    positions: new Map(), // nodeId -> { x, y }
    viewBox: { x: -30, y: -20, w: 1240, h: 660 },
  };

  function classInfo(cid) {
    return CLASS_META[cid] || { group: "world", label: cid.replace("onto:", ""), color: "#94a3b8" };
  }
  function esc(str) {
    return String(str ?? "").replace(/[&<>"']/g, c => ({ "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;" }[c]));
  }
  function currentSnap() { return DATA.snapshots[state.snapIdx]; }
  function currentReasoning(snap) { return state.useEq ? snap.reasoning_eq : snap.reasoning_raw; }

  // Deterministic swimlane layout keyed by node id across all snapshots so nodes never jump when scrubbing time.
  function computeDefaultLayout() {
    state.positions.clear();
    const finalSnap = DATA.snapshots[DATA.snapshots.length - 1];
    const buckets = { agents: [], mental: [], plot: [], world: [] };
    for (const node of finalSnap.nodes) {
      buckets[classInfo(node.class_id).group].push(node);
    }
    const colX = { agents: 130, mental: 440, plot: 760, world: 1060 };
    for (const grp of Object.keys(buckets)) {
      const list = buckets[grp];
      const spacing = Math.max(66, Math.min(88, 600 / Math.max(1, list.length)));
      const offsetY = Math.max(40, (620 - (list.length - 1) * spacing) / 2);
      list.forEach((node, idx) => {
        const stagger = (idx % 2 === 1 ? 26 : -26);
        state.positions.set(node.id, { x: colX[grp] + stagger, y: offsetY + idx * spacing });
      });
    }
  }

  function filteredGraph() {
    const snap = currentSnap();
    const reason = currentReasoning(snap);
    const q = state.search.trim().toLowerCase();
    const visibleNodes = snap.nodes.filter(n => {
      if (!state.visibleGroups.has(classInfo(n.class_id).group)) return false;
      if (!q) return true;
      return n.name.toLowerCase().includes(q) || n.class_id.toLowerCase().includes(q) || n.role_id.toLowerCase().includes(q);
    });
    const nodeIds = new Set(visibleNodes.map(n => n.id));
    const edges = [];
    for (const e of snap.observed_edges) {
      if (!nodeIds.has(e.source) || !nodeIds.has(e.target)) continue;
      const isSpecial = e.epistemic_world !== "world" || e.polarity !== "positive";
      if (isSpecial && !state.showEpistemic) continue;
      if (q && !e.predicate.toLowerCase().includes(q) && !nodeIds.has(e.source)) continue;
      edges.push(e);
    }
    if (state.showInferred) {
      for (const e of reason.inferred_edges) {
        if (!nodeIds.has(e.source) || !nodeIds.has(e.target)) continue;
        edges.push(e);
      }
    }
    return { snap, reason, nodes: visibleNodes, edges, nodeMap: new Map(snap.nodes.map(n => [n.id, n])) };
  }

  function renderMilestones() {
    const strip = document.getElementById("milestone-strip");
    const keyChapters = new Set([5, 12, 13, 15]);
    strip.innerHTML = DATA.snapshots.map((s, idx) => `
      <button type="button" class="ms-btn ${idx === state.snapIdx ? "active" : ""} ${keyChapters.has(s.chapter) ? "key-event" : ""}"
              data-idx="${idx}" title="Chapter ${s.chapter}: ${esc(s.note)}">
        ${esc(s.label)}
      </button>
    `).join("");
    strip.querySelectorAll(".ms-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        state.snapIdx = Number(btn.dataset.idx);
        state.highlightNodes.clear();
        const ch = String(currentSnap().chapter);
        if (DATA.chapters[ch]) state.activeChapter = ch;
        renderAll();
      });
    });
    const snap = currentSnap();
    document.getElementById("timeline-note").textContent = `${snap.label}: ${snap.note}`;
  }

  function renderLayerFilters() {
    const el = document.getElementById("layer-filters");
    el.innerHTML = GROUPS.map(g => `
      <button type="button" class="filter-chip ${state.visibleGroups.has(g.id) ? "" : "off"}" data-group="${g.id}">
        <span class="swatch" style="background:${g.color}"></span>${esc(g.label)}
      </button>
    `).join("");
    el.querySelectorAll(".filter-chip").forEach(btn => {
      btn.addEventListener("click", () => {
        const g = btn.dataset.group;
        if (state.visibleGroups.has(g)) state.visibleGroups.delete(g);
        else state.visibleGroups.add(g);
        renderAll();
      });
    });
  }

  function renderGraph() {
    const { snap, reason, nodes, edges } = filteredGraph();
    document.getElementById("kpi-nodes").textContent = String(nodes.length);
    document.getElementById("kpi-obs").textContent = String(edges.filter(e => !e.inferred).length);
    document.getElementById("kpi-inf").textContent = String(edges.filter(e => e.inferred).length);
    document.getElementById("kpi-eq").textContent = String(reason.equality_classes.length);

    const svg = document.getElementById("graph-svg");
    const vb = state.viewBox;
    svg.setAttribute("viewBox", `${vb.x} ${vb.y} ${vb.w} ${vb.h}`);

    const mergedIds = new Set();
    for (const cls of reason.equality_classes) {
      cls.members.forEach(m => mergedIds.add(m));
    }

    // Neighborhood dimming when an entity or edge is selected.
    const neighborNodes = new Set();
    const neighborEdges = new Set();
    if (state.selection) {
      if (state.selection.kind === "node") {
        neighborNodes.add(state.selection.id);
        for (const e of edges) {
          if (e.source === state.selection.id || e.target === state.selection.id) {
            neighborEdges.add(e.id);
            neighborNodes.add(e.source);
            neighborNodes.add(e.target);
          }
        }
      } else if (state.selection.kind === "edge") {
        const found = edges.find(e => e.id === state.selection.id);
        if (found) {
          neighborEdges.add(found.id);
          neighborNodes.add(found.source);
          neighborNodes.add(found.target);
        }
      }
    }
    const hasFocus = neighborNodes.size > 0;

    // Pair counts to curve parallel edges cleanly.
    const pairCounts = new Map();
    const pairSeen = new Map();
    for (const e of edges) {
      const k = [e.source, e.target].sort().join("|");
      pairCounts.set(k, (pairCounts.get(k) || 0) + 1);
    }

    const parts = [];
    parts.push(`<defs>
      <marker id="arr-obs" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M0 1L10 5L0 9z" fill="#64748b"/></marker>
      <marker id="arr-inf" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto"><path d="M0 1L10 5L0 9z" fill="#5eead4"/></marker>
      <marker id="arr-hot" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0 1L10 5L0 9z" fill="#fbbf24"/></marker>
      <marker id="arr-epi" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto"><path d="M0 1L10 5L0 9z" fill="#c084fc"/></marker>
      <marker id="arr-neg" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto"><path d="M0 1L10 5L0 9z" fill="#f87171"/></marker>
    </defs>`);

    // Subtle swimlane headers
    const laneHeaders = [
      { x: 130, text: "AGENTS & ROLES" },
      { x: 440, text: "MENTAL STATES & PLANS" },
      { x: 760, text: "PLOT, UNITS & ACTIONS" },
      { x: 1060, text: "CLUES, ASSETS & PLACES" },
    ];
    for (const lh of laneHeaders) {
      parts.push(`<text x="${lh.x}" y="8" text-anchor="middle" fill="#475569" font-size="10.5" font-family="monospace" font-weight="700" letter-spacing="1.2">${lh.text}</text>`);
    }

    // Active SameAs halo bridge between merged nodes
    for (const cls of reason.equality_classes) {
      if (cls.members.length >= 2) {
        const p1 = state.positions.get(cls.members[0]);
        const p2 = state.positions.get(cls.members[1]);
        if (p1 && p2) {
          parts.push(`<line x1="${p1.x}" y1="${p1.y}" x2="${p2.x}" y2="${p2.y}" stroke="#c084fc" stroke-width="3" stroke-dasharray="6 4" opacity="0.75"/>`);
          parts.push(`<text x="${(p1.x+p2.x)/2}" y="${(p1.y+p2.y)/2 - 8}" text-anchor="middle" fill="#c084fc" font-size="10.5" font-family="monospace" font-weight="700">reviewed SameAs</text>`);
        }
      }
    }

    // Edges
    for (const e of edges) {
      const p1 = state.positions.get(e.source);
      const p2 = state.positions.get(e.target);
      if (!p1 || !p2) continue;
      const k = [e.source, e.target].sort().join("|");
      const total = pairCounts.get(k) || 1;
      const idx = pairSeen.get(k) || 0;
      pairSeen.set(k, idx + 1);
      const offset = total === 1 ? 0 : (idx - (total - 1) / 2) * 34;

      const dx = p2.x - p1.x, dy = p2.y - p1.y;
      const dist = Math.hypot(dx, dy) || 1;
      const nx = -dy / dist, ny = dx / dist;
      const mx = (p1.x + p2.x) / 2 + nx * offset;
      const my = (p1.y + p2.y) / 2 + ny * offset;

      // Trim endpoints slightly so arrows touch box perimeter cleanly.
      const padS = 54, padT = 58;
      const sx = p1.x + (dx / dist) * Math.min(padS, dist * 0.35);
      const sy = p1.y + (dy / dist) * Math.min(20, dist * 0.35);
      const tx = p2.x - (dx / dist) * Math.min(padT, dist * 0.35);
      const ty = p2.y - (dy / dist) * Math.min(20, dist * 0.35);
      const d = `M ${sx.toFixed(1)} ${sy.toFixed(1)} Q ${mx.toFixed(1)} ${my.toFixed(1)} ${tx.toFixed(1)} ${ty.toFixed(1)}`;

      const isSelected = state.selection?.kind === "edge" && state.selection.id === e.id;
      const isDim = hasFocus && !neighborEdges.has(e.id);
      const isHot = e.predicate === "inferred:prime_suspect_against" || e.predicate === "inferred:has_inheritance_motive";
      const isEpi = !e.inferred && e.epistemic_world !== "world";
      const isNeg = !e.inferred && e.polarity === "negative";

      let stroke = "#64748b", dash = "", marker = "url(#arr-obs)", width = 1.4;
      if (isSelected) { stroke = "#fbbf24"; width = 2.6; marker = "url(#arr-hot)"; }
      else if (isHot) { stroke = "#fbbf24"; dash = "6 3"; width = 2.2; marker = "url(#arr-hot)"; }
      else if (e.inferred) { stroke = "#5eead4"; dash = "5 3"; width = 1.65; marker = "url(#arr-inf)"; }
      else if (isNeg) { stroke = "#f87171"; dash = "4 3"; width = 1.8; marker = "url(#arr-neg)"; }
      else if (isEpi) { stroke = "#c084fc"; dash = "2 3"; width = 1.8; marker = "url(#arr-epi)"; }

      const showLabel = isSelected || isHot || (hasFocus && neighborEdges.has(e.id)) || isEpi || isNeg;
      const shortPred = e.predicate.replace("onto:", "").replace("inferred:", "★ ");
      parts.push(`<g class="${isDim ? "dimmed" : ""}" data-edge-id="${esc(e.id)}">
        <path class="edge-hit" d="${d}"/>
        <path class="edge-path" d="${d}" stroke="${stroke}" stroke-width="${width}" ${dash ? `stroke-dasharray="${dash}"` : ""} marker-end="${marker}"/>
        ${showLabel ? `<text class="edge-label" x="${mx.toFixed(1)}" y="${(my - 4).toFixed(1)}" text-anchor="middle" fill="${stroke}">${esc(shortPred)}</text>` : ""}
      </g>`);
    }

    // Nodes
    for (const n of nodes) {
      const pos = state.positions.get(n.id) || { x: 200, y: 200 };
      const ci = classInfo(n.class_id);
      const isSel = state.selection?.kind === "node" && state.selection.id === n.id;
      const isHigh = state.highlightNodes.has(n.id);
      const isDim = hasFocus && !neighborNodes.has(n.id);
      const isMerged = mergedIds.has(n.id);
      const title = n.name.length > 26 ? n.name.slice(0, 25) + "…" : n.name;
      const w = Math.max(138, Math.min(204, title.length * 6.8 + 26));
      const h = 38;
      parts.push(`<g class="node-g ${isSel ? "selected" : ""} ${isHigh ? "highlighted" : ""} ${isDim ? "dimmed" : ""}" data-node-id="${esc(n.id)}" transform="translate(${pos.x.toFixed(1)},${pos.y.toFixed(1)})">
        ${isMerged ? `<rect x="${(-w/2 - 4).toFixed(1)}" y="${(-h/2 - 4).toFixed(1)}" width="${(w+8).toFixed(1)}" height="${(h+8).toFixed(1)}" rx="11" fill="none" stroke="#c084fc" stroke-width="1.6" stroke-dasharray="4 3"/>` : ""}
        <rect class="node-rect" x="${(-w/2).toFixed(1)}" y="${(-h/2).toFixed(1)}" width="${w.toFixed(1)}" height="${h}" rx="8" fill="#101828" stroke="${isHigh ? "#fbbf24" : ci.color}" stroke-width="${isSel ? 2.4 : 1.35}"/>
        <circle cx="${(-w/2 + 12).toFixed(1)}" cy="-6" r="3.6" fill="${ci.color}"/>
        <text x="${(-w/2 + 21).toFixed(1)}" y="-2.5" fill="#94a3b8" font-size="9.5" font-family="monospace">${esc(ci.label)}</text>
        <text x="0" y="12" text-anchor="middle" fill="#f1f5f9" font-size="11.5" font-weight="600">${esc(title)}</text>
      </g>`);
    }

    svg.innerHTML = parts.join("");

    // Bind clicks & node dragging
    svg.querySelectorAll(".node-g").forEach(g => {
      g.addEventListener("mousedown", ev => startNodeDrag(ev, g.dataset.nodeId));
      g.addEventListener("click", ev => {
        if (dragMoved) return;
        ev.stopPropagation();
        selectItem({ kind: "node", id: g.dataset.nodeId });
      });
    });
    svg.querySelectorAll("[data-edge-id]").forEach(g => {
      g.addEventListener("click", ev => {
        ev.stopPropagation();
        selectItem({ kind: "edge", id: g.dataset.edgeId });
      });
    });
  }

  function selectItem(sel) {
    state.selection = sel;
    state.sidebarTab = "inspector";
    state.highlightNodes.clear();
    const cites = citationsForSelection();
    if (cites.length > 0 && cites[0].chapter) {
      focusCitation(cites[0]);
    } else {
      renderAll();
    }
  }

  function citationsForSelection() {
    const { nodes, edges } = filteredGraph();
    if (state.selection) {
      if (state.selection.kind === "node") {
        const node = nodes.find(n => n.id === state.selection.id);
        return node ? node.citations : [];
      }
      if (state.selection.kind === "edge") {
        const edge = edges.find(e => e.id === state.selection.id);
        return edge ? edge.citations : [];
      }
    }
    const qa = DATA.qa_pairs.find(q => q.id === state.activeQaId);
    return qa ? qa.citations : [];
  }

  function focusCitation(cite) {
    if (!cite || !cite.chapter) return;
    const chKey = String(cite.chapter);
    if (DATA.chapters[chKey]) state.activeChapter = chKey;
    state.focusedCite = { chapter: cite.chapter, char_start: cite.char_start, char_end: cite.char_end };
    renderAll();
    requestAnimationFrame(() => {
      const target = document.querySelector(".doc-line.flash") || document.querySelector("mark.cite-mark.focused");
      if (target) target.scrollIntoView({ behavior: "smooth", block: "center" });
    });
  }

  function renderReader() {
    const activeCites = citationsForSelection();
    const countsByCh = new Map();
    for (const c of activeCites) {
      if (c.chapter) countsByCh.set(String(c.chapter), (countsByCh.get(String(c.chapter)) || 0) + 1);
    }

    const tabs = document.getElementById("chapter-tabs");
    const chKeys = Object.keys(DATA.chapters).sort((a, b) => Number(a) - Number(b));
    tabs.innerHTML = chKeys.map(k => {
      const count = countsByCh.get(k) || 0;
      return `<button type="button" class="ch-tab ${k === state.activeChapter ? "active" : ""}" data-ch="${k}">
        Ch. ${k}${count ? `<span class="ch-badge">${count}</span>` : ""}
      </button>`;
    }).join("");
    tabs.querySelectorAll(".ch-tab").forEach(btn => {
      btn.addEventListener("click", () => {
        state.activeChapter = btn.dataset.ch;
        renderReader();
      });
    });

    const ch = DATA.chapters[state.activeChapter];
    if (!ch) return;
    const text = ch.text;
    const chCites = activeCites.filter(c => String(c.chapter) === state.activeChapter);

    // Minimap
    const mini = document.getElementById("minimap-bar");
    document.getElementById("minimap-summary").textContent =
      `Chapter ${ch.number}: ${ch.title} — ${chCites.length} highlighted citation${chCites.length === 1 ? "" : "s"}`;
    document.getElementById("reader-span-info").textContent = state.focusedCite && String(state.focusedCite.chapter) === state.activeChapter
      ? `Focused chars ${state.focusedCite.char_start}–${state.focusedCite.char_end}`
      : `${text.length.toLocaleString()} chars · ${ch.revision_id.slice(0, 22)}…`;

    mini.innerHTML = chCites.map((c, idx) => {
      const left = (c.char_start / Math.max(1, text.length)) * 100;
      const width = Math.max(0.6, ((c.char_end - c.char_start) / Math.max(1, text.length)) * 100);
      const isFoc = state.focusedCite && state.focusedCite.char_start === c.char_start && state.focusedCite.char_end === c.char_end;
      return `<div class="minimap-mark ${isFoc ? "focused" : ""}" data-cidx="${idx}" style="left:${left.toFixed(2)}%;width:${width.toFixed(2)}%" title="Jump to Ch. ${c.chapter} (${c.byte_start}–${c.byte_end} B)"></div>`;
    }).join("");
    mini.querySelectorAll(".minimap-mark").forEach(el => {
      el.addEventListener("click", ev => {
        ev.stopPropagation();
        focusCitation(chCites[Number(el.dataset.cidx)]);
      });
    });

    // Render lines with inline citation marks
    const lines = text.split("\\n");
    let offset = 0;
    const html = [];
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      const lStart = offset;
      const lEnd = offset + line.length;
      offset = lEnd + 1;
      const overlapping = chCites.filter(c => c.char_end > lStart && c.char_start < lEnd);
      const isFlash = state.focusedCite && String(state.focusedCite.chapter) === state.activeChapter &&
        state.focusedCite.char_end > lStart && state.focusedCite.char_start < lEnd;

      let rendered = "";
      if (overlapping.length === 0) {
        rendered = esc(line) || "&nbsp;";
      } else {
        // Merge/clamp highlight ranges onto this line
        const segs = overlapping.map(c => ({
          s: Math.max(0, c.char_start - lStart),
          e: Math.min(line.length, c.char_end - lStart),
          foc: state.focusedCite && state.focusedCite.char_start === c.char_start && state.focusedCite.char_end === c.char_end,
          cite: c,
        })).sort((a, b) => a.s - b.s);
        let cur = 0;
        for (const seg of segs) {
          if (seg.s > cur) rendered += esc(line.slice(cur, seg.s));
          const start = Math.max(cur, seg.s);
          if (seg.e > start) {
            rendered += `<mark class="cite-mark ${seg.foc ? "focused" : ""}" title="Bytes ${seg.cite.byte_start}–${seg.cite.byte_end}">${esc(line.slice(start, seg.e))}</mark>`;
            cur = seg.e;
          }
        }
        if (cur < line.length) rendered += esc(line.slice(cur));
      }
      html.push(`<div class="doc-line ${isFlash ? "flash" : ""}" data-line="${i + 1}"><span class="line-no">${i + 1}</span><span class="line-txt">${rendered}</span></div>`);
    }
    document.getElementById("reader-body").innerHTML = html.join("");
  }

  function renderCitationsList(citations) {
    if (!citations || citations.length === 0) {
      return `<p class="muted tiny">No direct quote spans attached.</p>`;
    }
    return `<ul class="evidence-list">${citations.map((c, idx) => `
      <li>
        <button type="button" class="evidence-btn" data-cite-json="${esc(JSON.stringify(c))}">
          <span class="evidence-meta">
            <span>Ch. ${c.chapter ?? "?"} · bytes ${c.byte_start}–${c.byte_end}</span>
            <span>Jump ↗</span>
          </span>
          <span class="evidence-quote">“${esc(c.quote.length > 220 ? c.quote.slice(0, 219) + "…" : c.quote)}”</span>
        </button>
      </li>
    `).join("")}</ul>`;
  }

  function renderSteps(steps) {
    if (!steps || steps.length === 0) return "";
    return steps.map(s => `
      <div class="proof-step">
        <div class="proof-rule">${esc(s.rule_id)}</div>
        <div><strong>${esc(s.conclusion.subject)}</strong> <code>${esc(s.conclusion.predicate)}</code> <strong>${esc(s.conclusion.object)}</strong></div>
        ${(s.premises || []).map(p => `<div class="proof-premise">← ${esc(p.subject)} <code>${esc(p.predicate)}</code> ${esc(p.object)}</div>`).join("")}
      </div>
    `).join("");
  }

  function renderSidebar() {
    document.getElementById("qa-count").textContent = String(DATA.qa_pairs.length);
    document.getElementById("tab-qa").classList.toggle("active", state.sidebarTab === "qa");
    document.getElementById("tab-inspector").classList.toggle("active", state.sidebarTab === "inspector");
    const box = document.getElementById("sidebar-scroll");

    if (state.sidebarTab === "qa") {
      box.innerHTML = DATA.qa_pairs.map(qa => `
        <article class="qa-card ${qa.id === state.activeQaId ? "active" : ""}" data-qa-id="${esc(qa.id)}">
          <div class="qa-head">
            <span class="badge b-teal">${esc(qa.capability)}</span>
            <span class="help-tip" tabindex="0" data-tip="${esc(qa.capability_tip)}">?</span>
          </div>
          <p class="qa-q">${esc(qa.question)}</p>
          <p class="qa-a">${esc(qa.answer)}</p>
          <div class="qa-why">${esc(qa.why_it_matters)}</div>
          <div class="qa-actions">
            <button type="button" class="btn primary qa-inspect-btn" data-qa-id="${esc(qa.id)}">
              Inspect at Ch. ${qa.target.chapter} →
            </button>
            <span class="tiny muted mono">${qa.citations.length} verified citation${qa.citations.length === 1 ? "" : "s"}</span>
          </div>
          ${qa.id === state.activeQaId && qa.steps.length ? `<div class="subhead">Derivation Trace</div>${renderSteps(qa.steps)}` : ""}
          ${qa.id === state.activeQaId && qa.citations.length ? `<div class="subhead">Supporting Novel Citations</div>${renderCitationsList(qa.citations)}` : ""}
        </article>
      `).join("");
      box.querySelectorAll(".qa-inspect-btn").forEach(btn => {
        btn.addEventListener("click", () => activateQa(btn.dataset.qaId));
      });
    } else {
      const { snap, reason, nodes, edges, nodeMap } = filteredGraph();
      if (!state.selection) {
        box.innerHTML = `<p class="muted" style="margin-top:16px">Click any node or edge on the graph canvas to inspect its Drammar class, typed attributes, proof steps, and verbatim novel citations — or choose a showcase from the <strong>Reasoning Q&amp;A</strong> tab.</p>`;
      } else if (state.selection.kind === "node") {
        const node = nodeMap.get(state.selection.id);
        if (!node) {
          box.innerHTML = `<p class="muted">This entity is not yet visible at ${esc(snap.label)}. Scrub forward on the Info Horizon bar to see when it enters the graph.</p>`;
        } else {
          const ci = classInfo(node.class_id);
          const inferredTypes = reason.inferred_types[node.id] || [];
          const eqCls = reason.equality_classes.find(c => c.members.includes(node.id));
          const incident = edges.filter(e => e.source === node.id || e.target === node.id);
          const attrEntries = Object.entries(node.attributes || {});
          box.innerHTML = `
            <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px">
              <div>
                <h3 style="margin:0;font-size:15px">${esc(node.name)}</h3>
                <div class="tiny muted mono">${esc(node.role_id)}</div>
              </div>
              <span class="badge b-blue" style="color:${ci.color};border-color:${ci.color}66">${esc(node.class_id)}</span>
            </div>
            ${eqCls ? `<div class="qa-why" style="margin-top:8px;border-left-color:#c084fc;background:rgba(192,132,252,0.1)">
              <strong style="color:#c084fc">Reviewed SameAs Equivalence Active</strong><br>
              Members: ${esc(eqCls.member_names.join(" ≡ "))}<br>
              ${eqCls.support ? `<span class="tiny">${esc(eqCls.support.rationale)}</span>` : ""}
            </div>` : ""}
            <div class="stat-grid">
              <div class="stat-box"><span>Info Horizon</span><strong>${esc(node.info_horizon.slice(0, 10))}</strong></div>
              <div class="stat-box"><span>Citations</span><strong>${node.citations.length}</strong></div>
            </div>
            ${attrEntries.length ? `<div class="subhead">Typed DatatypeProperty Attributes <span class="help-tip" tabindex="0" data-tip="Validated against ExtractionSchema AttributeRules and used by signed/range reasoning (e.g. onto:region != comparisons).">?</span></div>
              <div class="stat-grid">${attrEntries.map(([k, v]) => `<div class="stat-box"><span>${esc(k)}</span><strong>${esc(JSON.stringify(v))}</strong></div>`).join("")}</div>` : ""}
            ${inferredTypes.length ? `<div class="subhead">Inferred Superclasses (SubClassOf)</div><div style="display:flex;gap:5px;flex-wrap:wrap">${inferredTypes.map(t => `<span class="badge b-teal">${esc(t)}</span>`).join("")}</div>` : ""}
            <div class="subhead">Connected Edges (${incident.length})</div>
            <ul class="evidence-list">${incident.map(e => {
              const otherId = e.source === node.id ? e.target : e.source;
              const other = nodeMap.get(otherId);
              const dir = e.source === node.id ? "→" : "←";
              return `<li><button type="button" class="evidence-btn" data-jump-edge="${esc(e.id)}">
                <span class="evidence-meta"><span>${dir} ${esc(e.predicate)}</span><span>${e.inferred ? "★ inferred" : "observed"}</span></span>
                <span class="evidence-quote">${esc(other ? other.name : otherId)}</span>
              </button></li>`;
            }).join("")}</ul>
            <div class="subhead">Evidence Citations (${node.citations.length})</div>
            ${renderCitationsList(node.citations)}
          `;
        }
      } else if (state.selection.kind === "edge") {
        const edge = edges.find(e => e.id === state.selection.id);
        if (!edge) {
          box.innerHTML = `<p class="muted">This edge is not active at ${esc(snap.label)} with the current toggles.</p>`;
        } else {
          const sNode = nodeMap.get(edge.source);
          const tNode = nodeMap.get(edge.target);
          box.innerHTML = `
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
              <h3 style="margin:0;font-size:14.5px;font-family:var(--mono)">${esc(edge.predicate)}</h3>
              <span class="badge ${edge.inferred ? "b-teal" : (edge.polarity === "negative" ? "b-red" : (edge.epistemic_world !== "world" ? "b-violet" : "b-blue"))}">
                ${edge.inferred ? "inferred" : (edge.epistemic_world !== "world" ? edge.epistemic_world : edge.polarity)}
              </span>
            </div>
            <div class="endpoint-flow">
              <button type="button" class="endpoint" data-jump-node="${esc(edge.source)}">
                <small>subject</small><strong>${esc(sNode ? sNode.name : edge.source)}</strong>
                <span class="mono tiny muted">${esc(sNode ? sNode.class_id : "")}</span>
              </button>
              <span style="color:var(--accent);font-weight:700">→</span>
              <button type="button" class="endpoint" data-jump-node="${esc(edge.target)}">
                <small>object</small><strong>${esc(tNode ? tNode.name : edge.target)}</strong>
                <span class="mono tiny muted">${esc(tNode ? tNode.class_id : "")}</span>
              </button>
            </div>
            ${edge.inferred ? `
              <div class="stat-grid">
                <div class="stat-box"><span>Derived By</span><strong>${esc(edge.rule_id)}</strong></div>
                <div class="stat-box"><span>Leaf Citations</span><strong>${edge.citations.length}</strong></div>
              </div>
              <div class="subhead">Proof Derivation Tree <span class="help-tip" tabindex="0" data-tip="Exact GestaltDB Datalog proof witness tracing every derived edge back to approved base facts and their byte-verified quotes.">?</span></div>
              ${renderSteps(edge.steps)}
            ` : `
              <div class="stat-grid">
                <div class="stat-box"><span>Story Valid Time</span><strong>${esc(edge.valid_start)}${edge.valid_end ? " .. " + esc(edge.valid_end) : " .. ∞"}</strong></div>
                <div class="stat-box"><span>Info Horizon</span><strong>${esc(edge.info_horizon.slice(0, 10))}</strong></div>
                <div class="stat-box"><span>Epistemic World</span><strong>${esc(edge.epistemic_world)}</strong></div>
                <div class="stat-box"><span>Polarity</span><strong>${esc(edge.polarity)}</strong></div>
              </div>
            `}
            <div class="subhead">Byte-Verified Novel Citations (${edge.citations.length})</div>
            ${renderCitationsList(edge.citations)}
          `;
        }
      }
    }

    // Bind citation jumps & cross-navigation buttons
    box.querySelectorAll("[data-cite-json]").forEach(btn => {
      btn.addEventListener("click", () => focusCitation(JSON.parse(btn.dataset.citeJson)));
    });
    box.querySelectorAll("[data-jump-node]").forEach(btn => {
      btn.addEventListener("click", () => selectItem({ kind: "node", id: btn.dataset.jumpNode }));
    });
    box.querySelectorAll("[data-jump-edge]").forEach(btn => {
      btn.addEventListener("click", () => selectItem({ kind: "edge", id: btn.dataset.jumpEdge }));
    });
  }

  function activateQa(qaId) {
    const qa = DATA.qa_pairs.find(q => q.id === qaId);
    if (!qa) return;
    state.activeQaId = qa.id;
    const idx = DATA.snapshots.findIndex(s => s.chapter === qa.target.chapter);
    if (idx >= 0) state.snapIdx = idx;
    state.useEq = Boolean(qa.target.use_equality);
    state.showInferred = Boolean(qa.target.show_inferred);
    state.showEpistemic = Boolean(qa.target.show_epistemic);
    document.getElementById("toggle-eq").checked = state.useEq;
    document.getElementById("toggle-inf").checked = state.showInferred;
    document.getElementById("toggle-epi").checked = state.showEpistemic;
    syncSwitchPills();

    state.highlightNodes = new Set(qa.target.highlight_nodes || []);
    if (qa.target.select_edge_id) {
      state.selection = { kind: "edge", id: qa.target.select_edge_id };
    } else if (qa.target.select_node_id) {
      state.selection = { kind: "node", id: qa.target.select_node_id };
    } else {
      state.selection = null;
    }
    if (qa.citations && qa.citations.length > 0) {
      focusCitation(qa.citations[0]);
    } else {
      renderAll();
    }
  }

  function syncSwitchPills() {
    document.getElementById("pill-eq").classList.toggle("on", state.useEq);
    document.getElementById("pill-inf").classList.toggle("on", state.showInferred);
    document.getElementById("pill-epi").classList.toggle("on", state.showEpistemic);
  }

  function renderAll() {
    renderMilestones();
    renderLayerFilters();
    renderGraph();
    renderReader();
    renderSidebar();
  }

  // Pan, zoom, and node dragging on SVG canvas
  const svg = document.getElementById("graph-svg");
  let dragNodeId = null, panning = false, dragStart = null, vbStart = null, dragMoved = false;

  function clientToSvg(clientX, clientY) {
    const rect = svg.getBoundingClientRect();
    return {
      x: state.viewBox.x + ((clientX - rect.left) / rect.width) * state.viewBox.w,
      y: state.viewBox.y + ((clientY - rect.top) / rect.height) * state.viewBox.h,
    };
  }
  function startNodeDrag(ev, nodeId) {
    ev.stopPropagation();
    dragNodeId = nodeId;
    dragMoved = false;
    dragStart = clientToSvg(ev.clientX, ev.clientY);
  }
  svg.addEventListener("mousedown", ev => {
    if (dragNodeId) return;
    panning = true;
    dragMoved = false;
    dragStart = { x: ev.clientX, y: ev.clientY };
    vbStart = { ...state.viewBox };
  });
  window.addEventListener("mousemove", ev => {
    if (dragNodeId) {
      const pt = clientToSvg(ev.clientX, ev.clientY);
      if (Math.hypot(pt.x - dragStart.x, pt.y - dragStart.y) > 3) dragMoved = true;
      state.positions.set(dragNodeId, pt);
      renderGraph();
    } else if (panning && vbStart) {
      const rect = svg.getBoundingClientRect();
      const dx = ((ev.clientX - dragStart.x) / rect.width) * vbStart.w;
      const dy = ((ev.clientY - dragStart.y) / rect.height) * vbStart.h;
      if (Math.hypot(dx, dy) > 2) dragMoved = true;
      state.viewBox.x = vbStart.x - dx;
      state.viewBox.y = vbStart.y - dy;
      svg.setAttribute("viewBox", `${state.viewBox.x} ${state.viewBox.y} ${state.viewBox.w} ${state.viewBox.h}`);
    }
  });
  window.addEventListener("mouseup", () => { dragNodeId = null; panning = false; });
  svg.addEventListener("wheel", ev => {
    ev.preventDefault();
    const factor = ev.deltaY > 0 ? 1.12 : 0.89;
    const pt = clientToSvg(ev.clientX, ev.clientY);
    const nw = Math.max(420, Math.min(2600, state.viewBox.w * factor));
    const nh = Math.max(240, Math.min(1600, state.viewBox.h * factor));
    state.viewBox.x = pt.x - ((pt.x - state.viewBox.x) * (nw / state.viewBox.w));
    state.viewBox.y = pt.y - ((pt.y - state.viewBox.y) * (nh / state.viewBox.h));
    state.viewBox.w = nw;
    state.viewBox.h = nh;
    svg.setAttribute("viewBox", `${state.viewBox.x} ${state.viewBox.y} ${state.viewBox.w} ${state.viewBox.h}`);
  }, { passive: false });
  svg.addEventListener("click", () => {
    if (dragMoved) return;
    state.selection = null;
    state.highlightNodes.clear();
    renderAll();
  });

  // Floating edge-aware tooltip controller
  const tipEl = document.getElementById("floating-tooltip");
  function showTip(target) {
    const text = target.getAttribute("data-tip");
    if (!text) return;
    tipEl.textContent = text;
    tipEl.classList.add("visible");
    const r = target.getBoundingClientRect();
    const tw = tipEl.offsetWidth || 280, th = tipEl.offsetHeight || 60;
    let left = r.left + r.width / 2 - tw / 2;
    left = Math.max(10, Math.min(window.innerWidth - tw - 10, left));
    let top = r.bottom + 8;
    if (top + th > window.innerHeight - 10) top = Math.max(10, r.top - th - 8);
    tipEl.style.left = `${left}px`;
    tipEl.style.top = `${top}px`;
  }
  function hideTip() { tipEl.classList.remove("visible"); }
  document.addEventListener("mouseover", ev => {
    const t = ev.target.closest?.(".help-tip[data-tip]");
    if (t) showTip(t);
  });
  document.addEventListener("mouseout", ev => {
    if (ev.target.closest?.(".help-tip[data-tip]")) hideTip();
  });
  document.addEventListener("focusin", ev => {
    const t = ev.target.closest?.(".help-tip[data-tip]");
    if (t) showTip(t);
  });
  document.addEventListener("focusout", ev => {
    if (ev.target.closest?.(".help-tip[data-tip]")) hideTip();
  });

  // Static controls
  document.getElementById("toggle-eq").addEventListener("change", ev => {
    state.useEq = ev.target.checked; syncSwitchPills(); renderAll();
  });
  document.getElementById("toggle-inf").addEventListener("change", ev => {
    state.showInferred = ev.target.checked; syncSwitchPills(); renderAll();
  });
  document.getElementById("toggle-epi").addEventListener("change", ev => {
    state.showEpistemic = ev.target.checked; syncSwitchPills(); renderAll();
  });
  document.getElementById("search-input").addEventListener("input", ev => {
    state.search = ev.target.value; renderGraph();
  });
  document.getElementById("tab-qa").addEventListener("click", () => {
    state.sidebarTab = "qa"; renderSidebar(); renderReader();
  });
  document.getElementById("tab-inspector").addEventListener("click", () => {
    state.sidebarTab = "inspector"; renderSidebar();
  });
  document.getElementById("btn-fit").addEventListener("click", () => {
    state.viewBox = { x: -30, y: -20, w: 1240, h: 660 }; renderGraph();
  });
  document.getElementById("btn-reset-layout").addEventListener("click", () => {
    computeDefaultLayout(); state.viewBox = { x: -30, y: -20, w: 1240, h: 660 }; renderGraph();
  });
  document.getElementById("open-guide-btn").addEventListener("click", () => {
    document.getElementById("guide-modal").classList.add("open");
  });
  document.getElementById("close-guide-btn").addEventListener("click", () => {
    document.getElementById("guide-modal").classList.remove("open");
  });
  document.getElementById("guide-modal").addEventListener("click", ev => {
    if (ev.target.id === "guide-modal") ev.target.classList.remove("open");
  });

  document.getElementById("guide-meta").textContent =
    `Corpus: 15 chapters (${DATA.meta.chunks} chunks, SHA-256 ${DATA.meta.novel_sha256.slice(0, 12)}…) · ` +
    `Ontology: ${DATA.meta.ontology_classes} classes, ${DATA.meta.ontology_properties} properties (${DATA.meta.native_compiled_rules} native rules) · ` +
    `Synthesis: ${DATA.meta.synthesis_claim_id.slice(0, 26)}…`;

  computeDefaultLayout();
  renderAll();
})();
</script>
</body>
</html>
"""
