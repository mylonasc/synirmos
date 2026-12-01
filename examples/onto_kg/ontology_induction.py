"""Offline #46 walkthrough: propose, stage, review and compile an ontology delta.

Run from the checkout: uv run python examples/onto_kg/ontology_induction.py
The model reply and authenticated scope are fixtures, not live services.
"""

import json
from datetime import UTC, datetime, timedelta

from synirmos.core.contracts import ArtifactSpec, SourceKey, json_fingerprint
from synirmos.core.documents import SourceSpan, TextDocument
from synirmos.core.extraction import ExtractionSubject
from synirmos.core.graph import ApprovalStatus, GraphScope, SnapshotPin, Visibility
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.processing.ontology.compiler import compile_schema
from synirmos.processing.ontology.induction import CorpusPassage, run_induction
from synirmos.processing.ontology.induction_review import (
    InductionReview,
    TermDecision,
    prepare_induced_release,
    stage_induction,
)
from synirmos.processing.ontology.models import OntologyClass
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.sources.text_document import capture_text


def main() -> None:
    now = datetime(2026, 12, 1, tzinfo=UTC)
    timing = RevisionTiming(valid=ValidInterval(start=now), observed_at=now, info_horizon=now)
    source = "fixture:papers"
    text = "Method X was first proposed in 2020."
    captured = capture_text(
        text,
        document=TextDocument(key=SourceKey(source_instance=source, native_key="method-x")),
        timing=timing,
        media_type="text/plain",
    )
    subject = ExtractionSubject(
        revision=captured.revision,
        text=text,
        span=SourceSpan(
            revision_id=captured.revision.revision_id,
            content=captured.revision.content,
            start=0,
            end=len(captured.data),
        ),
        visibility=Visibility(
            source_instance=source,
            collection_ids=("papers",),
            approval=ApprovalStatus.APPROVED,
            timing=timing,
        ),
    )
    registry, _ = OntologyRegistry(updated_at=now).register_class(
        OntologyClass(class_id="onto:method", name="Method", definition="A research technique."),
        at=now,
    )
    release = registry.release("v1", at=now, created_by="demo reviewer")
    fingerprint = json_fingerprint("offline fixture")
    release_id = "fixture:release:v1"
    scope = GraphScope(
        principal_id="demo reviewer",
        authorization_fingerprint=fingerprint,
        source_instances=(source,),
        collection_ids=("papers",),
        snapshot=SnapshotPin(
            database_id="fixture",
            snapshot_id="one",
            provenance_fingerprint=fingerprint,
            graph_profile_fingerprint=fingerprint,
            point=ReadPoint(valid_time=now, info_horizon=now),
            ontology_release=release_id,
        ),
    )
    spec = ArtifactSpec(
        implementation="fixture:script", implementation_version="1", config_fingerprint=fingerprint
    )

    def scripted_reply(request: str, _reply_bytes: int) -> bytes:
        assert json.loads(request)["passages"][0]["text"] == text
        return b"""{"proposals":[
          {"kind":"class","name":"Date","definition":"Calendar date or year",
           "citations":[{"passage":0,"quote":"2020"}]},
          {"kind":"property","name":"proposed in","definition":"When a method was proposed",
           "domains":["onto:method"],"ranges":["Date"],
           "citations":[{"passage":0,"quote":"Method X was first proposed in 2020"}]}
        ]}"""

    run = run_induction(
        (CorpusPassage(subject, captured.data),),
        scope=scope,
        release=release,
        release_id=release_id,
        model=spec,
        prompt=spec,
        propose=scripted_reply,
    )
    stage = stage_induction(run, base=release, activation_id=release_id)
    for item in stage.run.proposals:
        print(f"{item.kind}: {item.name} — {item.evidence[0].quote}")
    # Explicit decisions supplied by the fixture reviewer, not by the model.
    review = InductionReview(
        stage_fingerprint=stage.fingerprint,
        reviewer="demo reviewer",
        reviewed_at=now,
        decisions=(
            TermDecision(proposal=0, outcome="approve", rationale="Calendar year is explicit"),
            TermDecision(proposal=1, outcome="approve", rationale="The text dates the proposal"),
        ),
    )
    next_release = prepare_induced_release(
        stage,
        review,
        current=release,
        activation_id=release_id,
        version="v2",
        at=now + timedelta(days=1),
    )
    before, after = compile_schema(release), compile_schema(next_release.release)
    assert "onto:proposed_in" not in before.allowed_predicates
    assert "onto:proposed_in" in after.allowed_predicates
    print(f"Schema: {before.fingerprint} -> {after.fingerprint}")
    print(f"Review lineage: {next_release.lineage.fingerprint}")


if __name__ == "__main__":
    main()
