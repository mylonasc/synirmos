"""Read helpers for the explorer server: full-text search, native Cypher, browsing.

Every route is a read over one pinned snapshot. Cypher goes through
``KnowledgeBase.cypher`` which delegates to the GestaltDB native snapshot path
and rejects mutations; this module adds an explicit read-only guard, a row cap,
and a projection convention so result rows can be drawn as a graph:

- ``RETURN id(n) AS node_id, labels(n) AS node_labels`` draws nodes;
- ``RETURN id(a) AS src_id, type(r) AS predicate, id(b) AS dst_id`` draws edges.
"""

from __future__ import annotations

import json
import re
from bisect import bisect_right
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from time import perf_counter
from urllib.parse import quote

from synirmos import KnowledgeBase, Ontology
from synirmos.embeddings.hash import HashEmbeddings
from synirmos.parsing.ontology import (
    class_id_for_native,
    native_class_label,
    native_predicate_label,
)

from .build import build_report

MAX_ROWS = 500
_WRITE_CLAUSE = re.compile(
    r"\b(create|merge|delete|detach|set|remove|foreach|constraint|drop)\b", re.IGNORECASE
)
_GRAPH_ID = re.compile(r"[A-Za-z0-9:_.-]{1,256}")

# Passages own their text via PART_OF; the structural packs describe the rest.
_EXTRA_VOCABULARY: dict[str, str] = {
    "Chunk": (
        "An indexed text passage — a docstring, Markdown section, or module body — "
        "backing full-text and hybrid search."
    ),
    "Evidence": "Byte-grounded proof that links a node or edge to its exact source span.",
    "PART_OF": "Links a passage (Chunk) to the file version, symbol, or section that owns it.",
    "REFERENCES": "A syntactic link target found in a Markdown file version.",
}


def load_manifest(workspace: Path) -> dict:
    return build_report(workspace)


class SnapshotSession:
    """One open KnowledgeBase per snapshot; the server serializes access to it."""

    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace.resolve(strict=True)
        self.manifest = load_manifest(self.workspace)
        self.snapshot_id = sha256(json.dumps(self.manifest, sort_keys=True).encode()).hexdigest()
        self._ctx = None
        self._kb: KnowledgeBase | None = None

    def kb(self) -> KnowledgeBase:
        if self._kb is None:
            # The build's hash embeddings make the committed hybrid index queryable;
            # the structural ontology fingerprint is content-stable, so pins match.
            # Reopen the graph with the reservation the build actually used, so a
            # grown store stays fully readable here.
            self._ctx = KnowledgeBase.open(
                self.workspace / "kb",
                ontology=Ontology.structural(),
                embeddings=HashEmbeddings(dimension=32)
                if self.manifest.get("index_ready")
                else None,
                graph_map_size_bytes=self.manifest.get("graph_map_size_bytes"),
            )
            self._kb = self._ctx.__enter__()
        return self._kb

    def close(self) -> None:
        if self._kb is not None:
            self._ctx.__exit__(None, None, None)
            self._kb = None
            self._ctx = None


# --------------------------------------------------------------------------- summary
def summary(session: SnapshotSession) -> dict:
    manifest = session.manifest
    return {
        key: manifest.get(key)
        for key in (
            "repository",
            "kind",
            "github_url",
            "commit",
            "ref",
            "built_at",
            "embeddings",
            "index_ready",
            "commits_ingested",
            "counts",
            "gaps",
        )
    } | {"snapshot_id": session.snapshot_id, "graph": session.manifest.get("graph_summary", {})}


