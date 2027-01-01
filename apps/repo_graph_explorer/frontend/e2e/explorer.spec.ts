import { expect, test } from "@playwright/test";

test.afterEach(async ({ page }) => {
  expect((await page.pageErrors()).map((error) => error.message)).toEqual([]);
});

test("find an implementation and verify a search citation against the pinned source", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("searchbox", { name: "Search the repository" }).fill("engine pipeline");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  const matches = page.getByRole("region", { name: "Search results" });
  const inspector = page.getByRole("region", { name: "Inspector" });
  await expect(matches.getByText(/hybrid ·/)).toBeVisible();
  await matches.getByRole("button", { name: /Class Engine/ }).click();
  await expect(inspector.getByRole("heading", { name: "Engine" })).toBeVisible();
  const graph = page.getByRole("region", { name: "Graph navigation" });
  const canvas = graph.getByRole("img", { name: "Interactive knowledge graph canvas" });
  await expect(canvas.locator('[data-neighbor="true"]').filter({ hasText: "src/pkg/core.py" })).toBeVisible();
  await graph.getByLabel("Highlight connected types").selectOption("Method");
  await expect(canvas.locator('[data-neighbor="true"]')).toHaveText("run");
  await expect(canvas.locator('[data-node-id][opacity="0.18"]').filter({ hasText: "src/pkg/core.py" }).first()).toBeVisible();
  await inspector.getByRole("button", { name: "Preview src/pkg/core.py from line 4" }).click();
  const reader = page.getByLabel("Pinned source reader");
  await expect(reader.getByLabel("Source lines")).toContainText("return value + 1");
  await expect(reader.getByText(/Lines 4–9 · commit/)).toBeVisible();
  await matches.getByRole("button", { name: /Runs the pipeline/ }).click();
  await expect(reader.getByText(/Lines 5–5 · commit/)).toBeVisible();
  await expect(reader.getByLabel("Source lines")).toContainText('"""Runs the pipeline."""');
  await expect(reader.getByLabel("Source lines")).not.toContainText("return value + 1");
});

