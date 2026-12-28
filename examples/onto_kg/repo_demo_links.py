"""Link explicit documentation tags to exact, unambiguous code definitions."""

import re
from collections.abc import Mapping
from dataclasses import replace

from synirmos.core.contracts import ArtifactSpec, json_fingerprint
from synirmos.core.documents import SourceSpan
from synirmos.enrichment import Enricher, Enrichment, Entity
from synirmos.sources.text_document import CapturedDocument

SYMBOL_LABELS = ("Class", "Function", "Method", "Interface", "TypeAlias")
_TAG = re.compile(rb"(?<!`)(`{1,2})(?:~)?([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)(?:\(\))?\1(?!`)")


def index_symbols(batch: Enrichment, aliases: dict[str, dict[str, Entity]]) -> None:
    """Index aliases for resolution only; graph IDs remain version-addressed."""
    for entity in batch.entities:
        if entity.label not in SYMBOL_LABELS:
            continue
        props = entity.metadata.to_dict()
        names = {props["name"], props["qualname"], props["qualified_name"]}
        for name in names:
            aliases.setdefault(name, {})[entity.id] = entity


def link_docs(
    source: CapturedDocument, batch: Enrichment, aliases: Mapping[str, Mapping[str, Entity]]
) -> Enrichment:
    """Resolve explicit inline tags only; leave ambiguous or prose matches untouched."""
    out = Enricher.for_document(source.revision, source.data)
    sections = {entity.id: entity for entity in batch.entities if entity.label == "Section"}
    targets: dict[str, Entity] = {}
    linked = 0
    omitted = False
    for passage in batch.passages:
        owner = sections.get(passage.owner)
        span = getattr(passage, "span", None)
        if owner is None or span is None:
            continue
        for match in _TAG.finditer(source.data, span.start, span.end):
            tag = match[2].decode("ascii")
            choices = aliases.get(tag, {})
            if len(choices) != 1 or tag.startswith("_"):
                continue
            if linked == 128:
                omitted = True
                break
            target = next(iter(choices.values()))
            props = target.metadata.to_dict()
            targets[target.id] = target
            out.entity(
                owner.label,
                key=owner.key,
                metadata=owner.metadata.to_dict(),
                evidence=owner.evidence,
            )
            out.entity(
                target.label, key=target.key, metadata=props, evidence=f"code-symbol:{target.id}"
            )
            out.relate(
                owner.id,
                "MENTIONS_SYMBOL",
                target.id,
                key=tag,
                evidence=SourceSpan(
                    revision_id=span.revision_id,
                    content=span.content,
                    start=match.start(2),
                    end=match.end(2),
                ),
                metadata={
                    "tag": tag,
                    "symbol": props["qualified_name"],
                    "target_path": props["path"],
                    "path": source.revision.document.key.native_key,
                    "source_kind": "docs",
                    "language": passage.metadata.to_dict()["language"],
                },
            )
            linked += 1
        if omitted:
            break
    links = out.finish()
    return replace(
        batch,
        entities=(*batch.entities, *(entity for entity in links.entities if entity.id in targets)),
        relations=(*batch.relations, *links.relations),
        diagnostics=(*batch.diagnostics, *(("symbol-link-limit",) if omitted else ())),
        parser_artifact=ArtifactSpec(
            implementation="examples.onto_kg.repo_demo_links.link_docs",
            implementation_version="1",
            config_fingerprint=json_fingerprint(
                [
                    batch.parser_artifact.fingerprint if batch.parser_artifact else None,
                    sorted(targets),
                ]
            ),
        ),
    )
