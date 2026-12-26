// Connect real navigation buttons rather than sizing text inside a static SVG.
// Port coordinates are fractions along a button's bounds, in [x, y] order.
const edges = [
  ["ontology", "review", [.7, 1], [.15, 0]],
  ["sources", "review", [.5, 1], [.5, 0]],
  ["sources", "evolve", [.5, 0], [.5, 1]],
  ["models", "review", [.3, 1], [.85, 0], "configuration"],
  ["models", "evolve", [.3, 0], [.85, 1], "configuration"],
  ["evolve", "ontology", [.15, 1], [.7, 0], "feedback"],
  ["review", "graph", [.5, 1], [.5, 0]],
  ["graph", "review", [.84, 0], [.84, 1], "context"],
  ["graph", "review", [.18, 0], [.18, 1], "manual"],
  // Route cited evidence through the gap above the bottom row and up the left gutter.
  ["graph", "evolve", [.08, 0], [0, .5], "manual", ([x, y], [, targetY]) => [[x, y - 7], [3, y - 7], [3, targetY]]],
  ["index-config", "graph", [1, .5], [0, .5], "configuration"],
  ["graph", "maintain", [1, .35], [0, .35]],
  ["maintain", "graph", [0, .65], [1, .65], "feedback"],
  ["graph", "rules", [.5, 1], [.5, 0]],
];

export function connectWorkflow(map, customEdges = edges, groupId = "workflow-edges", tipId = "workflow-tip") {
  const buttons = [...map.querySelectorAll("[data-pane], [data-simple-pane]")];
  const group = map.querySelector(`#${groupId}`);
  const keyOf = (button) => button.dataset.pane || button.dataset.simplePane;
  const lines = customEdges.map(([from, to, , , kind]) => {
    const line = document.createElementNS("http://www.w3.org/2000/svg", "polyline");
    line.dataset.from = from;
    line.dataset.to = to;
    if (kind) line.classList.add(kind);
    line.setAttribute("marker-end", `url(#${tipId})`);
    group.append(line);
    return line;
  });

  const observer = new ResizeObserver(() => {
    const {left, top, width, height} = map.getBoundingClientRect();
    if (!width || !height) return;
    const bounds = Object.fromEntries(buttons.map((button) => [keyOf(button), button.getBoundingClientRect()]));
    function port(id, [x, y]) {
      const box = bounds[id];
      if (!box) return [0, 0];
      // Leave a small gap between the arrow tip and the destination border.
      return [box.left - left + x * box.width + (x === 0 ? -3 : x === 1 ? 3 : 0),
        box.top - top + y * box.height + (y === 0 ? -3 : y === 1 ? 3 : 0)];
    }
    customEdges.forEach(([from, to, start, end, , via], i) => {
      const first = port(from, start);
      const last = port(to, end);
      const points = [first, ...(via ? via(first, last) : []), last];
      lines[i].setAttribute("points", points.map(([x, y]) => `${x},${y}`).join(" "));
    });
  });
  observer.observe(map);
  buttons.forEach((button) => observer.observe(button));
}

export const SIMPLE_WORKFLOW_EDGES = [
  ["simple-ontology", "simple-ingest", [1, .5], [0, .5]],
  ["simple-models", "simple-ingest", [0, .5], [1, .5], "configuration"],
  ["simple-ingest", "simple-explore", [.4, 1], [.4, 0]],
  ["simple-explore", "simple-ingest", [.68, 0], [.68, 1], "context"],
  ["simple-index", "simple-explore", [1, .5], [0, .5], "configuration"],
  ["simple-explore", "simple-cypher", [1, .5], [0, .5]],
];
