// Ports use normalized card coordinates and the side React Flow should attach to.
export const ports = {
  n: [0.5, 0, 'top'], e: [1, 0.5, 'right'], s: [0.5, 1, 'bottom'], w: [0, 0.5, 'left'],
  sw: [0.25, 1, 'bottom'], se: [0.75, 1, 'bottom'],
};

export const tones = {
  blue: { fill: '#eef5ff', border: '#b5cae6', ink: '#214e87', accent: '#3966a3' },
  violet: { fill: '#f7f0fc', border: '#d8c5e9', ink: '#663785', accent: '#8252a5' },
  amber: { fill: '#fdf3e4', border: '#e5c797', ink: '#73470c', accent: '#9c6719' },
  teal: { fill: '#e9f7f4', border: '#b1d8d0', ink: '#175b51', accent: '#237d70' },
};

export function route(nodes, edge) {
  const point = (id, port) => {
    const node = nodes.find(n => n.id === id);
    const [x, y] = ports[port];
    return [node.x + x * node.width, node.y + y * node.height];
  };
  const points = [point(edge.source, edge.from), ...(edge.via ?? []), point(edge.target, edge.to)];
  // Round orthogonal corners without changing the entry or exit direction.
  let path = `M ${points[0].join(' ')}`;
  for (let i = 1; i < points.length - 1; i++) {
    const p = points[i];
    const toward = (q) => {
      const distance = Math.hypot(q[0] - p[0], q[1] - p[1]);
      const t = distance ? Math.min(8 / distance, 0.5) : 0;
      return [p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1])];
    };
    path += ` L ${toward(points[i - 1]).join(' ')} Q ${p.join(' ')} ${toward(points[i + 1]).join(' ')}`;
  }
  return `${path} L ${points.at(-1).join(' ')}`;
}

export const edgeColor = edge => edge.optional ? '#865aa1' : '#385773';

export function labelWidth(text) {
  return 7.1 * text.length + 16;
}
