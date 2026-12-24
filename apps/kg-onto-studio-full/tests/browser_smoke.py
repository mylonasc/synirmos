"""Exercise the actual UI against an empty disposable, running local workspace."""

import argparse
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread

from playwright.sync_api import expect, sync_playwright


def await_idle(page):
    notice = page.locator("#notice")
    expect(notice).not_to_have_attribute("aria-busy", "true")
    assert "error" not in (notice.get_attribute("class") or ""), notice.inner_text()


def click(page, label):
    page.get_by_role("button", name=label, exact=True).click()
    await_idle(page)


def verify_workflow_map(page):
    nav = page.get_by_role("navigation", name="Workflow map")
    expect(nav.get_by_role("button")).to_have_count(9)
    expect(nav.get_by_role("button", name="1 · Ontology")).to_have_attribute("aria-current", "step")
    expect(nav.locator("#status-ontology")).to_have_text("No release yet")
    expect(nav.locator("#status-review")).to_have_text("Needs inputs")
    expected = {
        ("ontology", "review", None),
        ("sources", "review", None),
        ("sources", "evolve", None),
        ("models", "review", "configuration"),
        ("models", "evolve", "configuration"),
        ("evolve", "ontology", "feedback"),
        ("review", "graph", None),
        ("graph", "review", "context"),
        ("graph", "review", "manual"),
        ("graph", "evolve", "manual"),
        ("index-config", "graph", "configuration"),
        ("graph", "maintain", None),
        ("maintain", "graph", "feedback"),
        ("graph", "rules", None),
    }
    lines = nav.locator("#workflow-edges polyline")
    expect(lines).to_have_count(len(expected))
    assert {
        (
            line.get_attribute("data-from"),
            line.get_attribute("data-to"),
            line.get_attribute("class"),
        )
        for line in lines.all()
    } == expected
    model_line = lines.and_(
        nav.locator('polyline.configuration[data-from="models"][data-to="review"]')
    )
    expect(model_line).to_have_attribute("marker-end", "url(#workflow-tip)")
    expect(model_line).not_to_have_css("stroke-dasharray", "none")
    expect(lines.and_(nav.locator(".context"))).to_have_css("stroke-dasharray", "7px, 3px")
    for line in lines.and_(nav.locator(".manual")).all():
        expect(line).to_have_css("stroke-dasharray", "1px, 4px")
    feedback = nav.get_by_role("list", name="Feedback paths")
    expect(feedback).to_contain_text("not the index")
    expect(feedback).to_contain_text("manually select original passages")
    expect(feedback).to_contain_text("compiled schema guides the next extraction run")
    expect(nav).to_contain_text("does not trigger extraction or change the ontology")
    for width in (1100, 360):
        page.set_viewport_size({"width": width, "height": 850})
        page.wait_for_function("""() => {
            const diagram = document.getElementById('workflow-map');
            const map = diagram.getBoundingClientRect();
            const boxes = [...diagram.querySelectorAll('button')].map(node => node.getBoundingClientRect());
            const separated = boxes.every((a, i) => boxes.slice(i + 1).every(b =>
                a.right <= b.left || b.right <= a.left || a.bottom <= b.top || b.bottom <= a.top));
            return separated && diagram.scrollWidth <= diagram.clientWidth &&
                [...diagram.querySelectorAll('polyline')].every(line => {
                    if (line.points.numberOfItems < 2) return false;
                    function near(point, pane) {
                        const node = diagram.querySelector(`[data-pane="${pane}"]`);
                        const {left, right, top, bottom} = node.getBoundingClientRect();
                        const x = point.x + map.left, y = point.y + map.top;
                        return x >= left - 4 && x <= right + 4 && y >= top - 4 && y <= bottom + 4;
                    }
                    if (!near(line.points.getItem(0), line.dataset.from) ||
                        !near(line.points.getItem(line.points.numberOfItems - 1), line.dataset.to)) return false;
                    const length = line.getTotalLength();
                    for (let d = 0; d <= length; d += 3) {
                        const point = line.getPointAtLength(d);
                        const x = point.x + map.left, y = point.y + map.top;
                        if (boxes.some(box => x > box.left && x < box.right && y > box.top && y < box.bottom)) return false;
                    }
                    return true;
                });
        }""")
    page.set_viewport_size({"width": 1100, "height": 850})
    models = nav.get_by_role("button", name="Model settings")
    models.focus()
    models.press("Enter")
    await_idle(page)
    expect(models).to_have_attribute("aria-current", "true")
    expect(page.get_by_role("heading", name="Model and provider settings")).to_be_visible()
    page.get_by_text("GLiNER-Relex · joint entity and relation extraction", exact=True).click()
    relex = page.locator('[name="relex.relation_threshold"]')
    relex.fill("0.45")
    click(page, "Save model settings")
    expect(relex).to_have_value("0.45")
    click(page, "1 · Ontology")


