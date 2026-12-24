"""A model-free enricher for an explicitly supplied folder listing."""

from synirmos.enrichment import Enricher


def enrich():
    out = Enricher("project:apollo", "snapshot:42")
    folder = out.entity("Folder", key="src", evidence="tree:src")
    file = out.entity(
        "File", key="src/main.py", evidence="entry:src/main.py", metadata={"language": "python"}
    )
    out.relate(folder, "CONTAINS", file, evidence="entry:src/main.py")
    return out.finish()


if __name__ == "__main__":
    batch = enrich()
    paths = {item.id: item.key for item in batch.entities}
    for edge in batch.relations:
        print(paths[edge.source], edge.predicate, paths[edge.target])