def vocabulary() -> tuple[list[dict], list[dict]]:
    """Ontology-backed label and predicate descriptions used for tooltips."""
    ontology = Ontology.structural()
    release = ontology.vocabulary
    domains = ontology.schema.domains.to_dict()
    ranges = ontology.schema.ranges.to_dict()
    labels = [
        {
            "name": native_class_label(cls.class_id),
            "definition": _EXTRA_VOCABULARY.get(
                native_class_label(cls.class_id), cls.definition or ""
            ),
        }
        for cls in release.classes
    ]
    predicates = [
        {
            "name": native_predicate_label(prop.property_id),
            "definition": _EXTRA_VOCABULARY.get(
                native_predicate_label(prop.property_id), prop.definition or ""
            ),
            "domains": [native_class_label(class_id_for_native(d)) for d in prop.domains],
            "ranges": [native_class_label(class_id_for_native(r)) for r in prop.ranges],
            "compatible": {
                "domains": [native_class_label(d) for d in domains[prop.property_id]],
                "ranges": [native_class_label(r) for r in ranges[prop.property_id]],
            },
        }
        for prop in release.properties
        if prop.datatype is None
    ]
    for name, definition in _EXTRA_VOCABULARY.items():
        entry = {"name": name, "definition": definition, "domains": [], "ranges": []}
        if name in {"Chunk", "Evidence"}:
            labels.append(entry)
        elif name == "PART_OF":
            predicates.append(entry)
    return sorted(labels, key=lambda item: item["name"]), sorted(
        predicates, key=lambda item: item["name"]
    )


def schema(session: SnapshotSession) -> dict:
    labels, predicates = vocabulary()
    graph = session.manifest.get("graph_summary", {})
    label_counts = {row["label"]: row["count"] for row in graph.get("labels", [])}
    predicate_counts = {row["predicate"]: row["count"] for row in graph.get("predicates", [])}
    known_labels = {item["name"] for item in labels}
    for label in label_counts:
        if label not in known_labels:
            labels.append({"name": label, "definition": "", "domains": [], "ranges": []})
    known_predicates = {item["name"] for item in predicates}
    for predicate in predicate_counts.keys() - known_predicates:
        predicates.append({"name": predicate, "definition": "", "domains": [], "ranges": []})
    return {
        "labels": [{**item, "count": label_counts.get(item["name"], 0)} for item in labels],
        "predicates": [
            {**item, "count": predicate_counts.get(item["name"], 0)}
            for item in sorted(predicates, key=lambda item: item["name"])
        ],
    }


# --------------------------------------------------------------------------- full text
def search(session: SnapshotSession, query: str, **options) -> dict:
    query = query.strip()
    if not 1 <= len(query) <= 1000:
        raise ValueError("Search requires 1 to 1000 characters")
    mode = options.get("mode") or "hybrid"
    if mode not in {"lexical", "hybrid", "graph"}:
        raise ValueError("mode must be lexical, hybrid, or graph")
    top_k = int(options.get("top_k", 10))
    if top_k < 1:
        raise ValueError("top_k must be positive")
    top_k = min(top_k, 25)
    label = options.get("label") or None
    path_prefix = options.get("path_prefix") or None
    source_kind = options.get("source_kind") or None
    if not session.manifest.get("index_ready") and mode != "graph":
        return _cypher_text_search(
            session,
            query,
            label=label,
            path_prefix=path_prefix,
            source_kind=source_kind,
            top_k=top_k,
        )
    filters = {
        key: value
        for key, value in {
            "source_kind": source_kind,
            "path": {"$prefix": path_prefix} if path_prefix else None,
        }.items()
        if value
    }
    kb = session.kb()
    result = kb.retrieve(
        query,
        mode=mode,
        filters=filters or None,
        entity_types=(label,) if label else None,
        top_k=top_k,
        hops=1,
        max_tokens=2600,
    )
    return _cite(session, result.to_dict())


