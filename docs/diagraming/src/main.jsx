import React, { useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import {
  Background, BaseEdge, Controls, Handle, MarkerType, Position, ReactFlow,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { diagrams } from './diagram.mjs';
import { edgeColor, labelWidth, ports, route, tones } from './geometry.mjs';
import './style.css';

function Card({ data }) {
  const { node, muted, active, open } = data;
  const tone = tones[node.tone];
  return (
    <>
      {Object.entries(ports).flatMap(([id, [x, y, side]]) =>
        ['source', 'target'].map(type => (
          <Handle key={`${id}-${type}`} id={id} type={type} position={Position[side[0].toUpperCase() + side.slice(1)]}
            style={{ left: `${x * 100}%`, top: `${y * 100}%` }} isConnectable={false} />
        )))}
      <button type="button" className={`flow-card nodrag${active ? ' is-active' : ''}${muted ? ' is-muted' : ''}`}
        aria-label={`About ${node.title}`} aria-haspopup="dialog" onClick={event => open(node.id, event.currentTarget)}
        style={{ '--fill': tone.fill, '--border': tone.border, '--ink': tone.ink, '--accent': tone.accent }}>
        <span className="node-tag">{node.tag}</span>
        <strong>{node.title}</strong>
        <span className="node-copy">{node.lines.map((line, i) => <span key={i}>{line}</span>)}</span>
      </button>
    </>
  );
}

function Connector({ id, data, markerEnd }) {
  const { edge, path, muted } = data;
  const [copy, x, y] = edge.label ?? [];
  const width = copy ? labelWidth(copy) : 0;
  return <g opacity={muted ? .22 : 1}>
    <BaseEdge id={id} path={path} markerEnd={markerEnd}
      style={{ stroke: edgeColor(edge), strokeWidth: 2.5, ...(edge.optional ? { strokeDasharray: '6 5' } : {}) }} />
    <path aria-hidden="true" className="flow-pulse" d={path} stroke={edge.optional ? '#b483ca' : '#69bde5'} />
    {copy && <g aria-hidden="true" className="edge-label">
      <rect x={x - width / 2} y={y - 11} width={width} height={22} rx={9} />
      <text x={x} y={y + 4} textAnchor="middle">{copy}</text>
    </g>}
  </g>;
}

const Frame = () => null;
const nodeTypes = { card: Card, frame: Frame };
const edgeTypes = { connector: Connector };
const reducedMotion = '(prefers-reduced-motion: reduce)';

function Explorer() {
  const [mode, setMode] = useState('overview');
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

  const nodes = [
    { id: 'frame', type: 'frame', position: { x: 0, y: 0 }, width: view.size[0], height: view.size[1],
      draggable: false, selectable: false, focusable: false, style: { pointerEvents: 'none' }, data: {} },
    ...view.nodes.map(node => ({
      id: node.id, type: 'card', position: { x: node.x, y: node.y }, width: node.width, height: node.height,
      data: { node, open: openDetail, active: detail === node.id || focusNodes.includes(node.id),
        muted: step >= 0 && !focusNodes.includes(node.id) && detail !== node.id },
    })),
  ];
  const edges = view.edges.map(edge => ({
    id: edge.id, source: edge.source, target: edge.target, sourceHandle: edge.from, targetHandle: edge.to,
    type: 'connector', animated: motion && (step < 0 ? !edge.optional : focusEdges.includes(edge.id)),
    markerEnd: { type: MarkerType.ArrowClosed, color: edgeColor(edge), width: 15, height: 15 },
    data: { edge, path: route(view.nodes, edge), muted: step >= 0 && !focusEdges.includes(edge.id) },
  }));

  return <main onKeyDown={event => {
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
        <ReactFlow key={mode} nodes={nodes} edges={edges} nodeTypes={nodeTypes} edgeTypes={edgeTypes}
          fitView fitViewOptions={{ padding: .05 }} minZoom={.15} maxZoom={2.5}
          nodesDraggable={false} nodesConnectable={false} nodesFocusable={false}
          edgesFocusable={false} elementsSelectable={false} zoomOnScroll={false}
          onPaneClick={() => setDetail(null)} proOptions={{ hideAttribution: true }}>
          <Background gap={18} size={1.4} color="#d1dce6" />
          <Controls showInteractive={false} />
        </ReactFlow>
        {selected && <aside role="dialog" aria-labelledby="info-title" className="info-panel">
          <button type="button" ref={closeButton} className="close" aria-label="Close details" onClick={closeDetail}>×</button>
          <span className="eyebrow">{selected.tag}</span>
          <h2 id="info-title">{selected.title}</h2>
          <p>{selected.info}</p>
          <div className="api">{selected.api}</div>
          <a href={`https://github.com/mylonasc/synirmos/blob/main/${selected.path}`}>View source ↗</a>
        </aside>}
      </div>
      <footer>
        <div className="legend"><span><i />Direct graph flow</span><span><i className="optional" />Optional path or read-only feedback</span></div>
        <p>Click a card for details. Drag to pan; use the controls to zoom or fit the whole diagram.</p>
      </footer>
    </div>
  </main>;
}

createRoot(document.getElementById('root')).render(<Explorer />);
