"""A model-free enricher for an explicitly supplied folder listing."""

from synirmos.enrichment import parse_enriched


def parse_listing(entries, out):
    for directory, path, language in entries:
        folder = out.entity("Folder", key=directory, evidence=f"tree:{directory}")
        file = out.entity(
            "File", key=path, evidence=f"entry:{path}", metadata={"language": language}
        )
        out.relate(folder, "CONTAINS", file, evidence=f"entry:{path}")


if __name__ == "__main__":
    listing = iter([("src", "src/main.py", "python"), ("src", "src/tools.py", "python")])
    batch = parse_enriched(
        listing, parse_listing, source_instance="project:apollo", revision_id="snapshot:42"
    )
    paths = {item.id: item.key for item in batch.entities}
    for edge in batch.relations:
        print(paths[edge.source], edge.predicate, paths[edge.target])