def _cypher_text_search(
    session: SnapshotSession,
    query: str,
    *,
    label: str | None,
    path_prefix: str | None,
    source_kind: str | None,
    top_k: int,
) -> dict:
    kb = session.kb()
    params = {
        "needle": query.lower(),
        "label": label or "",
        "prefix": path_prefix or "",
        "limit": top_k,
    }
    scope = " AND ($prefix = '' OR n.path STARTS WITH $prefix)"
    if source_kind:
        params["source_kind"] = source_kind
        params["source_files"] = [
            path
            for path, file in session.manifest.get("files", {}).items()
            if file.get("source_kind") == source_kind
        ]
        scope += " AND (n.source_kind = $source_kind OR ('File' IN labels(n) AND n.path IN $source_files))"
    entities = kb.cypher(
        "MATCH (n) WHERE NOT ('Evidence' IN labels(n)) AND NOT ('Chunk' IN labels(n)) "
        "AND ($label = '' OR $label IN labels(n)) "
        "AND (toLower(n.name) CONTAINS $needle OR toLower(n.path) CONTAINS $needle)"
        + scope
        + " RETURN id(n) AS id, labels(n) AS labels, "
        "coalesce(n.name, n.path) AS name, n.prov_evidence_ids AS citation_ids "
        "ORDER BY name, id LIMIT $limit",
        params=params,
    ).records
    passages = kb.cypher(
        "MATCH (n:Chunk)-[:PART_OF]->(owner) WHERE toLower(n.text) CONTAINS $needle "
        "AND ($label = '' OR $label IN labels(owner) OR $label = 'Chunk')"
        + scope
        + " RETURN DISTINCT id(n) AS id, left(n.text, 600) AS text, id(owner) AS owner_id, "
        "n.path AS path, n.language AS language, n.kind AS kind, "
        "n.prov_evidence_ids AS citation_ids ORDER BY path, id LIMIT $limit",
        params=params,
    ).records
    citations = _fallback_citations(session, [*entities, *passages])
    result = {
        "mode": "cypher-contains",
        "status": "partial" if passages or entities else "empty",
        "entities": [
            {
                **row,
                "score": None,
                "why": "Cypher CONTAINS over names and paths (hybrid index unavailable)",
            }
            for row in entities
        ],
        "passages": [
            {
                "id": row["id"],
                "text": row["text"],
                "owner_id": row["owner_id"],
                "score": None,
                "why": "Cypher CONTAINS over captured passages",
                "citation_ids": row["citation_ids"],
                "metadata": {
                    k: row.get(k) for k in ("path", "language", "kind") if row.get(k) is not None
                },
            }
            for row in passages
        ],
        "relations": [],
        "citations": citations,
        "diagnostics": {
            "gaps": ["Hybrid index unavailable; using literal matches in the snapshot."]
        },
    }
    return _cite(session, result)


def _fallback_citations(session: SnapshotSession, hits: list[dict]) -> list[dict]:
    # Structural files may have many supports. Bound references per hit before fetching.
    ids = set()
    for hit in hits:
        hit["citation_ids"] = (hit["citation_ids"] or [])[:4]
        ids.update(hit["citation_ids"])
    if not ids:
        return []
    rows = (
        session.kb()
        .cypher(
            "MATCH (e:Evidence) WHERE e.id IN $ids AND e.source_span IS NOT NULL "
            "RETURN id(e) AS evidence_id, e.source_span AS span ORDER BY evidence_id",
            params={"ids": sorted(ids)},
        )
        .records
    )
    found = {row["evidence_id"] for row in rows}
    for hit in hits:
        hit["citation_ids"] = [eid for eid in hit["citation_ids"] if eid in found]
    return [{**row, "quote": None, "locator": None} for row in rows]


def _line_offsets(raw: bytes) -> list[int]:
    starts = [0, *(m.end() for m in re.finditer(rb"\r\n|\r|\n", raw))]
    return starts[:-1] if starts and starts[-1] == len(raw) else starts


def _read_blob(session: SnapshotSession, oid: str) -> bytes:
    blob = session.workspace / "blobs" / oid[:2] / oid
    if not blob.is_file():
        raise ValueError("Stored blob is missing; rebuild the snapshot")
    return blob.read_bytes()


def _cite(session: SnapshotSession, result: dict) -> dict:
    """Turn byte spans into pinned file/line citations the browser can open."""
    manifest = session.manifest
    revisions = manifest.get("revisions", {})
    offsets: dict[str, tuple[bytes, list[int]]] = {}
    for citation in result.get("citations", []):
        span = citation.get("span")
        path = revisions.get(span["revision_id"]) if span else None
        if path is None:
            continue
        entry = manifest.get("files", {}).get(path)
        if not entry:
            continue
        if path not in offsets:
            raw = _read_blob(session, entry["oid"])
            offsets[path] = (raw, _line_offsets(raw))
        raw, starts = offsets[path]
        if not 0 <= span["start"] < span["end"] <= len(raw):
            continue
        start = bisect_right(starts, span["start"])
        end = bisect_right(starts, max(span["start"], span["end"] - 1))
        citation["source"] = _location(session, path, start, end)
    return result


