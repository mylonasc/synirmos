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
  ["index-config", "graph", [1, .5], [0, .5], "configuration"],
  ["graph", "maintain", [1, .35], [0, .35]],
  ["maintain", "graph", [0, .65], [1, .65], "feedback"],
];

export function connectWorkflow(map) {
  const buttons = [...map.querySelectorAll("[data-pane]")];
  const group = map.querySelector("#workflow-edges");
  const lines = edges.map(([from, to, , , kind]) => {
    const line = document.createElementNS("http://www.w3.org/2000/svg", "line");
    line.dataset.from = from;
    line.dataset.to = to;
    if (kind) line.classList.add(kind);
    line.setAttribute("marker-end", "url(#workflow-tip)");
    group.append(line);
    return line;
  });

  const observer = new ResizeObserver(() => {
    const {left, top} = map.getBoundingClientRect();
    const bounds = Object.fromEntries(buttons.map((button) => [button.dataset.pane, button.getBoundingClientRect()]));
    function port(id, [x, y]) {
      const box = bounds[id];
      // Leave a small gap between the arrow tip and the destination border.
      return [box.left - left + x * box.width + (x === 0 ? -3 : x === 1 ? 3 : 0),
        box.top - top + y * box.height + (y === 0 ? -3 : y === 1 ? 3 : 0)];
    }
    edges.forEach(([from, to, start, end], i) => {
      const [x1, y1] = port(from, start);
      const [x2, y2] = port(to, end);
      for (const [key, value] of Object.entries({x1, y1, x2, y2})) lines[i].setAttribute(key, value);
    });
  });
  observer.observe(map);
  buttons.forEach((button) => observer.observe(button));
}
