import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { pathToFileURL } from 'node:url';
import { diagrams } from './src/diagram.mjs';
import { labelWidth, route } from './src/geometry.mjs';
import { arrowKind, arrowLabels, categories, defaultTheme, themes } from './src/themes.mjs';

const esc = (s) => String(s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&apos;' })[c]);
const text = (x, y, cls, value) => `<text x="${x}" y="${y}" class="${cls}">${esc(value)}</text>`;

export function render(view, theme = themes[defaultTheme]) {
  const { colors: c, tones, arrows } = theme;
  const [w, h] = view.size;
  const height = h + 172;
  const marker = (id, color) => `<marker id="${id}" markerWidth="13" markerHeight="13" refX="10" refY="6" viewBox="0 0 12 12" markerUnits="userSpaceOnUse" orient="auto"><path d="M1 1 10 6 1 11Z" fill="${color}"/></marker>`;
  const edges = view.edges.map(edge => {
    const kind = arrowKind(edge);
    return `<path d="${route(view.nodes, edge)}" fill="none" stroke="${arrows[kind].line}" stroke-width="2.5"${edge.optional ? ' stroke-dasharray="6 5"' : ''} marker-end="url(#${kind})"/>`;
  }).join('\n');
  const labels = view.edges.flatMap(({ label }) => {
    if (!label) return [];
    const [copy, x, y] = label;
    const width = labelWidth(copy);
    return `<rect x="${x - width / 2}" y="${y - 11}" width="${width}" height="22" rx="9" fill="${c.surface}" stroke="${c.border}"/><text x="${x}" y="${y + 4}" text-anchor="middle" class="edge-label">${esc(copy)}</text>`;
  }).join('\n');
  const nodes = view.nodes.map(n => {
    const t = tones[n.category];
    const copy = n.implementation ? [`Implementation: ${n.implementation}`, ...n.lines] : n.lines;
    return `<g transform="translate(${n.x} ${n.y})"><title>${esc(n.title)} — ${esc(n.info)}</title>
<rect y="3" width="${n.width}" height="${n.height}" rx="14" fill="${c.shadow}"/><rect width="${n.width}" height="${n.height}" rx="14" fill="${t.fill}" stroke="${t.border}"/>
<rect x="14" y="14" width="9" height="9" rx="3" fill="${t.accent}"/><text x="30" y="23" class="tag" fill="${t.ink}">${esc(n.tag.toUpperCase())}</text>
${text(14, 50, 'node-title', n.title)}${copy.map((line, i) => text(14, 72 + i * 18, 'node-copy', line)).join('')}
</g>`;
  }).join('\n');
  const { title: groupTitle, bounds: [x, y, width, depth] } = view.group;
  const group = `<g class="workspace"><rect x="${x}" y="${y}" width="${width}" height="${depth}" rx="20" fill="${c.group}" stroke="${c.groupBorder}" stroke-width="1.5"/>
${text(x + 18, y + 27, 'group-title', groupTitle)}</g>`;
  const cardLegend = Object.entries(categories).map(([category, label], i) => {
    const x = 100 + i * 175;
    return `<rect x="${x}" y="${h + 120}" width="11" height="11" rx="3" fill="${tones[category].accent}"/>${text(x + 18, h + 130, 'legend', label)}`;
  }).join('\n');
  const arrowLegend = Object.entries(arrowLabels).map(([kind, label], i) => {
    const x = 100 + i * 175;
    return `<path d="M${x} ${h + 149}h25" stroke="${arrows[kind].line}" stroke-width="2.5"${kind === 'optional' ? ' stroke-dasharray="6 5"' : ''}/>${text(x + 33, h + 153, 'legend', label)}`;
  }).join('\n');
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${w} ${height}" role="img" aria-labelledby="title desc">
<!-- Generated from src/diagram.mjs and src/themes.mjs by npm run export. -->
<title id="title">Synirmos · ${esc(view.title)}</title><desc id="desc">${esc(view.subtitle)} The ${esc(groupTitle)} encloses ontology, storage and retrieval. Solid arrows show direct graph ingestion and reads. Dashed arrows show optional paths or read-only context.</desc>
<defs>${marker('direct', arrows.direct.line)}${marker('optional', arrows.optional.line)}<pattern id="grid" width="19" height="19" patternUnits="userSpaceOnUse"><circle cx="2" cy="2" r="1" fill="${c.grid}"/></pattern></defs>
<style>text{font-family:system-ui,-apple-system,'Segoe UI',sans-serif}.title{font-size:30px;font-weight:750;fill:${c.text}}.subtitle{font-size:15px;fill:${c.muted}}.kicker,.tag,.legend-key{font-size:10.5px;font-weight:750;letter-spacing:1px}.kicker,.legend-key{fill:${c.accent}}.group-title{font-size:15px;font-weight:750;fill:${c.groupText}}.node-title{font-size:18px;font-weight:740;fill:${c.text}}.node-copy{font-size:14px;fill:${c.muted}}.edge-label,.legend{font-size:12px;font-weight:650;fill:${c.muted}}</style>
<rect width="${w}" height="${height}" rx="17" fill="${c.canvas}" stroke="${c.border}"/><rect x="1" y="103" width="${w - 2}" height="${h}" fill="url(#grid)"/>
<path d="M17 0H${w - 17}Q${w} 0 ${w} 17V103H0V17Q0 0 17 0Z" fill="${c.header}"/>
${text(29, 23, 'kicker', 'SYNIRMOS / EMBEDDED KNOWLEDGE GRAPH')}${text(28, 56, 'title', view.title)}${text(29, 81, 'subtitle', view.subtitle)}
<g transform="translate(0 103)">${group}\n${edges}\n${nodes}\n${labels}</g>
<path d="M0 ${h + 103} H${w}" stroke="${c.border}"/>
${text(28, h + 130, 'legend-key', 'CARDS')}${cardLegend}
${text(28, h + 153, 'legend-key', 'ARROWS')}${arrowLegend}
</svg>\n`;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const check = process.argv.includes('--check');
  if (!check) await mkdir(new URL('./assets/', import.meta.url), { recursive: true });
  for (const [name, view] of Object.entries(diagrams)) {
    const file = new URL(`./assets/architecture-${name}.svg`, import.meta.url);
    const svg = render(view);
    if (check) {
      if (await readFile(file, 'utf8') !== svg) throw new Error(`${name} SVG is stale; run npm run export`);
    } else {
      await writeFile(file, svg);
    }
  }
}