def _location(session: SnapshotSession, path: str, start: int, end: int) -> dict:
    manifest = session.manifest
    commit = manifest.get("commit")
    url = None
    if manifest.get("github_url") and commit:
        url = f"{manifest['github_url']}/blob/{commit}/{quote(path)}#L{start}-L{end}"
    return {"path": path, "commit": commit, "start_line": start, "end_line": end, "url": url}


# --------------------------------------------------------------------------- cypher
def run_cypher(session: SnapshotSession, query: str, params: dict | None = None) -> dict:
    query = query.strip()
    if not query:
        raise ValueError("Cypher query is required")
    if _WRITE_CLAUSE.search(_strip_strings(query)):
        raise ValueError("The explorer is read-only; write clauses are rejected")
    if params is not None and not isinstance(params, dict):
        raise ValueError("params must be a JSON object")
    started = perf_counter()
    records = session.kb().cypher(query, params=params or {}).records
    truncated = len(records) > MAX_ROWS
    rows = records[:MAX_ROWS]
    return {
        "columns": sorted(rows[0]) if rows else [],
        "record_count": len(rows),
        "truncated": truncated,
        "took_ms": round((perf_counter() - started) * 1000, 1),
        "records": _jsonable(rows),
        "graph": _project(session, rows),
    }


def _strip_strings(query: str) -> str:
    return re.sub(r"'[^']*'|\"[^\"]*\"", "''", query)


def _jsonable(rows: list[dict]) -> list[dict]:
    return json.loads(json.dumps(rows, default=str))


def _project(session: SnapshotSession, rows: list[dict]) -> dict:
    """Draw rows that follow the node/edge projection convention."""
    overrides: dict[str, dict] = {}
    edges: dict[str, dict] = {}
    for row in rows:
        node_id = row.get("node_id")
        if isinstance(node_id, str) and _GRAPH_ID.fullmatch(node_id):
            name = row.get("node_name") or row.get("name")
            overrides[node_id] = {"name": name} if isinstance(name, str) and name else {}
        src, dst = row.get("src_id"), row.get("dst_id")
        predicate = row.get("predicate")
        if (
            isinstance(src, str)
            and isinstance(dst, str)
            and _GRAPH_ID.fullmatch(src)
            and _GRAPH_ID.fullmatch(dst)
            and isinstance(predicate, str)
        ):
            edge_id = f"cypher:{src}:{predicate}:{dst}"
            edges[edge_id] = {
                "id": edge_id,
                "source_id": src,
                "target_id": dst,
                "predicate": predicate,
            }
    node_ids = (
        set(overrides)
        | {e["source_id"] for e in edges.values()}
        | {e["target_id"] for e in edges.values()}
    )
    nodes = {}
    if node_ids:
        found = (
            session.kb()
            .cypher(
                "MATCH (n) WHERE n.id IN $ids RETURN id(n) AS id, labels(n) AS labels, "
                "coalesce(n.name, n.path, n.qualname) AS name",
                params={"ids": sorted(node_ids)},
            )
            .records
        )
        for row in found:
            nodes[row["id"]] = {
                "id": row["id"],
                "labels": row["labels"],
                "name": row.get("name") or row["id"][:22],
                **overrides.get(row["id"], {}),
            }
    return {
        "nodes": list(nodes.values()),
        "edges": [e for e in edges.values() if e["source_id"] in nodes and e["target_id"] in nodes],
    }