test("run structural examples, follow a row, and inspect all direct connections by type", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Cypher query", exact: true }).click();
  const graph = page.getByRole("region", { name: "Graph navigation" });
  const inspector = page.getByRole("region", { name: "Inspector" });
  await page.getByRole("button", { name: "Run Folder tree", exact: true }).click();
  await expect(graph.getByText("Cypher · Folder tree")).toBeVisible();
  await expect(graph.getByRole("list", { name: "Graph links" })).toContainText("CONTAINS");
  await page.getByRole("button", { name: "Run Classes and their methods", exact: true }).click();
  await expect(graph.getByText("Cypher · Classes and their methods")).toBeVisible();
  await expect(page.getByRole("cell", { name: "Engine", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Inspect Engine (Class)", exact: true }).click();
  await expect(inspector.getByRole("heading", { name: "Engine" })).toBeVisible();
  await graph.getByLabel("Highlight connected types").selectOption("Method");
  await expect(graph.getByText("1 visible neighbors")).toBeVisible();
  await graph.getByRole("button", { name: "Explore connections" }).click();
  await expect(graph.getByText("Direct connections of Engine")).toBeVisible();
  const links = graph.getByRole("list", { name: "Graph links" });
  await expect(links).toContainText("Engine → run");
  await expect(links).toContainText("src/pkg/core.py → Engine");
  await graph.getByLabel("Connected node type").selectOption("Method");
  await expect(links.getByRole("listitem")).toHaveCount(1);
  await expect(links).toContainText("Engine → run");
  await graph.getByLabel("Connection direction").selectOption("in");
  await expect(graph.getByText("No direct connections match these filters.")).toBeVisible();
  await graph.getByLabel("Connection direction").selectOption("out");
  await graph.getByText(/Nodes in this view/).click();
  await graph.getByRole("button", { name: "Method run", exact: true }).press("Enter");
  await expect(inspector.getByRole("heading", { name: "run", exact: true })).toBeVisible();
  await graph.getByRole("button", { name: "Back" }).click();
  await expect(graph.getByText("Cypher · Classes and their methods")).toBeVisible();
  await expect(inspector.getByRole("heading", { name: "Engine" })).toBeVisible();
});

test("run parameters and distinguish invalid input, tabular results, and zero rows", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Cypher query", exact: true }).click();
  const editor = page.getByRole("textbox", { name: "Cypher query", exact: true });
  const params = page.getByRole("textbox", { name: "Query parameters as JSON" });
  const run = page.getByRole("button", { name: "Run read-only query" });
  const graph = page.getByRole("region", { name: "Graph navigation" });
  const canvas = graph.getByRole("img", { name: "Interactive knowledge graph canvas" });
  await page.getByRole("button", { name: "Run Parameterized name search" }).click();
  await expect(params).toHaveValue('{"needle":"__init__"}');
  await expect(run).toBeEnabled();
  await params.fill('{"needle":"Engine"}');
  await editor.press("Control+Enter");
  await expect(page.getByRole("button", { name: "Inspect Engine (Class)", exact: true })).toBeVisible();
  await params.fill("[]");
  await run.click();
  await expect(page.getByRole("alert")).toContainText("Parameters must be a JSON object");
  await expect(canvas).toBeVisible();
  await params.clear();
  await editor.fill("MATCH (n:Class) RETURN count(n) AS total");
  await run.click();
  await expect(page.getByRole("cell", { name: "1", exact: true })).toBeVisible();
  await expect(graph.getByText(/Table-only result/)).toBeVisible();
  await expect(canvas).toHaveCount(0);
  await editor.fill("MATCH (n:Class {name: 'NoSuchClass'}) RETURN id(n) AS node_id");
  await run.click();
  await expect(graph.getByText("The Cypher query matched no rows.")).toBeVisible();
  await page.getByRole("button", { name: "Full-text search" }).click();
  await page.getByRole("button", { name: "Cypher query", exact: true }).click();
  await expect(editor).toHaveValue(/NoSuchClass/);
});

test("browse schema at a narrow viewport without horizontal page overflow", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  const schema = page.getByRole("region", { name: "Graph schema" });
  const graph = page.getByRole("region", { name: "Graph navigation" });
  await schema.getByRole("button", { name: /^Class\s+1$/ }).click();
  await schema.getByRole("button", { name: "Browse selected labels" }).click();
  await expect(graph.getByText("Browsing Class", { exact: true })).toBeVisible();
  await graph.getByRole("button", { name: "Overview" }).click();
  await expect(graph.getByText(/Repository structure/)).toBeVisible();
  await page.getByRole("button", { name: "Cypher query", exact: true }).click();
  await page.getByRole("button", { name: "Run Folder tree" }).click();
  await expect(page.getByRole("table")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});

test("copy a filtered graph view and reopen it only against its pinned snapshot", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.goto("/");
  await page.getByRole("button", { name: "Cypher query", exact: true }).click();
  await page.getByRole("button", { name: "Run Classes and their methods" }).click();
  await page.getByRole("button", { name: "Inspect Engine (Class)" }).click();
  const graph = page.getByRole("region", { name: "Graph navigation" });
  await graph.getByRole("button", { name: "Explore connections" }).click();
  await graph.getByLabel("Connected node type").selectOption("Method");
  await graph.getByLabel("Connection relationship").selectOption("DEFINES");
  await graph.getByLabel("Connection direction").selectOption("out");
  const schema = page.getByRole("region", { name: "Graph schema" });
  await schema.getByRole("button", { name: /^Class\s+\d+$/ }).click();
  await schema.getByRole("button", { name: /^Method\s+\d+$/ }).click({ modifiers: ["Control"] });
  await schema.getByRole("button", { name: "Filter compatible relations" }).click();
  await graph.getByRole("button", { name: "Copy view link" }).click();
  await expect(graph.getByRole("status").getByText("Copied", { exact: true })).toBeVisible();
  const link = new URL(await page.evaluate(() => navigator.clipboard.readText()));
  const other = await context.newPage();
  const cypherRequests: string[] = [];
  other.on("request", (request) => { if (request.method() === "POST") cypherRequests.push(request.url()); });
  await other.goto(link.href);
  const restored = other.getByRole("region", { name: "Graph navigation" });
  await expect(restored.getByLabel("Connected node type")).toHaveValue("Method");
  await expect(restored.getByLabel("Connection relationship")).toHaveValue("DEFINES");
  await expect(restored.getByLabel("Connection direction")).toHaveValue("out");
  const restoredSchema = other.getByRole("region", { name: "Graph schema" });
  await expect(restoredSchema.getByRole("button", { name: /^Class\s+\d+$/ })).toHaveAttribute("aria-pressed", "true");
  await expect(restoredSchema.getByRole("button", { name: /^Method\s+\d+$/ })).toHaveAttribute("aria-pressed", "true");
  await expect(restoredSchema.getByRole("button", { name: /^DEFINES\s+\d+$/ })).toHaveAttribute("aria-pressed", "true");
  await expect(restored.getByRole("list", { name: "Graph links" })).toContainText("Engine → run");
  await expect(other.getByRole("region", { name: "Inspector" }).getByRole("heading", { name: "Engine" })).toBeVisible();

  // The fallback fixture has the same Git commit but is a different snapshot.
  const pinnedReads: string[] = [];
  other.on("request", (request) => {
    if (/\/api\/(neighborhood|node)\?/.test(request.url())) pinnedReads.push(request.url());
  });
  link.port = String(Number(link.port) + 1);
  await other.goto(link.href);
  await expect(other.getByRole("alert")).toContainText("belongs to a different snapshot");
  await expect(restored.getByText(/Repository structure/)).toBeVisible();
  await expect(restored.getByLabel("Connected node type")).toHaveCount(0);
  expect(cypherRequests).toEqual([]);
  expect(pinnedReads).toEqual([]);
});

