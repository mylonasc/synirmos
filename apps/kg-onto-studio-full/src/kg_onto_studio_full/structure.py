"""Source metadata and a cross-chapter projection of already approved links."""

from collections import defaultdict

from synirmos.core.contracts import contract_id
from synirmos.storage.document import NEXT_CHUNK, PART_OF
from synirmos.storage.mappings.resolved import MENTIONS


def captured_sections(added):
    return [
        {
            "id": contract_id("section", added.revision.revision_id, str(section.ordinal)),
            "heading": section.heading,
            "level": section.level,
            "start": section.span.start,
            "end": section.span.end,
        }
        for section in added.parsed.sections
    ]


def passage_tags(source):
    sections = source.get("sections", ())
    ids = [chunk["chunk_occurrence_id"] for chunk in source["chunks"]]
    return [
        {
            "id": ids[i],
            "previous": ids[i - 1] if i else None,
            "next": ids[i + 1] if i + 1 < len(ids) else None,
            "section_id": next(
                (
                    section["id"]
                    for section in sections
                    if section["start"] <= chunk["span"]["start"]
                    and chunk["span"]["end"] <= section["end"]
                ),
                None,
            ),
        }
        for i, chunk in enumerate(source["chunks"])
    ]


def approved_structure(result, individuals):
    """Only use records visible in this graph read, including both edge endpoints."""
    nodes = {
        entity.entity_id: (entity.labels[0], entity.properties.to_dict())
        for entity in result.entities
        if entity.labels in {("Document",), ("Section",), ("Chunk",)}
    }
    domain_ids = {entity.entity_id for entity in individuals}
    edges, mentions = [], []
    for edge in result.relationships:
        source, target, predicate = edge.source_id, edge.target_id, edge.predicate_id
        if predicate in {PART_OF, NEXT_CHUNK} and source in nodes and target in nodes:
            edges.append((source, predicate, target))
        if predicate == MENTIONS and source in nodes and target in domain_ids:
            mentions.append(edge)

    section_by_chunk = {
        source: target
        for source, predicate, target in edges
        if predicate == PART_OF and nodes[source][0] == "Chunk" and nodes[target][0] == "Section"
    }
    groups = defaultdict(lambda: defaultdict(set))
    for edge in mentions:
        chunk, individual = edge.source_id, edge.target_id
        section = section_by_chunk.get(chunk)
        fields = nodes[chunk][1]
        if section and nodes[section][1].get("heading") and fields.get("revision_id"):
            groups[individual, fields["revision_id"]][section].add(chunk)
    return {
        "nodes": [
            {"id": key, "kind": kind, **{k: v for k, v in fields.items() if k != "text"}}
            for key, (kind, fields) in nodes.items()
        ],
        "edges": edges,
        "cross_chapter": [
            {
                "entity_id": entity,
                "revision_id": revision,
                "sections": {section: sorted(chunks) for section, chunks in by_section.items()},
            }
            for (entity, revision), by_section in sorted(groups.items())
            if len(by_section) > 1
        ],
    }
