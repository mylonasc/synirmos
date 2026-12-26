"""Provider-backed Playwright walkthrough of the repository intelligence app.

Starts the app server against an existing linked snapshot, drives the browser
through Explore (search -> graph -> pinned source) and Agentic QA (question ->
cited answer -> tool trace -> subgraph), and writes representative screenshots
plus a Markdown manifest. Requires Playwright, not the project venv::

    uv run --no-project --with playwright python apps/repo_intelligence/e2e_workflow.py \
        /tmp/opencode/tfgnns-qa-openai-86e3 --shots-dir /tmp/opencode/repo-intelligence-e2e

The snapshot must be built with --embedding-model (a small model such as
text-embedding-3-small works) and OPENAI_API_KEY must be set for the chat model.
"""

import argparse
import json
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SHOTS = Path("/tmp/opencode/repo-intelligence-e2e")
QUESTION = (
    "Use text_to_cypher with shape docs_to_symbols, name GraphNetMLP and path "
    "docs/getting_started/quickstart.rst. Also call search_sources with query "
    "GraphNetMLP, source_kind docs and path docs/getting_started/quickstart.rst. "
    "Where is GraphNetMLP implemented and how does the quickstart use it? "
    "Cite the exact Git sources."
)


def wait_for_server(base: str, timeout: float = 60) -> dict:
    deadline = time.monotonic() + timeout
    last = ""
    while time.monotonic() < deadline:
        try:
            with urlopen(f"{base}/api/snapshot", timeout=5) as response:
                snapshot = json.load(response)
            if snapshot.get("qa_enabled"):
                return snapshot
            last = "qa_enabled is false"
        except (OSError, URLError) as exc:
            last = str(exc)
        time.sleep(0.5)
    raise RuntimeError(f"Server at {base} did not become ready: {last}")


def free_port(preferred: int) -> int:
    for port in range(preferred, preferred + 20):
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                continue
        return port
    raise RuntimeError(f"No free port near {preferred}")