def verify_sample_switching(page):
    title = page.locator("#capture").get_by_label("Title")
    text = page.get_by_label("Original text")
    picker = page.get_by_label("Captured source")
    roster = "Ada Vale works for North Observatory."
    directory = "A. Vale works for North Observatory."
    for label, expected in (("Observatory roster", roster), ("Field directory", directory)):
        click(page, label)
        expect(title).to_have_value(label)
        expect(text).to_have_value(expected)
        expect(page.locator("#source-view blockquote")).to_have_text(expected)
    expect(page.locator("#status-sources")).to_have_text("3 captured")  # includes the uploaded file
    picker.select_option(label="Observatory roster")
    await_idle(page)
    expect(title).to_have_value("Observatory roster")
    expect(text).to_have_value(roster)
    expect(page.locator("#source-view blockquote")).to_have_text(roster)
    expect(page.locator("#extract-source")).to_have_value(picker.input_value())
    expect(page.locator("#induction-source")).to_have_value(picker.input_value())
    text.fill("An unsaved edit")
    click(page, "3 · Extract & review")
    click(page, "2 · Sources")
    expect(text).to_have_value("An unsaved edit")
    click(page, "Load captured text")
    expect(text).to_have_value(roster)
    expect(page.locator("#status-sources")).to_have_text("3 captured")


def stage_and_publish(page, sample):
    click(page, "2 · Sources")
    click(page, sample)
    expect(page.locator("#source-view").get_by_role("heading", name=sample)).to_be_visible()
    expect(page.locator("#capture").get_by_label("Title")).to_have_value(sample)
    assert page.get_by_label("Original text").input_value()
    click(page, "3 · Extract & review")
    if page.locator("#single-auto-approve").is_checked():
        page.locator("#single-auto-approve").uncheck()
    click(page, "Stage proposal")
    expect(page.locator("#status-review")).to_have_text("1 to review")
    page.get_by_label("Review rationale").fill("Verified in the sample source")
    click(page, "Approve candidates")
    expect(page.locator("#status-review")).to_have_text("1 to publish")
    click(page, "Publish approved candidates")


