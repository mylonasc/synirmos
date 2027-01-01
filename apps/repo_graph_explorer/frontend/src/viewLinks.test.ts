import { expect, test } from "vitest";
import { openViewLink, viewLink } from "./viewLinks";

const snapshot = "1234";
const base = "http://localhost:8791/?old=1#old";

test("restore bounded browse scope and cursor without carrying unrelated page state", () => {
  const search = "label=Folder&label=File&hops=2&predicate=CONTAINS&cursor=YWJjZA%3D%3D";
  const link = new URL(viewLink(base, snapshot, { kind: "query", search, title: "Overview" }, "entity:abc"));
  expect(link.search).toBe("");
  expect(openViewLink(link.hash, snapshot)).toEqual({
    view: { kind: "query", title: "Browsing Folder, File", search }, node: "entity:abc",
  });
});

test("reject unsupported view kinds, injected query parameters, and out-of-range controls", () => {
  const prefix = `#explore=1&snapshot=${snapshot}`;
  for (const hash of [
    `${prefix}&view=projection&query=RETURN%201`,
    `${prefix}&view=query&scope=cypher%3DRETURN%2B1`,
    `${prefix}&view=query&scope=fanout%3D999`,
    `${prefix}&view=neighbors&id=entity%3Aabc&direction=diagonal`,
  ]) {
    expect(openViewLink(hash, snapshot)).toMatchObject({ error: expect.stringContaining("invalid") });
  }
});

test("preserve a deliberately empty relationship filter when sharing a browse view", () => {
  const plot = { labels: ["ImportReference"], predicates: [] };
  const link = new URL(viewLink(base, snapshot, { kind: "query", title: "Saved traversal", search: "", plot }, null));
  expect(openViewLink(link.hash, snapshot)).toMatchObject({ view: { plot } });
});
