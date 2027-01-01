import { expect, test } from "@playwright/test";

test("literal search without an index filters hits and opens the exact captured citation", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("combobox", { name: "Search mode" }).locator("option:checked")).toHaveText("Literal (no index)");
  await page.getByRole("searchbox", { name: "Search the repository" }).fill("pipeline");
  await page.getByLabel("Entity label").selectOption("Class");
  const path = page.getByLabel("Path prefix filter");
  const search = page.getByRole("button", { name: "Search", exact: true });
  await path.fill("docs/");
  await search.click();
  const matches = page.getByRole("region", { name: "Search results" });
  await expect(matches.getByText(/No matches/)).toBeVisible();
  await path.fill("src/pkg/");
  await search.click();
  await expect(matches.getByText("cypher-contains · partial")).toBeVisible();
  await matches.getByRole("button", { name: /Runs the pipeline/ }).click();
  const reader = page.getByLabel("Pinned source reader");
  await expect(reader.getByText(/Lines 5–5 · commit/)).toBeVisible();
  await expect(reader.getByLabel("Source lines")).toContainText('"""Runs the pipeline."""');
  await expect(page.getByRole("region", { name: "Inspector" }).getByRole("heading", { name: "Engine" })).toBeVisible();
});