def verify_chapter_report(page):
    click(page, "2 · Sources")
    click(page, "Aurora field report (4 chapters)")
    panel = page.locator("#source-view details").filter(
        has=page.locator("summary").filter(has_text="Chunk 1 · Chapter 1 — Field team")
    )
    panel.locator("summary").click()
    expect(panel).to_contain_text("Next: Chunk 2 · Chapter 2 — Method development")
    panel.get_by_role("button", name="Select this passage for extraction").click()
    await_idle(page)
    # Use the default auto-approve & publish extraction job (progressive cross-chapter context).
    page.locator("#job-source").select_option(label="Aurora field report (4 chapters)")
    assert page.locator("#job-auto-approve").is_checked()
    click(page, "Extract & publish every passage (job)")
    expect(page.locator("#job-view progress")).to_be_visible()
    expect(page.locator("#job-view")).to_contain_text("4 of 4 passages processed")
    expect(page.locator("#job-view")).to_contain_text("4 published")
    expect(page.locator("#job-view")).to_contain_text("auto-approve & publish in reading order")
    click(page, "4 · Graph & search")
    page.locator("#pin").select_option("")
    await_idle(page)
    graph = page.locator("#graph-view")
    expect(graph).to_contain_text("14 independent supports")
    expect(graph.get_by_role("heading", name="Shared individuals across chapters")).to_be_visible()
    expect(
        graph.get_by_role("listitem").filter(has_text="Aurora method · Aurora field report")
    ).to_contain_text(
        "Chapter 2 — Method development ↔ Chapter 3 — Independent validation ↔ Chapter 4 — Release and handover"
    )
    page.get_by_label("Search text").fill("first field season")
    click(page, "Search")
    expect(page.locator("#search-view")).to_contain_text("Ada Vale develops the Aurora method.")
    expect(page.locator("#search-view")).to_contain_text("Chapter 2 — Method development")


def verify_identity_decisions(page, url):
    def active_decisions():
        return page.request.get(f"{url}/api/graph").json()["identity_decisions"]

    entities = page.request.get(f"{url}/api/graph").json()["entities"]
    entity_ids = {entity["properties"]["name"]: entity["entity_id"] for entity in entities}
    page.locator("#left").select_option(value=entity_ids["Ada Vale"])
    page.locator("#right").select_option(value=entity_ids["A. Vale"])
    expect(page.locator("#merge-target")).to_contain_text("No approved decision covers this pair")
    expect(page.locator("#merge-submit")).to_have_text("Approve same identity")
    page.locator("#merge").get_by_label("Rationale").fill("Verified alias in the directory")
    click(page, "Approve same identity")
    expect(page.locator("#notice")).to_contain_text("Reviewed identity decision added")

    # The selections survive the refresh, and the exact current target is shown.
    (first,) = active_decisions()
    expect(page.locator("#merge-target")).to_contain_text(first["entity_id"])
    expect(page.locator("#merge-target")).to_contain_text(first["version_id"])
    expect(page.locator("#merge-submit")).to_have_text("Revise approved identity decision")
    expect(page.locator("#maintenance-view")).to_contain_text("Reviewed identity groups")

    page.locator("#merge").get_by_label("Rationale").fill("Rechecked the directory entry")
    click(page, "Revise approved identity decision")
    expect(page.locator("#notice")).to_contain_text("identity decision revised")
    (second,) = active_decisions()
    assert second["entity_id"] == first["entity_id"]
    assert second["version_id"] != first["version_id"]

    click(page, "Evaluate current identity and inferred facts")
    expect(page.locator("#reason-view")).to_contain_text("1 reviewed equivalence classes")
    expect(page.locator("#reason-view")).to_contain_text("Decision used by this evaluation")
    expect(page.locator("#reason-view")).to_contain_text(second["version_id"])

    decision = page.locator("#maintenance-view article").filter(has_text="Active identity decision")
    decision.get_by_label("Rationale").fill("Undo the decision")
    click(page, "Undo identity decision")
    assert active_decisions() == []
    expect(page.locator("#merge-target")).to_contain_text("No approved decision covers this pair")
    expect(page.locator("#merge-submit")).to_have_text("Approve same identity")

    # A fresh decision after an undo needs no revision target and gets a new version.
    page.locator("#merge").get_by_label("Rationale").fill("Alias re-verified after undo")
    click(page, "Approve same identity")
    (third,) = active_decisions()
    assert third["version_id"] not in {first["version_id"], second["version_id"]}

    support = (
        page.locator("#maintenance-view article").filter(has_text="Retract this support").first
    )
    support.get_by_label("Rationale").fill("Withdraw one source support")
    support.get_by_role("button", name="Retract this support").click()
    await_idle(page)
    expect(page.locator("#maintenance-view")).to_contain_text("2 independent supports")
    click(page, "4 · Graph & search")
    expect(page.locator("#graph-view")).to_contain_text("3 independent supports")


