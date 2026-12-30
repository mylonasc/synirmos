import assert from 'node:assert/strict';
import { access, readFile } from 'node:fs/promises';
import { test } from 'node:test';
import { render } from '../export.mjs';
import { diagrams } from '../src/diagram.mjs';
import { labelWidth, ports, tones } from '../src/geometry.mjs';

const root = new URL('../../../', import.meta.url);
const isInside = ([x, y], [width, height]) => x >= 0 && x <= width && y >= 0 && y <= height;

for (const [name, view] of Object.entries(diagrams)) {
  const nodes = new Map(view.nodes.map(node => [node.id, node]));
  const edges = new Map(view.edges.map(edge => [edge.id, edge]));

  test(`${name}: nodes have copy, valid bounds and existing source links`, async () => {
    assert.equal(nodes.size, view.nodes.length, 'duplicate node ID');
    for (const { id, x, y, width, height, title, tag, tone, lines, info, api, path } of nodes.values()) {
      assert.ok(title && tag && lines?.length && tones[tone] && info && api && path, `${id}: incomplete card`);
      assert.ok(width > 0 && height > 0 && isInside([x, y], view.size)
        && isInside([x + width, y + height], view.size), `${id}: outside canvas`);
      await access(new URL(path, root));
    }
  });

  test(`${name}: connectors route between valid ports and labels clear the cards`, () => {
    assert.equal(edges.size, view.edges.length, 'duplicate edge ID');
    const endpoint = (id, port) => {
      assert.ok(nodes.has(id), `unknown node ${id}`);
      assert.ok(Object.hasOwn(ports, port), `unknown port ${port}`);
      const { x, y, width, height } = nodes.get(id);
      return [x + ports[port][0] * width, y + ports[port][1] * height];
    };
    for (const { id, source, from, target, to, via = [], label } of edges.values()) {
      const points = [endpoint(source, from), ...via, endpoint(target, to)];
      for (const [i, point] of points.entries()) {
        assert.ok(isInside(point, view.size), `${id}: point outside canvas`);
        if (i) {
          const [px, py] = points[i - 1];
          assert.ok((px === point[0]) !== (py === point[1]), `${id}: route segment must follow one axis`);
        }
      }
      if (!label) continue;
      const [copy, x, y] = label;
      const half = labelWidth(copy) / 2;
      assert.ok(isInside([x - half, y - 11], view.size) && isInside([x + half, y + 11], view.size),
        `${id}: label outside canvas`);
      for (const n of nodes.values()) {
        assert.ok(x + half <= n.x || x - half >= n.x + n.width || y + 11 <= n.y || y - 11 >= n.y + n.height,
          `${id}: label overlaps ${n.id}`);
      }
    }
  });

  test(`${name}: tour steps highlight valid nodes and both ends of active edges`, () => {
    for (const [title, copy, highlighted, active] of view.steps) {
      assert.ok(title && copy && highlighted.length && active.length);
      for (const id of highlighted) assert.ok(nodes.has(id), `${title}: unknown node ${id}`);
      for (const id of active) {
        const edge = edges.get(id);
        assert.ok(edge, `${title}: unknown edge ${id}`);
        assert.ok(highlighted.includes(edge.source) && highlighted.includes(edge.target),
          `${title}: ${id} connects to an unhighlighted node`);
      }
    }
  });

  test(`${name}: committed SVG matches the current definition`, async () => {
    const svg = await readFile(new URL(`../assets/architecture-${name}.svg`, import.meta.url), 'utf8');
    assert.equal(svg, render(view), 'run npm run export to refresh the SVG');
  });
}
