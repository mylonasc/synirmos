"""Exercise linking, tool calls and real retrieval without provider credentials."""

import sys
from pathlib import Path

import pygit2
import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from examples.onto_kg.repo_demo import _open, build, search  # noqa: E402
from examples.onto_kg.repo_demo_qa import graph_query, make_repo_agent  # noqa: E402
from synirmos.integrations.qa_agent import ask  # noqa: E402

pytest.importorskip("lancedb")


class ToolChat(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


@pytest.fixture
def snapshot(tmp_path):
    repo_path = tmp_path / "git"
    repo = pygit2.init_repository(str(repo_path), bare=True)
    sig = pygit2.Signature("Fixture", "fixture@example.test", time=1_700_000_000)
    files = {
        "widgets/models.py": b"class Widget:\n    power = 14\n\nclass Shared: pass\n",
        "widgets/other.py": b"class Shared: pass\n",
        "docs/guide.md": b"# Widget guide\r\n\r\nCaf\xc3\xa9: use `Widget` and `Shared`.\r\n",
        "docs/api.rst": b"APIs\n====\n\nSee :class:`~widgets.models.Widget` and ``widgets.other.Shared``.\n",
    }
    index = pygit2.Index()
    for path, raw in files.items():
        index.add(pygit2.IndexEntry(path, repo.create_blob(raw), pygit2.enums.FileMode.BLOB))
    repo.create_commit("HEAD", sig, sig, "fixture", index.write_tree(repo), [])
    work = tmp_path / "snapshot"
    assert (
        build(repo_path, work, url="https://github.com/example/widgets")["counts"]["symbol_links"]
        == 3
    )
    return work


def test_links_resolve_both_doc_formats_with_provenance_and_skip_ambiguous_names(snapshot):
    result = graph_query(snapshot, "docs_to_symbols", name="Widget")
    assert {row["doc_path"] for row in result["rows"]} == {"docs/api.rst", "docs/guide.md"}
    assert {row["code_path"] for row in result["rows"]} == {"widgets/models.py"}
    assert "Widget" not in result["cypher"] and result["parameters"] == {"name": "Widget"}
    graph = result["subgraph"]
    assert graph["relations"] and all(
        r["predicate"] == "MENTIONS_SYMBOL" for r in graph["relations"]
    )
    sources = {
        (c["source"]["path"], c["source"]["start_line"], c["quote"])
        for c in graph["citations"]
        if c.get("source")
    }
    assert ("docs/guide.md", 3, "Widget") in sources
    assert ("docs/api.rst", 4, "widgets.models.Widget") in sources
    ambiguity = graph_query(snapshot, "docs_to_symbols", name="Shared")
    assert {row["tag"] for row in ambiguity["rows"]} == {"widgets.other.Shared"}
    with pytest.raises(ValueError, match="query limit"):
        graph_query(snapshot, "symbols", limit=300)


def test_filtered_hybrid_and_agent_trace_use_real_tools(snapshot):
    docs = search(
        snapshot, "Widget", mode="hybrid", kind="docs", language="markdown", path_prefix="docs/"
    )
    assert docs["diagnostics"]["mode"] == "hybrid"
    assert docs["passages"] and {p["metadata"]["path"] for p in docs["passages"]} == {
        "docs/guide.md"
    }
    code = search(
        snapshot, "Widget", mode="hybrid", kind="code", language="python", entity_type="Class"
    )
    assert any(
        e["name"] == "Widget" and e["properties"]["qualified_name"] == "widgets.models.Widget"
        for e in code["entities"]
    )
    model = ToolChat(
        messages=iter(
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "find",
                            "name": "search_sources",
                            "args": {"query": "Widget", "source_kind": "docs"},
                        },
                        {
                            "id": "graph",
                            "name": "text_to_cypher",
                            "args": {"shape": "docs_to_symbols", "name": "Widget"},
                        },
                    ],
                ),
                AIMessage(content="Widget is defined in widgets/models.py."),
            ]
        )
    )
    response = ask(make_repo_agent(snapshot, model), "Where is Widget implemented and documented?")
    assert response["answer"] == "Widget is defined in widgets/models.py."
    calls = {call["id"]: call for call in response["tool_calls"]}
    assert calls["find"]["result"]["diagnostics"]["mode"] == "hybrid"
    assert calls["graph"]["status"] == "success"
    assert calls["graph"]["result"]["subgraph"]["relations"]


def test_native_cypher_refuses_changes_after_snapshot_seal(snapshot):
    with _open(snapshot, linked=True) as kb:
        kb.ingest_text("Added after the sealed snapshot", key="late")
    with pytest.raises(ValueError, match="Graph changed since"):
        graph_query(snapshot, "symbols", name="Widget")