def verify_extraction_job(page):
    click(page, "2 · Sources")
    page.locator("#source-file").set_input_files(
        {
            "name": "Batch notes.md",
            "mimeType": "text/markdown",
            "buffer": (
                b"# Morning log\r\n\r\nAda Vale checked the northern beacon.\r\n\r\n"
                b"# Evening log\r\n\r\nMira Chen repaired the coastal beacon.\r\n"
            ),
        }
    )
    await_idle(page)
    click(page, "Capture text")
    expect(
        page.locator("#source-view").get_by_role("heading", name="Batch notes.md")
    ).to_be_visible()
    click(page, "3 · Extract & review")
    page.locator("#job-source").select_option(label="Batch notes.md")
    if page.locator("#job-auto-approve").is_checked():
        page.locator("#job-auto-approve").uncheck()
    expect(page.locator("#job-status")).to_contain_text(
        "The job stages 2 passage(s) as separate proposals"
    )
    page.locator("#job-engine").select_option("lexical")
    click(page, "Stage every passage (job)")
    expect(page.locator("#job-view progress")).to_be_visible()
    expect(page.locator("#job-view")).to_contain_text("2 of 2 passages processed")
    expect(page.locator("#job-view")).to_contain_text("2 staged")
    expect(page.locator("#job-view")).to_contain_text("Chunk 1 · Morning log")
    expect(page.locator("#job-view")).to_contain_text("Chunk 2 · Evening log")
    expect(page.locator("#job-view")).to_contain_text("awaiting review")
    expect(page.locator("#status-review")).to_have_text("2 to review")
    # A staged-for-review job writes nothing to the graph: the published view is unchanged.
    click(page, "4 · Graph & search")
    expect(page.locator("#graph-view")).to_contain_text("14 independent supports")
    # Verify every button in the DOM carries a tutorial tooltip (data-tip).
    missing_tips = page.evaluate(
        "() => [...document.querySelectorAll('button')].filter(b => !b.dataset.tip).map(b => b.textContent.trim())"
    )
    assert not missing_tips, f"Buttons missing data-tip tooltips: {missing_tips}"


def verify_parallel_job_activity(page, url):
    state = page.request.get(f"{url}/api/state").json()
    if not state["models"]["capabilities"]["openai"]:
        print("Parallel browser probe skipped: OpenAI adapter extra is not installed")
        return
    source = next(row for row in state["sources"] if row["title"] == "Batch notes.md")
    release = Event()

    class SlowChat(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, payload):
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self.reply({"object": "list", "data": [{"id": "fixture-chat", "object": "model"}]})

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            release.wait(25)
            self.reply(
                {
                    "id": "fixture-reply",
                    "object": "chat.completion",
                    "created": 1,
                    "model": "fixture-chat",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {"role": "assistant", "content": '{"abstained":true}'},
                        }
                    ],
                }
            )

    def post(path, data):
        reply = page.request.post(f"{url}{path}", data=data)
        assert reply.ok, reply.text()
        return reply.json()

    with ThreadingHTTPServer(("127.0.0.1", 0), SlowChat) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            post(
                "/api/models/providers",
                {
                    "id": "browser-queue",
                    "name": "Local browser fixture",
                    "kind": "openai",
                    "base_url": f"http://127.0.0.1:{server.server_port}/v1",
                    "chat_model": "fixture-chat",
                    "api_key": "fixture-key",
                },
            )
            job_ids = [
                post(
                    "/api/jobs/extract",
                    {
                        "source_id": source["id"],
                        "chunks": [chunk],
                        "engine": "llm",
                        "provider_id": "browser-queue",
                        "consent": True,
                        "auto_approve": False,
                    },
                )["id"]
                for chunk in (0, 1)
            ]
            page.reload()
            expect(page.locator(f'#recent-job option[value="{job_ids[0]}"]')).to_have_count(1)
            expect(page.locator("#notice")).to_have_text("Workspace restored.")
            click(page, "3 · Extract & review")
            summary = page.locator("#active-jobs")
            expect(summary).to_be_visible()
            expect(summary).to_contain_text("2 / 2 worker slots active", timeout=12000)
            expect(summary.locator("small").filter(has_text="jere model wait")).to_have_count(2)
            page.locator("#recent-job").select_option(job_ids[0])
            expect(page.locator("#job-view")).to_contain_text("jere model wait")
            page.locator("#recent-job").select_option(job_ids[1])
            click(page, "Stop job")
            expect(page.locator("#job-view")).to_contain_text("STOPPING")
            assert page.request.get(f"{url}/api/jobs/{job_ids[0]}").json()["status"] == "running"
            release.set()
            expect(page.locator("#job-view")).to_contain_text("1 of 1 passages processed")
        finally:
            release.set()
            server.shutdown()
            thread.join()
    print(
        "Parallel jobs and live JERE progress passed in Chromium, including reload and selected Stop"
    )


