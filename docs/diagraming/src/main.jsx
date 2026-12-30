import React, { useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import {
  Background, BaseEdge, Controls, Handle, MarkerType, Position, ReactFlow,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { diagrams } from './diagram.mjs';
import { labelWidth, ports, route } from './geometry.mjs';
import { arrowKind, arrowLabels, categories, defaultTheme, themes } from './themes.mjs';
import './style.css';

function Card({ data }) {
  const { node, tone, muted, active, open } = data;
  const name = node.implementation ? `${node.title} (${node.implementation})` : node.title;
  return (
    <>
      {Object.entries(ports).flatMap(([id, [x, y, side]]) =>
        ['source', 'target'].map(type => (
          <Handle key={`${id}-${type}`} id={id} type={type} position={Position[side[0].toUpperCase() + side.slice(1)]}
            style={{ left: `${x * 100}%`, top: `${y * 100}%` }} isConnectable={false} />
        )))}
      <button type="button" className={`flow-card nodrag${active ? ' is-active' : ''}${muted ? ' is-muted' : ''}`}
        aria-label={`About ${name}`} aria-haspopup="dialog" onClick={event => open(node.id, event.currentTarget)}
        style={{ '--card-fill': tone.fill, '--card-border': tone.border, '--card-ink': tone.ink, '--card-accent': tone.accent }}>
        <span className="node-tag">{node.tag}</span>
        <strong>{node.title}</strong>
        <span className="node-copy">
          {node.implementation && <span>Implementation: {node.implementation}</span>}
          {node.lines.map((line, i) => <span key={i}>{line}</span>)}
        </span>
      </button>
    </>
  );
}

function Connector({ id, data, markerEnd }) {
  const { edge, path, colors, muted } = data;
  const [copy, x, y] = edge.label ?? [];
  const width = copy ? labelWidth(copy) : 0;
  return <g opacity={muted ? .22 : 1}>
    <BaseEdge id={id} path={path} markerEnd={markerEnd}
      style={{ stroke: colors.line, strokeWidth: 2.5, ...(edge.optional ? { strokeDasharray: '6 5' } : {}) }} />
    <path aria-hidden="true" className="flow-pulse" d={path} stroke={colors.pulse} />
    {copy && <g aria-hidden="true" className="edge-label">
      <rect x={x - width / 2} y={y - 11} width={width} height={22} rx={9} />
      <text x={x} y={y + 4} textAnchor="middle">{copy}</text>
    </g>}
  </g>;
}

const Frame = () => null;
const Workspace = ({ data }) => <div className="workspace-box">{data.title}</div>;
const nodeTypes = { card: Card, frame: Frame, workspace: Workspace };
const edgeTypes = { connector: Connector };
const reducedMotion = '(prefers-reduced-motion: reduce)';

function Legend({ theme }) {
  return <div className="legend" aria-label="Diagram legend">
    <div className="legend-row"><strong>Cards</strong>
      {Object.entries(categories).map(([category, label]) => <span key={category}>
        <i className="card-key" style={{ background: theme.tones[category].accent }} />{label}
      </span>)}
    </div>
    <div className="legend-row"><strong>Arrows</strong>
      {Object.entries(arrowLabels).map(([kind, label]) => <span key={kind}>
        <i className={`arrow-key ${kind}`} style={{ borderColor: theme.arrows[kind].line }} />{label}
      </span>)}
    </div>
  </div>;
}

function Explorer() {
  const [mode, setMode] = useState('overview');
  const [themeId, setThemeId] = useState(defaultTheme);
  const theme = themes[themeId];
  const themeStyle = Object.fromEntries(Object.entries(theme.colors).map(([key, value]) => [`--${key}`, value]));
  const [detail, setDetail] = useState(null);
  const [step, setStep] = useState(-1);
  const [playing, setPlaying] = useState(false);
  const [motionOverride, setMotionOverride] = useState(null);
  const [systemMotion, setSystemMotion] = useState(() => !matchMedia(reducedMotion).matches);
  const motion = motionOverride ?? systemMotion;
  const opener = useRef(null);
  const closeButton = useRef(null);
  const view = diagrams[mode];
  const selected = view.nodes.find(node => node.id === detail);
  const [stepTitle, stepCopy, focusNodes = [], focusEdges = []] = view.steps[step] ?? [];

  useEffect(() => {
    if (!playing) return;
    const timer = setTimeout(() => {
      if (step >= view.steps.length - 1) setPlaying(false);
      else setStep(step + 1);
    }, 3600);
    return () => clearTimeout(timer);
  }, [playing, step, view]);

  useEffect(() => {
    const setting = matchMedia(reducedMotion);
    const update = () => setSystemMotion(!setting.matches);
    setting.addEventListener('change', update);
    return () => setting.removeEventListener('change', update);
  }, []);

  useEffect(() => {
    if (detail) closeButton.current?.focus({ preventScroll: true });
  }, [detail]);

  function openDetail(id, button) {
    opener.current = button;
    setPlaying(false);
    setDetail(id);
  }

  function closeDetail() {
    setDetail(null);
    opener.current?.focus({ preventScroll: true });
  }

  function changeView(next) {
    setMode(next);
    setDetail(null);
    setStep(-1);
    setPlaying(false);
  }

  function chooseStep(next) {
    setPlaying(false);
    setDetail(null);
    setStep(next);
  }

  const { title: groupTitle, bounds: [groupX, groupY, groupW, groupH], members } = view.group;
  const nodes = [
    { id: 'frame', type: 'frame', position: { x: 0, y: 0 }, width: view.size[0], height: view.size[1],
      draggable: false, selectable: false, focusable: false, style: { pointerEvents: 'none' }, data: {} },
    { id: 'workspace', type: 'workspace', position: { x: groupX, y: groupY }, width: groupW, height: groupH,
      draggable: false, selectable: false, focusable: false, zIndex: -1, data: { title: groupTitle } },
    ...view.nodes.map(node => {
      const grouped = members.includes(node.id);
      return {
        id: node.id, type: 'card', parentId: grouped ? 'workspace' : undefined,
        position: { x: node.x - (grouped ? groupX : 0), y: node.y - (grouped ? groupY : 0) },
        width: node.width, height: node.height,
        data: { node, tone: theme.tones[node.category], open: openDetail,
          active: detail === node.id || focusNodes.includes(node.id),
          muted: step >= 0 && !focusNodes.includes(node.id) && detail !== node.id },
      };
    }),
  ];
  const edges = view.edges.map(edge => {
    const colors = theme.arrows[arrowKind(edge)];
    return {
      id: edge.id, source: edge.source, target: edge.target, sourceHandle: edge.from, targetHandle: edge.to,
      type: 'connector', animated: motion && (step < 0 ? !edge.optional : focusEdges.includes(edge.id)),
      markerEnd: { type: MarkerType.ArrowClosed, color: colors.line, width: 15, height: 15 },
      data: { edge, path: route(view.nodes, edge), colors, muted: step >= 0 && !focusEdges.includes(edge.id) },
    };
  });

  return <main style={{ ...themeStyle, colorScheme: theme.scheme }} onKeyDown={event => {
    if (event.key === 'Escape' && detail) closeDetail();
  }}>
    <header className="masthead"><div className="wrap">
      <div className="eyebrow">Synirmos / Architecture</div>
      <h1>From source evidence to a queryable graph.</h1>
      <p>Build with deterministic parsers. Add ontology-guided extraction and hybrid search when you need them.</p>
    </div></header>
    <div className="wrap explorer">
      <section className="control-panel" aria-label="Diagram controls">
        <div className="toolbar">
          <div className="view-picker" aria-label="Diagram view">
            <button type="button" aria-pressed={mode === 'overview'} onClick={() => changeView('overview')}>Overview</button>
            <button type="button" aria-pressed={mode === 'detailed'} onClick={() => changeView('detailed')}>Detailed</button>
          </div>
          <div className="toolbar-actions">
            <label className="theme-picker">Theme
              <select value={themeId} onChange={event => setThemeId(event.target.value)}>
                {Object.entries(themes).map(([id, preset]) => <option key={id} value={id}>{preset.label}</option>)}
              </select>
            </label>
            <button type="button" className="primary" onClick={() => {
              if (playing) setPlaying(false);
              else { setDetail(null); if (step < 0 || step === view.steps.length - 1) setStep(0); setPlaying(true); }
            }}>{playing ? 'Pause tour' : 'Play tour'}</button>
            <button type="button" aria-pressed={motion} onClick={() => setMotionOverride(!motion)}>{motion ? 'Motion on' : 'Motion off'}</button>
          </div>
        </div>
        <div className="tour" aria-label="Tour steps">
          <button type="button" aria-pressed={step === -1} onClick={() => chooseStep(-1)}>All paths</button>
          {view.steps.map(([title], i) => <button key={title} type="button" aria-pressed={step === i} onClick={() => chooseStep(i)}><span>{i + 1}</span> {title}</button>)}
        </div>
        <div className="tour-copy" aria-live="polite">
          <strong>{stepTitle ?? view.title}</strong><p>{stepCopy ?? view.subtitle}</p>
        </div>
      </section>
      <div className={`canvas ${mode}`}>
        <ReactFlow key={mode} colorMode={theme.scheme} nodes={nodes} edges={edges} nodeTypes={nodeTypes} edgeTypes={edgeTypes}
          fitView fitViewOptions={{ padding: .05 }} minZoom={.15} maxZoom={2.5}
          nodesDraggable={false} nodesConnectable={false} nodesFocusable={false}
          edgesFocusable={false} elementsSelectable={false} zoomOnScroll={false}
          onPaneClick={() => setDetail(null)} proOptions={{ hideAttribution: true }}>
          <Background gap={18} size={1.4} color={theme.colors.grid} />
          <Controls showInteractive={false} />
        </ReactFlow>
        {selected && <aside role="dialog" aria-labelledby="info-title" className="info-panel">
          <button type="button" ref={closeButton} className="close" aria-label="Close details" onClick={closeDetail}>×</button>
          <span className="eyebrow">{selected.tag}</span>
          <h2 id="info-title">{selected.title}</h2>
          {selected.implementation && <p className="implementation">Implementation: {selected.implementation}</p>}
          <p>{selected.info}</p>
          <div className="api">{selected.api}</div>
          <a href={`https://github.com/mylonasc/synirmos/blob/main/${selected.path}`}>View source ↗</a>
        </aside>}
      </div>
      <footer>
        <Legend theme={theme} />
        <p>Click a card for details. Drag to pan; use the controls to zoom or fit the whole diagram.</p>
      </footer>
    </div>
  </main>;
}

createRoot(document.getElementById('root')).render(<Explorer />);
