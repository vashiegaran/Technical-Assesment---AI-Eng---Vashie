'use client';

import { useEffect, useId, useMemo, useState } from 'react';
import { ArrowLeft, ArrowRight, ArrowUpRight, Upload } from 'lucide-react';
import { flowOrder, flows, kinds } from './flow-data';
import styles from './how-it-works.module.css';

const tags = { io: 'I/O', code: 'CODE', llm: 'LLM', tool: 'TOOLS', store: 'STORE', error: 'FAILURE' };

function routePoints(a, b, mode, edge) {
  if (mode === 'review-loop') {
    const viaX = b.x - 25;
    const viaY = a.y - 135;
    return [[a.cx, a.y], [a.cx, viaY], [viaX, viaY], [viaX, b.cy], [b.x, b.cy]];
  }
  if (mode === 'parallel') {
    const midX = (a.right + b.x) / 2;
    return [[a.right, a.cy], [midX, a.cy], [midX, b.cy], [b.x, b.cy]];
  }
  if (mode === 'detour-bottom') {
    const sourceY = a.cy < b.cy ? a.bottom : a.y;
    const targetY = a.cy < b.cy ? b.y : b.bottom;
    const viaY = edge.viaY ?? 300;
    return [[a.cx, sourceY], [a.cx, viaY], [b.cx, viaY], [b.cx, targetY]];
  }
  if (mode === 'trunk') return [[a.cx, a.bottom], [a.cx, b.cy], [b.x, b.cy]];
  if (mode === 'right-down') return [[a.right, a.cy], [b.cx, a.cy], [b.cx, b.y]];
  if (a.cy === b.cy) return a.x < b.x ? [[a.right, a.cy], [b.x, b.cy]] : [[a.x, a.cy], [b.right, b.cy]];
  if (a.cx === b.cx) return a.y < b.y ? [[a.cx, a.bottom], [b.cx, b.y]] : [[a.cx, a.y], [b.cx, b.bottom]];
  const midY = (a.bottom + b.y) / 2;
  return [[a.cx, a.bottom], [a.cx, midY], [b.cx, midY], [b.cx, b.y]];
}

function labelPosition(points, edge) {
  if (!edge.label) return null;
  const segments = points.slice(1).map((point, index) => [points[index], point]);
  const length = ([[x1, y1], [x2, y2]]) => Math.abs(x2 - x1) + Math.abs(y2 - y1);
  const [[x1, y1], [x2, y2]] = edge.labelOn === 'last' ? segments[segments.length - 1] : segments.reduce((best, segment) => (length(segment) > length(best) ? segment : best));
  const x = (x1 + x2) / 2;
  const y = (y1 + y2) / 2;
  return y1 === y2 ? { x, y: y - 6, anchor: 'middle' } : { x: x + 7, y: y + 4, anchor: 'start' };
}

export function layoutFlow(flow) {
  const { left, top, pitchX, pitchY, w, h } = flow.grid;
  const boxes = {};
  for (const node of flow.nodes) {
    const x = left + node.col * pitchX;
    const y = top + node.row * pitchY;
    boxes[node.id] = { x, y, w, h, cx: x + w / 2, cy: y + h / 2, right: x + w, bottom: y + h };
  }
  const edges = flow.edges.map((edge) => {
    const points = routePoints(boxes[edge.from], boxes[edge.to], edge.mode, edge);
    return { ...edge, points, d: points.map(([x, y], index) => `${index ? 'L' : 'M'}${x} ${y}`).join(' '), labelAt: labelPosition(points, edge) };
  });
  return { boxes, edges };
}

function FlowDiagram({ flow, selectedId, onSelect }) {
  const uid = useId().replace(/:/g, '');
  const { boxes, edges } = useMemo(() => layoutFlow(flow), [flow]);
  return <svg className={styles.svg} viewBox={`0 0 ${flow.width} ${flow.height}`} role="group" aria-label={`${flow.label} flow diagram`}>
    <defs><marker id={`${uid}-arrow`} viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0 0L10 5L0 10z" className={styles.arrowHead} /></marker></defs>
    {edges.map((edge) => <g key={`${edge.from}-${edge.to}`}>
      <path d={edge.d} className={`${styles.edge} ${edge.dashed ? styles.dashed : ''}`} markerEnd={`url(#${uid}-arrow)`} />
      {edge.labelAt && <text className={styles.edgeLabel} x={edge.labelAt.x} y={edge.labelAt.y} textAnchor={edge.labelAt.anchor}>{edge.label}</text>}
    </g>)}
    {flow.nodes.map((node) => {
      const box = boxes[node.id];
      const selected = node.id === selectedId;
      const two = node.label.length > 1;
      return <g key={node.id} className={`${styles.node} ${styles[`kind_${node.kind}`]} ${selected ? styles.selected : ''}`} role="button" tabIndex={0} aria-pressed={selected}
        aria-label={`${node.badge ? `Step ${node.badge}: ` : ''}${node.label.join(' ')}`} onClick={() => onSelect(node.id)}
        onKeyDown={(event) => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); onSelect(node.id); } }}>
        <rect x={box.x} y={box.y} width={box.w} height={box.h} rx="8" />
        <text className={styles.tag} x={box.x + 9} y={box.y + 14}>{node.diagramTag || tags[node.kind]}</text>
        <text className={styles.nodeTitle} x={box.x + 9} y={box.y + (two ? 32 : 39)}>{node.label[0]}</text>
        {two && <text className={styles.nodeSub} x={box.x + 9} y={box.y + 47}>{node.label[1]}</text>}
        {node.badge && <><circle className={styles.badge} cx={box.right - 14} cy={box.y + 14} r="10" /><text className={styles.badgeText} x={box.right - 14} y={box.y + 17.5} textAnchor="middle">{node.badge}</text></>}
      </g>;
    })}
  </svg>;
}

