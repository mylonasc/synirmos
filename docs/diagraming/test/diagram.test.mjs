import assert from 'node:assert/strict';
import { access, readFile } from 'node:fs/promises';
import { test } from 'node:test';
import { render } from '../export.mjs';
import { diagrams } from '../src/diagram.mjs';
import { labelWidth, ports } from '../src/geometry.mjs';
import { arrowLabels, categories, defaultTheme, themes } from '../src/themes.mjs';

const root = new URL('../../../', import.meta.url);
const isInside = ([x, y], [width, height]) => x >= 0 && x <= width && y >= 0 && y <= height;

test('every theme defines a color for every legend entry', () => {
  assert.ok(themes[defaultTheme]);
  for (const theme of Object.values(themes)) {
    assert.deepEqual(Object.keys(theme.tones), Object.keys(categories));
    assert.deepEqual(Object.keys(theme.arrows), Object.keys(arrowLabels));
    assert.deepEqual(Object.keys(theme.colors), Object.keys(themes[defaultTheme].colors));
  }
});

for (const [name, view] of Object.entries(diagrams)) {
  const nodes = new Map(view.nodes.map(node => [node.id, node]));
  const edges = new Map(view.edges.map(edge => [edge.id, edge]));

  test(`${name}: nodes have copy, valid bounds and existing source links`, async () => {
    assert.equal(nodes.size, view.nodes.length, 'duplicate node ID');
    for (const { id, x, y, width, height, title, tag, category, lines, info, api, path } of nodes.values()) {
      assert.ok(title && tag && lines?.length && Object.hasOwn(categories, category) && info && api && path,
        `${id}: incomplete card`);
      assert.ok(width > 0 && height > 0 && isInside([x, y], view.size)
        && isInside([x + width, y + height], view.size), `${id}: outside canvas`);
      await access(new URL(path, root));
    }
  });

  test(`${name}: workspace contains its knowledge-base cards, not upstream producers`, () => {
    const { title, bounds: [x, y, width, height], members } = view.group;
    assert.ok(title && width > 0 && height > 0 && isInside([x, y], view.size)
      && isInside([x + width, y + height], view.size));
    assert.deepEqual(new Set(members), new Set([...nodes.keys()].filter(id => !['sources', 'parse', 'extract'].includes(id))));
    for (const n of nodes.values()) {
      if (members.includes(n.id)) {
        assert.ok(n.x > x && n.y > y && n.x + n.width < x + width && n.y + n.height < y + height,
          `${n.id}: not enclosed by workspace`);
      } else {
        assert.ok(n.x + n.width <= x || n.x >= x + width || n.y + n.height <= y || n.y >= y + height,
          `${n.id}: overlaps workspace`);
      }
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

  test(`${name}: both palettes export the workspace, legends and implementation labels`, () => {
    for (const theme of Object.values(themes)) {
      const svg = render(view, theme);
      assert.ok(svg.includes(`fill="${theme.colors.group}"`) && svg.includes(view.group.title));
      for (const label of [...Object.values(categories), ...Object.values(arrowLabels)]) {
        assert.ok(svg.includes(label.replaceAll('&', '&amp;')), `missing SVG legend: ${label}`);
      }
      for (const [title, implementation] of [['GraphDB', 'GestaltDB'], ['Hybrid vector index', 'LanceDB']]) {
        assert.ok(svg.includes(`class="node-title">${title}</text>`));
        assert.ok(svg.includes(`class="node-copy">Implementation: ${implementation}</text>`));
      }
    }
  });
}