def verify_rule_citation(page):
    click(page, "7 · Rules")
    page.locator("#rule-version").fill("browser-rules-v1")
    a, b = {"variable": "a"}, {"variable": "b"}
    page.locator("#rule-json").fill(
        json.dumps(
            [
                {
                    "rule_id": "demo:employer",
                    "body": [{"subject": a, "predicate": "onto:works_for", "object": b}],
                    "head": {"subject": b, "predicate": "inferred:example_employer", "object": a},
                }
            ]
        )
    )
    click(page, "Publish RulePack")
    page.locator("#rule-pin").select_option("")
    page.locator("#rule-predicate").fill("inferred:example_employer")
    click(page, "Evaluate")
    expect(page.locator("#rule-report .badge.rule").first).to_be_visible()
    support = page.locator("#rule-report summary").filter(has_text="Support ·").first
    support.click()
    click(page, "Open in Sources")
    expect(page.locator("#sources")).to_be_visible()
    expect(
        page.locator("#source-view details[open] summary").filter(has_text="bytes")
    ).to_be_visible()
    assert page.locator("#source-view-select").input_value()


def verify(url):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.getenv("KG_ONTO_CHROMIUM"), args=["--disable-gpu"]
        )
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        # A browser may still have the previous JSON editor at this URL.
        page.route(
            f"{url.rstrip('/')}/static/studio.js",
            lambda route: route.fulfill(
                content_type="text/javascript",
                body="document.getElementById('draft').value = '{\"version\":\"v1\"}';",
            ),
        )
        page.goto(url)
        expect(page.get_by_role("heading", name="KG Onto Studio Full")).to_be_visible()
        expect(page.locator("#notice")).to_have_text(
            "Start by publishing the observatory ontology."
        )
        verify_workflow_map(page)
        assert page.get_by_label("Ontology draft (Turtle)").input_value().startswith("@prefix")
        expect(page.locator("#turtle-highlight .ttl-term").first).to_be_visible()
        click(page, "Preview mapped JSON")
        expect(page.locator("#draft-preview")).to_contain_text("onto:works_for")
        click(page, "Publish immutable release")
        expect(page.get_by_role("heading", name="Release v1")).to_be_visible()
        click(page, "2 · Sources")
        page.locator("#source-file").set_input_files(
            {
                "name": "Field.md",
                "mimeType": "text/markdown",
                "buffer": b"# Field\r\n\r\nConditions noted.\r\n",
            }
        )
        await_idle(page)
        click(page, "Capture text")
        expect(page.locator("#source-view").get_by_role("heading", name="Field.md")).to_be_visible()
        sources = page.request.get(f"{url}/api/state").json()["sources"]
        saved = page.request.get(f"{url}/api/sources/{sources[0]['id']}").json()
        assert saved["text"] == "# Field\r\n\r\nConditions noted.\r\n"
        verify_sample_switching(page)
        stage_and_publish(page, "Observatory roster")
        stage_and_publish(page, "Observatory bulletin")
        stage_and_publish(page, "Field directory")
        expect(page.locator("#status-review")).to_have_text("3 published")

        click(page, "4 · Graph & search")
        expect(page.locator("#graph-view")).to_contain_text("3 independent supports")
        expect(
            page.locator("#graph-view").get_by_role("heading", name="Graph + Sources visualization")
        ).to_be_visible()
        expect(page.locator("#graph-view .viz-legend")).to_contain_text("Person")
        expect(page.locator("#graph-view .viz-legend")).to_contain_text("Organization")
        page.get_by_label("Snapshot label").fill("Before changes")
        click(page, "Save current snapshot")
        expect(page.locator("#status-graph")).to_have_text("Saved snapshot")
        page.get_by_label("Include declared inference").check()
        click(page, "Search")
        expect(page.locator("#search-view")).to_contain_text(
            "Ada Vale works for North Observatory."
        )
        expect(page.locator("#search-view")).to_contain_text("2 derived edges")
        if page.locator("#status-index").inner_text() == "LanceDB available":
            click(page, "Open index settings")
            expect(page.get_by_role("heading", name="LanceDB index settings")).to_be_visible()
            click(page, "Build index for this snapshot")
            page.get_by_label("Vector strategy").select_option("ann")
            page.get_by_label("Vector dimension").fill("48")
            click(page, "Build index for this snapshot")
            expect(page.locator("#index-view")).to_contain_text("IVF_FLAT · hash fixture · 48D")
            expect(page.locator("#index-view")).to_contain_text("Exact cosine · hash fixture · 32D")
            click(page, "Back to Graph & search")
            exact = page.get_by_role(
                "option", name="Exact cosine · hash fixture · 32D", exact=False
            )
            page.get_by_label("Index generation").select_option(value=exact.get_attribute("value"))
            page.get_by_text("Ranking and traversal limits", exact=True).click()
            page.get_by_label("Hybrid candidates per leg").fill("8")
            click(page, "Search")
            expect(page.locator("#search-view")).to_contain_text("Indexed generation")
            expect(page.locator("#search-view")).to_contain_text(
                "Ada Vale works for North Observatory."
            )

        click(page, "6 · Maintain")
        verify_identity_decisions(page, url)
        expect(
            page.locator("#graph-view").get_by_role("heading", name="Graph + Sources visualization")
        ).to_be_visible()
        expect(page.locator("#graph-view .viz-legend")).to_contain_text("Person")
        expect(page.locator("#graph-view .viz-legend")).to_contain_text("Organization")

        click(page, "5 · Evolve ontology")
        click(page, "Capture Research note and suggest terms")
        expect(page.locator("#status-evolve")).to_have_text("1 to review")
        expect(page.locator("#evolution-view")).to_contain_text("2020")
        for select in page.get_by_label("Term decision").all():
            select.select_option("approve")
        for rationale in page.locator("#evolution-view").get_by_label("Rationale").all():
            rationale.fill("Verified against the Research note")
        click(page, "Publish reviewed release")
        expect(page.locator("#notice")).to_contain_text("Published v2")
        expect(page.locator("#status-ontology")).to_have_text("Release v2")
        expect(page.locator("#status-evolve")).to_have_text("1 released")
        page.reload()
        expect(page.get_by_role("heading", name="Release v2")).to_be_visible()
        verify_chapter_report(page)
        verify_extraction_job(page)
        verify_rule_citation(page)
        verify_parallel_job_activity(page, url)
        assert not errors, errors
        browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", help="Loopback URL of an empty demo workspace")
    verify(parser.parse_args().url)
