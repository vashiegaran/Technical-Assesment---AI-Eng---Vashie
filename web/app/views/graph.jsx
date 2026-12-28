'use client';

import dynamic from 'next/dynamic';
import { useEffect, useMemo, useRef, useState } from 'react';
import { useTheme } from 'next-themes';
import { Expand, Network, Search, X } from 'lucide-react';
import { CommunityImage, communityColors } from '../../components/common/cards';

const ForceGraph = dynamic(() => import('react-force-graph-2d'), { ssr: false });

export default function GraphView({ graph, onSelect }) {
  const containerRef = useRef(null);
  const [dimensions, setDimensions] = useState({ width: 700, height: 560 });
  const [search, setSearch] = useState('');
  const [community, setCommunity] = useState('');
  const [confidence, setConfidence] = useState(0);
  const [limit, setLimit] = useState(300);
  const [fullscreen, setFullscreen] = useState(false);
  const { resolvedTheme } = useTheme();
  const communities = graph?.communities || [];

  useEffect(() => {
    const element = containerRef.current;
    if (!element) return;
    const observer = new ResizeObserver(([entry]) => setDimensions({ width: Math.max(200, entry.contentRect.width), height: Math.max(400, entry.contentRect.height) }));
    observer.observe(element);
    return () => observer.disconnect();
  }, [fullscreen]);

  const data = useMemo(() => {
    const nodes = (graph?.nodes || []).filter((node) => (!search || node.name?.toLowerCase().includes(search.toLowerCase())) && (!community || String(node.community_id) === community)).slice(0, limit).map((node) => ({ ...node }));
    const ids = new Set(nodes.map((node) => node.id));
    const links = (graph?.links || []).filter((link) => ids.has(link.source) && ids.has(link.target) && (link.confidence == null || Number(link.confidence) >= confidence)).map((link) => ({ ...link }));
    return { nodes, links };
  }, [graph, search, community, confidence, limit]);

  const nodeColor = (node) => node.community_id == null ? '#888888' : communityColors[Math.abs(Number(node.community_id) || 0) % communityColors.length];
  return <section className={`graph-surface ${fullscreen ? 'graph-fullscreen' : ''}`}>
    {fullscreen && <div className="graph-fullscreen-header"><strong>Knowledge graph</strong><button className="icon-button" onClick={() => setFullscreen(false)} aria-label="Close fullscreen" title="Close fullscreen"><X size={18} /></button></div>}
    <div className="graph-workspace" ref={containerRef}>
      <div className="graph-controls"><div className="graph-controls-title"><strong>Explore graph</strong><button className="icon-button" onClick={() => setFullscreen(!fullscreen)} aria-label={fullscreen ? 'Exit fullscreen' : 'Enter fullscreen'} title={fullscreen ? 'Exit fullscreen' : 'Enter fullscreen'}><Expand size={16} /></button></div><label className="search"><Search size={16} /><input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search entities" aria-label="Search graph entities" /></label><label>Community<select value={community} onChange={(event) => setCommunity(event.target.value)}><option value="">All communities</option>{communities.map((item) => <option value={item.id} key={item.id}>{item.title || `Community ${item.id}`}</option>)}</select></label><label>Min. confidence <span>{Number(confidence).toFixed(2)}</span><input type="range" min="0" max="1" step="0.05" value={confidence} onChange={(event) => setConfidence(Number(event.target.value))} /></label><label>Node limit<input type="number" min="1" max="300" value={limit} onChange={(event) => setLimit(Math.max(1, Math.min(300, Number(event.target.value) || 1)))} /></label><span className="subtle">{data.nodes.length} nodes / {data.links.length} links</span>{communities.length > 0 && <div className="graph-legend">{communities.map((item) => <div className="graph-community" key={item.id}><span><i style={{ background: nodeColor({ community_id: item.id }) }} />{item.title || `Community ${item.id}`}</span><CommunityImage entity={item.main_entity} /></div>)}</div>}</div>
      {!graph || !data.nodes.length ? <div className="graph-empty"><Network size={30} /><strong>{graph ? 'No entities in the graph' : 'Graph unavailable'}</strong><p>{graph ? 'Try another filter or check back after indexing.' : 'Connect the graph API to view the knowledge graph.'}</p></div> : <ForceGraph width={dimensions.width} height={dimensions.height} graphData={data} backgroundColor={resolvedTheme === 'dark' ? '#000000' : '#ffffff'} nodeLabel={(node) => `${node.name} - ${node.type || 'Entity'}`} linkLabel={(link) => (link.types || []).join(', ') || 'Relationship'} linkColor={() => resolvedTheme === 'dark' ? '#777777' : '#aaaaaa'} linkWidth={(link) => Math.min(5, Math.max(1, Number(link.weight) || 1))} linkLineDash={(link) => link.source_type === 'wikidata' || link.background ? [4, 3] : null} onNodeClick={onSelect} nodeCanvasObject={(node, context, globalScale) => { const radius = Math.max(4, Math.min(14, 5 + Math.sqrt(Number(node.pagerank) || 0) * 20)); context.beginPath(); context.arc(node.x, node.y, radius, 0, 2 * Math.PI); context.fillStyle = nodeColor(node); context.fill(); context.font = `${Math.max(3, 11 / globalScale)}px sans-serif`; context.textAlign = 'center'; context.textBaseline = 'top'; context.fillStyle = resolvedTheme === 'dark' ? '#ffffff' : '#171717'; context.fillText(node.name || '', node.x, node.y + radius + 3); }} />}
    </div>
  </section>;
}