# --------------------------------------------------------------------------- browsing
def subgraph(
    session: SnapshotSession,
    *,
    seeds: list[str] | None = None,
    labels: list[str] | None = None,
    predicates: list[str] | None = None,
    hops: int = 1,
    fanout: int = 12,
    limit: int = 40,
    cursor: str | None = None,
) -> dict:
    for value in (seeds or []) + (labels or []) + (predicates or []):
        if not re.fullmatch(r"[A-Za-z0-9:_.-]{1,128}", str(value)):
            raise ValueError(f"Invalid graph selector: {value!r}")
    kb = session.kb()
    common = {
        "predicates": predicates or None,
        "hops": min(max(hops, 0), 3),
        "fanout": min(max(fanout, 1), 60),
        "limit": min(max(limit, 1), 120),
    }
    if labels and not seeds:
        # Two passes: enumerate label matches, then expand each seed so edges appear too.
        page = kb.subgraph(labels=labels, limit=common["limit"], max_edges=1, cursor=cursor)
        seed_ids = [node.id for node in page.nodes]
        if not seed_ids:
            return page.to_dict()
        expanded = kb.subgraph(seed_entity_ids=seed_ids, **common)
        merged = expanded.to_dict()
        merged["page"]["next_cursor"] = page.next_cursor
        merged["page"]["total_matched_nodes"] = page.total_matched_nodes
        return merged
    return kb.subgraph(
        seed_entity_ids=seeds or None,
        cursor=cursor,
        **common,
    ).to_dict()


def _node_record(session: SnapshotSession, node_id: str) -> dict:
    if not _GRAPH_ID.fullmatch(node_id):
        raise ValueError("Use a stable node id from the graph")
    rows = (
        session.kb()
        .cypher(
            "MATCH (n {id: $id}) RETURN id(n) AS id, labels(n) AS labels, properties(n) AS props",
            params={"id": node_id},
        )
        .records
    )
    if not rows:
        raise ValueError("Node is not present in this snapshot")
    return rows[0]


def neighborhood(
    session: SnapshotSession,
    node_id: str,
    *,
    label: str = "",
    predicate: str = "",
    direction: str = "both",
    cursor: str | None = None,
    limit: int = 40,
) -> dict:
    """Page direct links, filtering before pagination and repeating the anchor on each page."""
    if direction not in {"both", "out", "in"}:
        raise ValueError("direction must be both, out, or in")
    if cursor and not _GRAPH_ID.fullmatch(cursor):
        raise ValueError("Invalid neighborhood cursor")
    limit = min(max(limit, 1), 60)
    anchor = _node_record(session, node_id)
    props = anchor["props"]
    nodes = {
        node_id: {
            "id": node_id,
            "labels": anchor["labels"],
            "name": props.get("name") or props.get("path") or props.get("qualname") or node_id,
            "is_seed": True,
        }
    }
    kb = session.kb()
    links = {}
    for side, pattern in (
        ("out", "(n {id: $id})-[r]->(m)"),
        ("in", "(n {id: $id})<-[r]-(m)"),
    ):
        if direction not in {"both", side}:
            continue
        rows = kb.cypher(
            f"MATCH {pattern} WHERE id(r) > $after AND ($label = '' OR $label IN labels(m)) "
            "AND ($predicate = '' OR type(r) = $predicate) "
            "RETURN id(r) AS edge_id, type(r) AS predicate, id(m) AS id, labels(m) AS labels, "
            "coalesce(m.name, m.path, m.qualname) AS name ORDER BY edge_id LIMIT $limit",
            params={
                "id": node_id,
                "label": label,
                "predicate": predicate,
                "after": cursor or "",
                "limit": limit + 1,
            },
        ).records
        links.update({row["edge_id"]: (row, side) for row in rows})
    ids = sorted(links)
    edges = []
    for edge_id in ids[:limit]:
        row, side = links[edge_id]
        peer = row["id"]
        nodes.setdefault(peer, {"id": peer, "labels": row["labels"], "name": row["name"] or peer})
        source, target = (node_id, peer) if side == "out" else (peer, node_id)
        edges.append(
            {"id": edge_id, "source_id": source, "target_id": target, "predicate": row["predicate"]}
        )
    return {
        "nodes": list(nodes.values()),
        "edges": edges,
        "page": {"next_cursor": ids[limit - 1] if len(ids) > limit else None},
    }