def main() -> int:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("snapshot", type=Path)
    cli.add_argument("--chat-model", default="gpt-4.1-mini")
    cli.add_argument(
        "--embedding-model",
        default="text-embedding-3-small",
        help="Expected dense model recorded in the snapshot manifest",
    )
    cli.add_argument("--port", type=int, default=8782)
    cli.add_argument("--shots-dir", type=Path, default=DEFAULT_SHOTS)
    cli.add_argument(
        "--executable-path",
        default="/usr/bin/google-chrome",
        help="Chromium executable; empty uses the Playwright-managed browser",
    )
    args = cli.parse_args()

    try:
        from playwright.sync_api import expect, sync_playwright
    except ImportError:
        print(
            "Install Playwright for this script: uv run --no-project --with playwright ...",
            file=sys.stderr,
        )
        return 2

    shots = args.shots_dir
    shots.mkdir(parents=True, exist_ok=True)
    (shots / "failure.png").unlink(missing_ok=True)
    taken: list[tuple[str, str]] = []

    def shoot(page, name: str, caption: str) -> None:
        page.screenshot(path=str(shots / f"{name}.png"), full_page=True)
        taken.append((f"{name}.png", caption))

    port = free_port(args.port)
    base = f"http://127.0.0.1:{port}"
    server = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "apps.repo_intelligence.server",
            str(args.snapshot.resolve()),
            "--port",
            str(port),
            "--chat-model",
            args.chat_model,
        ],
        cwd=ROOT,
    )
    try:
        snapshot = wait_for_server(base)
        if snapshot.get("embeddings") != args.embedding_model:
            print(
                f"Snapshot uses embeddings={snapshot.get('embeddings')!r}; rebuild with "
                f"--embedding-model {args.embedding_model} for hybrid QA",
                file=sys.stderr,
            )
            return 2

        with sync_playwright() as playwright:
            options = {"headless": True}
            if args.executable_path and Path(args.executable_path).exists():
                options["executable_path"] = args.executable_path
            browser = playwright.chromium.launch(**options)
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            errors: list[str] = []
            try:
                page.set_default_timeout(30_000)
                page.on("pageerror", lambda error: errors.append(str(error)))

                # Explore: metadata-filtered search, graph neighborhood, pinned source.
                assert page.goto(base).ok
                expect(page.locator(".sha")).to_have_text(snapshot["commit"][:8])
                page.get_by_role("button", name="Model docs → code").click()
                expect(page.get_by_role("button", name="Section").first).to_be_visible()
                expect(
                    page.get_by_role("img", name="Interactive knowledge graph canvas")
                ).to_be_visible()
                shoot(
                    page,
                    "01-explore-search",
                    "Filtered docs search and the DOCUMENTS graph neighborhood",
                )

                page.get_by_role("button", name="Section").first.click()
                page.locator("button.citation", has_text="docs/api/models.rst").first.click()
                reader = page.get_by_role("region", name="Pinned source reader")
                expect(reader.get_by_text("docs/api/models.rst", exact=True)).to_be_visible()
                expect(reader.get_by_text(".. automodule").first).to_be_visible()
                shoot(page, "02-pinned-source", "Original commit-pinned lines behind a citation")

                # Agentic QA: cited answer plus structured tool trace and subgraph.
                page.get_by_role("button", name="Agentic QA").click()
                page.get_by_role("textbox", name="Repository question").fill(QUESTION)
                with page.expect_response(
                    lambda response: response.url.endswith("/api/qa"), timeout=120_000
                ) as info:
                    page.get_by_role("button", name="Ask", exact=True).click()
                response = info.value
                assert response.ok, response.text()
                result = response.json()
                expect(page.get_by_role("region", name="Agent answer")).to_contain_text(
                    "GraphNetMLP"
                )
                trace = page.get_by_role("region", name="Tool trace")
                expect(trace.get_by_text("text_to_cypher", exact=True)).to_be_visible()
                expect(trace.get_by_text("search_sources", exact=True).first).to_be_visible()
                shoot(page, "03-agent-answer", "Cited answer with the structured tool-call trace")

                calls = result["tool_calls"]
                by_name = {call["name"]: call for call in calls}
                searches = [call for call in calls if call["name"] == "search_sources"]
                assert searches and all(call["status"] == "success" for call in searches), calls
                assert all(call["result"]["diagnostics"]["mode"] == "hybrid" for call in searches)
                assert any(call["result"]["passages"] for call in searches), calls
                cypher = by_name.get("text_to_cypher", {})
                assert cypher.get("status") == "success", calls
                assert cypher["result"]["parameters"] == {
                    "name": "GraphNetMLP",
                    "path": "docs/getting_started/quickstart.rst",
                }
                assert cypher["result"]["subgraph"]["relations"], calls
                assert "/blob/" in result["answer"]

                trace.get_by_role("button", name="Subgraph", exact=False).first.click()
                expect(
                    trace.get_by_role("img", name="Interactive knowledge graph canvas")
                ).to_be_visible()
                trace.locator(".tool-card").first.screenshot(path=str(shots / "04-qa-subgraph.png"))
                taken.append(
                    ("04-qa-subgraph.png", "Docs-to-symbol subgraph returned by the Cypher tool")
                )
            except Exception:
                page.screenshot(path=str(shots / "failure.png"), full_page=True)
                raise
            finally:
                page.close()
                browser.close()
        assert not errors, errors

        manifest = [
            "# Repository intelligence e2e walkthrough",
            "",
            f"- Repository: {snapshot['repository']} at `{snapshot['commit']}`",
            f"- Chat model: `{args.chat_model}`; embeddings: `{snapshot['embeddings']}`",
            f"- Snapshot: `{args.snapshot}` ({snapshot['counts'].get('symbol_links')} symbol links)",
            "- QA tools used: " + ", ".join(f"{c['name']} ({c['status']})" for c in calls),
            f"- Cypher issued: `{cypher['result']['cypher']}`",
            "",
            "## Answer",
            "",
            result["answer"],
            "",
            "## Screenshots",
            "",
        ]
        for name, caption in taken:
            manifest += [f"### {caption}", "", f"![{caption}]({name})", ""]
        (shots / "manifest.md").write_text("\n".join(manifest), encoding="utf-8")
        print(f"E2E passed: {[(c['name'], c['status']) for c in calls]}")
        print(f"Screenshots and manifest: {shots}")
        return 0
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()


if __name__ == "__main__":
    sys.exit(main())