function List({ title, items }) {
  if (!items?.length) return null;
  return <div><h4>{title}</h4><ul>{items.map((item) => <li key={item}>{item}</li>)}</ul></div>;
}

export function StepDetails({ flow, node, onSelect }) {
  const index = flow.order.indexOf(node.id);
  const previous = flow.order[index - 1];
  const next = flow.order[index + 1];
  return <article className={`${styles.detail} ${styles[`kind_${node.kind}`]}`} aria-live="polite">
    <div className={styles.detailHead}>
      <span className={styles.stepCount}>Step {index + 1} of {flow.order.length}</span>
      <div className={styles.stepButtons}>
        <button className="outline-button" disabled={!previous} onClick={() => onSelect(previous)}><ArrowLeft size={15} />Previous</button>
        <button className="outline-button" disabled={!next} onClick={() => onSelect(next)}>Next<ArrowRight size={15} /></button>
      </div>
    </div>
    <h3>{node.title}</h3>
    <div className={styles.chips}>
      <span className={styles.kindChip}>{kinds[node.kind]}</span>
      <span>Decided by: {node.who}</span>
      {node.stage && <span>Documents page shows: {node.stage}</span>}
      <code>{node.file}</code>
    </div>
    <p>{node.what}</p>
    <div className={styles.lists}>
      <List title="Goes in" items={node.inputs} />
      <List title="Comes out" items={node.outputs} />
      <List title="Limits and caveats" items={node.limits} />
    </div>
  </article>;
}

export default function HowItWorksView({ navigate }) {
  const [flowId, setFlowId] = useState('ingestion');
  const [selection, setSelection] = useState({ ingestion: 'upload', chat: 'question' });
  const flow = flows[flowId];
  const node = flow.nodes.find((item) => item.id === selection[flowId]);
  const select = (id) => setSelection((current) => ({ ...current, [flowId]: id }));
  useEffect(() => {
    const requested = new URLSearchParams(window.location.search).get('flow');
    if (flowOrder.includes(requested)) setFlowId(requested);
  }, []);
  function chooseFlow(id) {
    setFlowId(id);
    window.history.replaceState({}, '', `${window.location.pathname}?flow=${id}`);
  }

  return <section className={styles.workspace}>
    <div className={styles.tabs} role="tablist" aria-label="Flow">
      {flowOrder.map((id) => <button key={id} role="tab" id={`flow-tab-${id}`} aria-selected={flowId === id} aria-controls="flow-panel" className={flowId === id ? styles.activeTab : ''} onClick={() => chooseFlow(id)}>{flows[id].label}</button>)}
    </div>
    <div id="flow-panel" role="tabpanel" aria-labelledby={`flow-tab-${flowId}`} className={styles.panel}>
      <div className={styles.intro}><h2>{flow.title}</h2><p>{flow.summary}</p></div>
      <ul className={styles.legend} aria-label="Legend">
        {Object.entries(kinds).map(([kind, label]) => <li key={kind} className={styles[`kind_${kind}`]}><i />{label}</li>)}
        <li className={styles.legendDashed}><i />Dashed arrow: side or failure path</li>
      </ul>
      <div className={styles.diagramCard}>
        <div className={styles.scroll}><FlowDiagram flow={flow} selectedId={node.id} onSelect={select} /></div>
        <p className={styles.hint}>{flow.hint || 'Select any box to see what happens in that step.'}</p>
      </div>
      <StepDetails flow={flow} node={node} onSelect={select} />
      <div className={styles.facts}>
        <h3>Numbers that matter</h3>
        <dl>{flow.facts.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
      </div>
      <div className={styles.sections}>
        {flow.sections.map((section) => <div key={section.title} className={styles.sectionCard}><h3>{section.title}</h3><dl>{section.items.map(([name, text]) => <div key={name}><dt>{name}</dt><dd>{text}</dd></div>)}</dl></div>)}
      </div>
      {navigate && <div className={styles.actions}>
        {flowId === 'ingestion'
          ? <button className="outline-button" onClick={() => navigate('documents')}><Upload size={15} />Upload a document and watch the stages<ArrowUpRight size={14} /></button>
          : <button className="outline-button" onClick={() => navigate('chat')}>Ask a question and watch the steps<ArrowUpRight size={14} /></button>}
      </div>}
    </div>
  </section>;
}