def node_detail(session: SnapshotSession, node_id: str) -> dict:
    record = _node_record(session, node_id)
    kb = session.kb()
    outgoing = kb.cypher(
        "MATCH (n {id: $id})-[r]->(m) RETURN type(r) AS predicate, id(m) AS id, "
        "labels(m) AS labels, coalesce(m.name, m.path, m.qualname) AS name LIMIT 60",
        params={"id": node_id},
    ).records
    incoming = kb.cypher(
        "MATCH (n {id: $id})<-[r]-(m) RETURN type(r) AS predicate, id(m) AS id, "
        "labels(m) AS labels, coalesce(m.name, m.path, m.qualname) AS name LIMIT 60",
        params={"id": node_id},
    ).records
    props = record["props"]
    path = props.get("path")
    line = props.get("line")
    start = line if isinstance(line, int) and line > 0 else 1
    preview = None
    if (
        isinstance(path, str)
        and path in session.manifest.get("files", {})
        and "Folder" not in record["labels"]
        and "Change" not in record["labels"]
    ):
        preview = _location(session, path, start, start + 39)
    return {
        "id": node_id,
        "labels": record["labels"],
        "properties": _jsonable([props])[0],
        "source_preview": preview,
        "outgoing": _jsonable(outgoing),
        "incoming": _jsonable(incoming),
    }


def read_source(
    session: SnapshotSession, path: str, start: int, end: int, *, preview: bool = False
) -> dict:
    entry = session.manifest.get("files", {}).get(path)
    if not entry:
        raise ValueError("Path is not among the files captured in this snapshot")
    if not 1 <= start <= end < start + 200:
        raise ValueError("Read requires an inclusive range of 1 to 200 positive lines")
    raw = _read_blob(session, entry["oid"])
    starts = _line_offsets(raw)
    if preview and start <= len(starts):
        end = min(end, len(starts))
    if end > len(starts):
        raise ValueError(f"Requested range exceeds the {len(starts)} lines in {path}")
    text = raw[starts[start - 1] : starts[end] if end < len(starts) else len(raw)].decode("utf-8")
    return {
        **_location(session, path, start, end),
        "text": text[:24000],
        "truncated": len(text) > 24000,
    }


