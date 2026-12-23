"""Exercise the actual UI against an empty disposable, running local workspace."""

import argparse
import os

from playwright.sync_api import expect, sync_playwright


def await_idle(page):
    notice = page.locator("#notice")
    expect(notice).not_to_have_attribute("aria-busy", "true")
    assert "error" not in (notice.get_attribute("class") or ""), notice.inner_text()


def click(page, label):
    page.get_by_role("button", name=label, exact=True).click()
    await_idle(page)


def stage_and_publish(page, sample):
    click(page, "2 · Sources")
    click(page, sample)
    expect(page.locator("#source-view").get_by_role("heading", name=sample)).to_be_visible()
    expect(page.locator("#capture").get_by_label("Title")).to_have_value(sample)
    assert page.get_by_label("Original text").input_value()
    click(page, "3 · Extract & review")
    click(page, "Stage proposal")
    page.get_by_label("Review rationale").fill("Verified in the sample source")
    click(page, "Approve candidates")
    click(page, "Publish approved candidates")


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
        stage_and_publish(page, "Observatory roster")
        stage_and_publish(page, "Observatory bulletin")
        stage_and_publish(page, "Field directory")

        click(page, "4 · Graph & search")
        expect(page.locator("#graph-view")).to_contain_text("3 independent supports")
        page.get_by_label("Snapshot label").fill("Before changes")
        click(page, "Save current snapshot")
        page.get_by_label("Include declared inference").check()
        click(page, "Search")
        expect(page.locator("#search-view")).to_contain_text(
            "Ada Vale works for North Observatory."
        )
        expect(page.locator("#search-view")).to_contain_text("2 derived edges")
        if page.locator("#index-tools").is_visible():
            click(page, "Build index for this snapshot")
            click(page, "Search")
            expect(page.locator("#search-view")).to_contain_text("Indexed generation")
            expect(page.locator("#search-view")).to_contain_text(
                "Ada Vale works for North Observatory."
            )

        click(page, "6 · Maintain")
        for control, name in (("#left", "Ada Vale"), ("#right", "A. Vale")):
            select = page.locator(control)
            label = next(
                x for x in select.locator("option").all_text_contents() if x.startswith(name)
            )
            select.select_option(label=label)
        page.locator("#merge").get_by_label("Rationale").fill("Verified alias in the directory")
        click(page, "Approve same identity")
        click(page, "Evaluate current identity and inferred facts")
        expect(page.locator("#reason-view")).to_contain_text("1 reviewed equivalence classes")
        decision = page.locator("#maintenance-view article").filter(
            has_text="Active identity decision"
        )
        decision.get_by_label("Rationale").fill("Undo the decision")
        click(page, "Undo identity decision")
        support = (
            page.locator("#maintenance-view article").filter(has_text="Retract this support").first
        )
        support.get_by_label("Rationale").fill("Withdraw one source support")
        support.get_by_role("button", name="Retract this support").click()
        await_idle(page)
        expect(page.locator("#maintenance-view")).to_contain_text("2 independent supports")
        click(page, "4 · Graph & search")
        expect(page.locator("#graph-view")).to_contain_text("3 independent supports")

        click(page, "5 · Evolve ontology")
        click(page, "Capture Research note and suggest terms")
        expect(page.locator("#evolution-view")).to_contain_text("2020")
        for select in page.get_by_label("Term decision").all():
            select.select_option("approve")
        for rationale in page.locator("#evolution-view").get_by_label("Rationale").all():
            rationale.fill("Verified against the Research note")
        click(page, "Publish reviewed release")
        expect(page.locator("#notice")).to_contain_text("Published v2")
        page.reload()
        expect(page.get_by_role("heading", name="Release v2")).to_be_visible()
        assert not errors, errors
        browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", help="Loopback URL of an empty demo workspace")
    verify(parser.parse_args().url)
