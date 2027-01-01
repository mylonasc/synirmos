import { expect, test } from "@playwright/test";

test("filter a real repository Cypher plot to classes, methods, and compatible links", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Cypher query", exact: true }).click();
  await page.getByRole("button", { name: "Run Classes and their methods", exact: true }).click();
  const graph = page.getByRole("region", { name: "Graph navigation" });
  const links = graph.getByRole("list", { name: "Graph links" });
  await expect(links).toContainText("DEFINES");
  const schema = page.getByRole("region", { name: "Graph schema" });
  await schema.getByRole("button", { name: /^Class\s+\d+$/ }).click();
  await expect(links).toHaveCount(0);
  await schema.getByRole("button", { name: /^Method\s+\d+$/ }).click({ modifiers: ["Control"] });
  await schema.getByRole("button", { name: "Filter compatible relations" }).click();
  await expect(schema.getByRole("button", { name: /^DEFINES\s+\d+$/ })).toHaveAttribute("aria-pressed", "true");
  await expect(schema.getByRole("button", { name: /^IMPORTS\s+\d+$/ })).toHaveAttribute("aria-pressed", "false");
  await expect(links).toContainText("DEFINES");
  await expect(page.getByRole("table")).toBeVisible();
});

test("locate and hand off the TfGNNsMPNN class in the pinned tf_gnns snapshot", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.goto("/");
  await expect(page.getByRole("link", { name: "86e3c0db", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Cypher query", exact: true }).click();
  const editor = page.getByRole("textbox", { name: "Cypher query", exact: true });
  await editor.fill("MATCH (c:Class {name: $class}) RETURN id(c) AS node_id, c.name AS name, c.path AS path");
  await page.getByRole("textbox", { name: "Query parameters as JSON" }).fill('{"class":"TfGNNsMPNN"}');
  await page.getByRole("button", { name: "Run read-only query" }).click();
  // Two different files define this class name; use its path to choose the implementation.
  const row = page.getByRole("row").filter({ has: page.getByRole("cell", {
    name: "benchmarks/ogbg_molhiv_mpnn/run_tfgnns_backend.py", exact: true,
  }) });
  await row.getByRole("button", { name: "Inspect TfGNNsMPNN (Class)", exact: true }).click();
  const graph = page.getByRole("region", { name: "Graph navigation" });
  await graph.getByRole("button", { name: "Explore connections" }).click();
  await graph.getByLabel("Connected node type").selectOption("Method");
  await graph.getByLabel("Connection relationship").selectOption("DEFINES");
  await expect(graph.getByRole("list", { name: "Graph links" })).toContainText("TfGNNsMPNN → __init__");
  const inspector = page.getByRole("region", { name: "Inspector" });
  await inspector.getByRole("button", { name: /Preview .*\.py from line/ }).click();
  const reader = page.getByLabel("Pinned source reader");
  await expect(reader.getByLabel("Source lines")).toContainText("class TfGNNsMPNN");
  await expect(reader.getByRole("link", { name: "Open on GitHub" })).toHaveAttribute("href", /mylonasc\/tf_gnns\/blob\/86e3c0db83fa290d25169817423b9fd308ba058c\//);
  await inspector.getByRole("button", { name: "Copy agent handoff" }).click();
  await expect(inspector.getByText("Copied", { exact: true })).toBeVisible();
  const packet = JSON.parse(await page.evaluate(() => navigator.clipboard.readText()));
  expect(packet.snapshot.commit).toBe("86e3c0db83fa290d25169817423b9fd308ba058c");
  expect(packet.source.text).toContain("class TfGNNsMPNN");
  expect(packet.source.kind).toBe("preview");
});

test("page a high-degree file version without losing the anchor", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Cypher query", exact: true }).click();
  await page.getByRole("textbox", { name: "Cypher query", exact: true }).fill(
    "MATCH (v:FileVersion {path: 'tf_gnns/graphnet_utils.py'}) RETURN id(v) AS node_id",
  );
  await page.getByRole("button", { name: "Run read-only query" }).click();
  await page.getByRole("button", { name: "Inspect tf_gnns/graphnet_utils.py (FileVersion)", exact: true }).click();
  const graph = page.getByRole("region", { name: "Graph navigation" });
  await graph.getByRole("button", { name: "Explore connections" }).click();
  await graph.getByLabel("Connection direction").selectOption("out");
  const links = graph.getByRole("list", { name: "Graph links" }).getByRole("listitem");
  await expect(links).toHaveCount(40);
  const firstPage = await links.allTextContents();
  await graph.getByRole("button", { name: "Next page" }).click();
  await expect(graph.getByText("Last page")).toBeVisible();
  await expect(links).toHaveCount(2);
  expect((await links.allTextContents()).filter((link) => firstPage.includes(link))).toEqual([]);
  await expect(graph.getByText("Selected:")).toContainText("tf_gnns/graphnet_utils.py");
  await graph.getByRole("button", { name: "First page" }).click();
  await expect(links).toHaveCount(40);
});