# --------------------------------------------------------------------------- examples
EXAMPLES: tuple[dict, ...] = (
    {
        "group": "structure",
        "title": "Folder tree",
        "tooltip": "Folder structure metadata: every folder with the files and folders it contains (CONTAINS).",
        "query": (
            "MATCH (f:Folder)-[r:CONTAINS]->(child)\n"
            "RETURN f.path AS folder, labels(child) AS child_labels, child.path AS child,\n"
            "       id(f) AS src_id, type(r) AS predicate, id(child) AS dst_id\n"
            "ORDER BY folder, child LIMIT 60"
        ),
    },
    {
        "group": "structure",
        "title": "Plot: files and their symbols",
        "tooltip": ("Shows the actual DEFINES edges from captured file versions to their symbols."),
        "query": (
            "MATCH (v:FileVersion)-[r:DEFINES]->(s)\n"
            "RETURN id(v) AS src_id, type(r) AS predicate, id(s) AS dst_id, v.path AS file,\n"
            "       s.name AS symbol, s.qualname AS qualname LIMIT 40"
        ),
    },
    {
        "group": "structure",
        "title": "Plot: only Class nodes",
        "tooltip": "Node projection convention: id(n) AS node_id plus labels(n) AS node_labels.",
        "query": (
            "MATCH (n:Class)\n"
            "RETURN id(n) AS node_id, labels(n) AS node_labels, n.name AS name LIMIT 30"
        ),
    },
    {
        "group": "code",
        "title": "Classes and their methods",
        "tooltip": "DEFINES edges connect a Class to each of its Methods, with source line numbers.",
        "query": (
            "MATCH (c:Class)-[r:DEFINES]->(m:Method)\n"
            "RETURN c.name AS class_name, m.name AS method, m.line AS line,\n"
            "       id(c) AS src_id, type(r) AS predicate, id(m) AS dst_id\n"
            "ORDER BY class_name, line LIMIT 80"
        ),
    },
    {
        "group": "code",
        "title": "Who imports what",
        "tooltip": (
            "IMPORTS connects a FileVersion to unresolved ImportReference nodes (module, name). "
            "It records syntax, not that the module resolved at runtime."
        ),
        "query": (
            "MATCH (v:FileVersion)-[r:IMPORTS]->(i:ImportReference)\n"
            "RETURN v.path AS file, i.module AS module, i.name AS symbol,\n"
            "       id(v) AS src_id, type(r) AS predicate, id(i) AS dst_id\n"
            "ORDER BY module, file LIMIT 80"
        ),
    },
    {
        "group": "code",
        "title": "Docstrings mentioning a word",
        "tooltip": "Docstrings are stored as Chunk passages; CONTAINS gives a quick full-text probe.",
        "query": (
            "MATCH (c:Chunk {kind: 'docstring'})\n"
            "WHERE toLower(c.text) CONTAINS 'test'\n"
            "RETURN c.text AS docstring, id(c) AS node_id, labels(c) AS node_labels,\n"
            "       c.path AS node_name LIMIT 25"
        ),
    },
    {
        "group": "docs",
        "title": "Markdown sections",
        "tooltip": "Markdown file versions CONTAIN Section nodes with heading text and level.",
        "query": (
            "MATCH (v:FileVersion)-[r:CONTAINS]->(s:Section)\n"
            "RETURN v.path AS file, s.heading AS heading, s.level AS level,\n"
            "       id(v) AS src_id, type(r) AS predicate, id(s) AS dst_id\n"
            "ORDER BY file, level LIMIT 60"
        ),
    },
    {
        "group": "cypher",
        "title": "Most connected nodes",
        "tooltip": "Aggregate traversal: count outgoing edges per node — finds hubs of the graph.",
        "query": (
            "MATCH (n)-[r]->()\n"
            "RETURN id(n) AS node_id, labels(n) AS node_labels,\n"
            "       coalesce(n.name, n.path, n.qualname) AS node_name,\n"
            "       count(r) AS degree ORDER BY degree DESC LIMIT 12"
        ),
    },
    {
        "group": "cypher",
        "title": "Parameterized name search",
        "params": {"needle": "__init__"},
        "tooltip": (
            "Queries may bind $parameters. Edit the supplied needle in the JSON params box."
        ),
        "query": (
            "MATCH (n) WHERE n.name IS NOT NULL AND toLower(n.name) CONTAINS toLower($needle)\n"
            "RETURN id(n) AS node_id, labels(n) AS node_labels, n.name AS name LIMIT 25"
        ),
    },
    {
        "group": "git",
        "title": "Commits that modified files",
        "tooltip": (
            "When built with --commits N, Commit and Change nodes join the graph: "
            "Commit -[:HAS_CHANGE]-> Change -[:MODIFIES]-> File."
        ),
        "query": (
            "MATCH (c:Commit)-[:HAS_CHANGE]->(ch)-[r:MODIFIES]->(f:File)\n"
            "RETURN c.author AS author, left(c.sha, 8) AS commit, c.sha AS full_sha,\n"
            "       f.path AS file, id(ch) AS src_id, type(r) AS predicate, id(f) AS dst_id LIMIT 40"
        ),
    },
)


def cypher_help() -> dict:
    return {
        "dialect": (
            "GestaltDB Cypher subset: MATCH / OPTIONAL MATCH / WHERE / WITH / RETURN, "
            "aggregates (count, collect, sum, avg, min, max), DISTINCT, ORDER BY, SKIP/LIMIT, "
            "UNION, UNWIND, variable-length paths, string predicates (=~, CONTAINS, STARTS/ENDS "
            "WITH), and $parameters. Returns are scalar projections: use id(n), labels(n) and "
            "properties(n)."
        ),
        "conventions": [
            {
                "title": "Draw nodes",
                "detail": "RETURN id(n) AS node_id, labels(n) AS node_labels, n.name AS name",
            },
            {
                "title": "Draw edges",
                "detail": (
                    "RETURN id(a) AS src_id, type(r) AS predicate, id(b) AS dst_id "
                    "(or a literal like 'DEFINES' AS predicate)"
                ),
            },
            {
                "title": "Find a node by id",
                "detail": "MATCH (n {id: $id}) — GestaltDB addresses the stable entity id.",
            },
        ],
        "safety": (
            "kb.cypher delegates to the native GestaltDB read path and rejects mutations; the "
            "explorer additionally blocks write clauses and caps results at 500 rows."
        ),
        "built": datetime.now(UTC).isoformat(),
    }
