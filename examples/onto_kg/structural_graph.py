"""Run the S0 merge fixture through joint AST/Git parsing and native Cypher."""

from pathlib import Path
from tempfile import TemporaryDirectory

from synirmos import KnowledgeBase

from .reference_workloads import AT, repository, repository_ast, repository_changes


def main(root: Path):
    source = repository(root / "repo")
    changes = repository_changes(source)
    syntax, capture = repository_ast(source, with_capture=True)
    with KnowledgeBase.open(root / "knowledge") as kb:
        kb.ingest(changes, observed_at=AT)
        kb.ingest(syntax, capture=capture)
        result = kb.cypher(
            "MATCH (c:Commit)-[:HAS_CHANGE]->(d:Change)-[:NEW_VERSION]->(v:FileVersion)"
            "-[:OF_FILE]->(f:File) "
            "MATCH (v)-[:DEFINES]->(s:Class) MATCH (p:Chunk)-[:PART_OF]->(s) "
            "WHERE c.sha = $sha RETURN f.path AS path, s.name AS symbol, p.text AS quote",
            params={"sha": source["merge"]},
        )
    return result.records


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        print(main(Path(temp)))
