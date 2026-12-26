"""Small, commit-pinned tool set for the repository intelligence example."""

import argparse
import json
import os
from datetime import datetime
from functools import partial
from pathlib import Path
from threading import Lock
from typing import Literal

from langchain_core.tools import tool

from synirmos.integrations.qa_agent import ask, create_qa_agent, hybrid_search_tool, tool_result

from .repo_demo import _cite, _load, _open, read_lines, related, search, snapshot_info
from .repo_demo_models import openai_chat

Shape = Literal["symbols", "docs_to_symbols", "docs_to_modules"]
Predicate = Literal["DOCUMENTS", "DEFINES", "CONTAINS", "OF_FILE", "MENTIONS_SYMBOL"]


def graph_query(
    workspace: Path,
    shape: Shape,
    *,
    name: str | None = None,
    path: str | None = None,
    limit: int = 8,
) -> dict:
    """Compile one allowlisted Cypher shape and bind values, never interpolate user text."""
    manifest = _load(workspace)
    commit = manifest.get("graph_commit")
    if commit is None:
        raise ValueError("Rebuild this snapshot to use text-to-Cypher and symbol linking")
    if type(limit) is not int or not 1 <= limit <= 16:
        raise ValueError("Use a query limit between 1 and 16")
    if any(value is not None and len(value) > 1000 for value in (name, path)):
        raise ValueError("Name and path filters must be at most 1000 characters")
    params: dict = {}
    if shape == "symbols":
        match = "MATCH (n)"
        terms = ["n.source_kind = 'code'", "n.qualified_name IS NOT NULL"]
        name_term = "(n.name = $name OR n.qualified_name = $name)"
        path_term = "n.path = $path"
        projection = "n.id AS entity_id, n.name AS name, n.qualified_name AS qualified_name, n.path AS path, n.line AS line, labels(n) AS labels"
    elif shape == "docs_to_symbols":
        match = "MATCH (s:Section)-[r:MENTIONS_SYMBOL]->(n)"
        terms = []
        name_term = "(n.name = $name OR n.qualified_name = $name OR r.tag = $name)"
        path_term = "r.path = $path"
        projection = "r.id AS edge_id, n.id AS entity_id, s.id AS section_id, s.heading AS heading, r.path AS doc_path, r.tag AS tag, n.qualified_name AS qualified_name, n.path AS code_path"
    elif shape == "docs_to_modules":
        match = "MATCH (s:Section)-[r:DOCUMENTS]->(v:FileVersion)"
        terms = []
        name_term = "(r.module = $name OR s.heading = $name)"
        path_term = "r.path = $path"
        projection = "r.id AS edge_id, v.id AS entity_id, s.id AS section_id, s.heading AS heading, r.path AS doc_path, r.module AS module, v.path AS code_path"
    else:
        raise ValueError("Unknown query shape")
    if name:
        params["name"] = name
        terms.append(name_term)
    if path:
        params["path"] = path
        terms.append(path_term)
    where = " WHERE " + " AND ".join(terms) if terms else ""
    cypher = f"{match}{where} RETURN DISTINCT {projection} LIMIT {limit}"
    result = {"cypher": cypher, "parameters": params, "commit": manifest["commit"]}
    with _open(workspace, linked=True) as kb:
        if kb.index_status().graph_commit != commit:
            raise ValueError(
                "Graph changed since this snapshot was sealed; rebuild in a new directory"
            )
        rows = kb.cypher(cypher, params=params).records
        if kb.index_status().graph_commit != commit:
            raise ValueError("Graph changed during query; no results returned")
        result["rows"] = rows
        if rows:
            seeds = (
                {"relationship_ids": tuple(row["edge_id"] for row in rows[:2])}
                if "edge_id" in rows[0]
                else {"entity_ids": (rows[0]["entity_id"],)}
            )
            context = kb.retrieve(
                mode="graph",
                as_of=datetime.fromisoformat(manifest["indexed_at"]),
                hops=0,
                top_k=1,
                max_tokens=4600,
                **seeds,
            )
            result["subgraph"] = _cite(manifest, context.to_dict())
    return result


def make_repo_agent(workspace: Path, model, *, lock=None):
    scope = snapshot_info(workspace)
    guard = lock if lock is not None else Lock()

    def scoped(read, *args, **kwargs):
        with guard:
            return read(workspace, *args, **kwargs)

    @tool(response_format="content_and_artifact")
    def text_to_cypher(
        shape: Shape, name: str | None = None, path: str | None = None, limit: int = 8
    ) -> tuple[str, dict]:
        """Translate a graph question into one typed Cypher shape. symbols: exact symbol name
        or fully qualified name; path means source file. docs_to_symbols: documentation tags
        linked to exact code definitions; name means a symbol or tag and path means docs file.
        docs_to_modules: Sphinx module references; name means module or heading and path means
        docs file. Optional limit 1–16. Returns the actual Cypher, parameters, rows, and a
        cited neighborhood for the first matching target; use its IDs to expand other hits."""
        return tool_result(lambda: scoped(graph_query, shape, name=name, path=path, limit=limit))

    @tool(response_format="content_and_artifact")
    def related_entities(
        entity_id: str, predicate: Predicate | None = None, hops: Literal[1, 2] = 1
    ) -> tuple[str, dict]:
        """Get a bounded, cited graph neighborhood for a returned entity ID. Use MENTIONS_SYMBOL
        to follow documentation tags in either direction, DOCUMENTS for Sphinx modules, and
        DEFINES for definitions. Omit predicate to include all supported edge types."""
        return tool_result(
            lambda: scoped(
                related,
                entity_id,
                hops=hops,
                **({"predicates": (predicate,)} if predicate else {}),
            )
        )

    @tool(response_format="content_and_artifact")
    def read_source(path: str, start_line: int, end_line: int) -> tuple[str, dict]:
        """Read up to 80 original lines from a repo-relative path at this snapshot. Use a
        line range from a returned citation and include the resulting pinned URL in answers.
        Read only what you need; do not page through a whole file."""
        return tool_result(lambda: scoped(read_lines, path, start_line, end_line))

    hybrid = hybrid_search_tool(partial(scoped, search, mode="hybrid", expand=True))
    return create_qa_agent(
        model,
        [hybrid, text_to_cypher, related_entities, read_source],
        source=f"{scope['repository']} at Git commit {scope['commit']}",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("question")
    parser.add_argument("--model", default=os.getenv("REPO_CHAT_MODEL", "gpt-4o-mini"))
    args = parser.parse_args()
    print(
        json.dumps(
            ask(make_repo_agent(args.snapshot, openai_chat(args.model)), args.question), indent=2
        )
    )


if __name__ == "__main__":
    main()
