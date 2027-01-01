import { api, type NodeDetail, type SourceLocation, type Summary } from "./api";

export type OpenSource = { location: SourceLocation; preview: boolean };

const LINKS_PER_DIRECTION = 12;
const EXCERPT_LINES = 40;

/** Build an explicitly requested, bounded packet. Source text comes only from the snapshot. */
export async function nodeHandoff(snapshot: Summary, node: NodeDetail, link: string, openSource: OpenSource | null) {
  const props = node.properties;
  const selection = openSource ?? (node.source_preview ? { location: node.source_preview, preview: true } : null);
  let source = null;
  let sourceNote = "No captured source is associated with this selection.";
  if (selection) {
    const { location, preview } = selection;
    try {
      const read = await api.source(location.path, location.start_line,
        Math.min(location.end_line, location.start_line + EXCERPT_LINES - 1), preview);
      source = {
        ...read,
        kind: preview ? "preview" : "citation",
        citation_range: preview ? null : { start_line: location.start_line, end_line: location.end_line },
        truncated: read.truncated || (!preview && read.end_line < location.end_line),
      };
      sourceNote = "";
    } catch {
      sourceNote = "The requested captured source could not be read. No source text is included.";
    }
  }
  const firstLinks = (links: NodeDetail["outgoing"]) => ({
    links: links.slice(0, LINKS_PER_DIRECTION), truncated: links.length > LINKS_PER_DIRECTION,
  });
  return JSON.stringify({
    format: "synirmos.repo-node-handoff.v1",
    snapshot: {
      id: snapshot.snapshot_id, repository: snapshot.github_url ?? snapshot.repository,
      commit: snapshot.commit, built_at: snapshot.built_at,
    },
    view_url: link,
    node: {
      id: node.id, labels: node.labels,
      name: typeof props.name === "string" ? props.name : typeof props.path === "string" ? props.path : node.id,
      path: typeof props.path === "string" ? props.path : null,
      line: typeof props.line === "number" ? props.line : null,
      qualified_name: typeof props.qualified_name === "string" ? props.qualified_name : null,
    },
    direct_links: { outgoing: firstLinks(node.outgoing), incoming: firstLinks(node.incoming) },
    source,
    ...(sourceNote ? { source_note: sourceNote } : {}),
  }, null, 2);
}