test("multi-select schema labels and relationships without replacing a Cypher plot", async ({ page }) => {
  await page.goto("/");
  const writes: string[] = [];
  page.on("request", (request) => { if (request.method() === "POST") writes.push(request.url()); });
  await page.getByRole("button", { name: "Cypher query", exact: true }).click();
  await page.getByRole("textbox", { name: "Cypher query", exact: true }).fill(
    "MATCH (a)-[r]->(b) WHERE type(r) IN ['DEFINES', 'IMPORTS', 'OF_FILE'] " +
    "RETURN id(a) AS src_id, type(r) AS predicate, id(b) AS dst_id",
  );
  await page.getByRole("button", { name: "Run read-only query" }).click();
  const graph = page.getByRole("region", { name: "Graph navigation" });
  const links = graph.getByRole("list", { name: "Graph links" });
  await expect(links).toContainText("OF_FILE");
  const rows = page.getByRole("table").getByRole("row");
  await expect(rows.nth(1)).toBeVisible();
  const rowCount = await rows.count();
  const schema = page.getByRole("region", { name: "Graph schema" });
  const chip = (name: string) => schema.getByRole("button", { name: new RegExp(`^${name}\\s+\\d+$`) });
  await chip("Class").click();
  await expect(graph.getByText("1 nodes · 0 edges", { exact: true })).toBeVisible();
  await chip("Method").click({ modifiers: ["Control"] });
  await chip("FileVersion").click({ modifiers: ["Meta"] });
  await schema.getByRole("checkbox", { name: "Add to selection" }).check();
  await chip("ImportReference").press("Enter");
  await expect(chip("Class")).toHaveAttribute("aria-pressed", "true");
  await expect(chip("Method")).toHaveAttribute("aria-pressed", "true");
  await expect(chip("ImportReference")).toHaveAttribute("aria-pressed", "true");
  await expect(links).not.toContainText("OF_FILE");
  await expect(links).toContainText("Engine → run");
  await expect(links).toContainText("IMPORTS");
  await schema.getByRole("checkbox", { name: "Add to selection" }).uncheck();
  await chip("DEFINES").click();
  await expect(links).not.toContainText("IMPORTS");
  await chip("IMPORTS").click({ modifiers: ["Control"] });
  await expect(links).toContainText("IMPORTS");
  await chip("DEFINES").click({ modifiers: ["Control"] });
  await expect(links).not.toContainText("DEFINES");
  await schema.getByRole("button", { name: "Filter compatible relations" }).click();
  await expect(chip("DEFINES")).toHaveAttribute("aria-pressed", "true");
  await expect(chip("IMPORTS")).toHaveAttribute("aria-pressed", "true");
  await expect(chip("OF_FILE")).toHaveAttribute("aria-pressed", "false");
  await expect(links).toContainText("DEFINES");
  await chip("ImportReference").click();
  await schema.getByRole("button", { name: "Filter compatible relations" }).click();
  await expect(schema.getByText(/No relationship types selected/)).toBeVisible();
  await expect(links).toHaveCount(0);
  await schema.getByRole("button", { name: "Clear plot filters" }).click();
  await expect(links).toContainText("OF_FILE");
  await expect(rows).toHaveCount(rowCount);
  expect(writes).toHaveLength(1);
});

test("copy an agent handoff with the open citation and stable graph identity", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.goto("/");
  await page.getByRole("searchbox", { name: "Search the repository" }).fill("engine pipeline");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await page.getByRole("region", { name: "Search results" }).getByRole("button", { name: /Runs the pipeline/ }).click();
  const inspector = page.getByRole("region", { name: "Inspector" });
  await expect(inspector.getByLabel("Pinned source reader").getByText(/Lines 5–5/)).toBeVisible();
  await inspector.getByRole("button", { name: "Copy agent handoff" }).click();
  await expect(inspector.getByRole("status").getByText("Copied", { exact: true })).toBeVisible();
  const packet = JSON.parse(await page.evaluate(() => navigator.clipboard.readText()));
  expect(packet).toMatchObject({
    format: "synirmos.repo-node-handoff.v1",
    node: { name: "Engine", labels: ["Class"], path: "src/pkg/core.py", line: 4 },
    source: { path: "src/pkg/core.py", start_line: 5, end_line: 5, kind: "citation", truncated: false,
      text: '    """Runs the pipeline."""\n' },
  });
  expect(packet.source.commit).toBe(packet.snapshot.commit);
  const params = new URLSearchParams(new URL(packet.view_url).hash.slice(1));
  expect(params.get("snapshot")).toBe(packet.snapshot.id);
  expect(params.get("node")).toBe(packet.node.id);
  expect(packet.direct_links.outgoing.links).toEqual(expect.arrayContaining([
    expect.objectContaining({ predicate: "DEFINES", name: "run" }),
  ]));
});
