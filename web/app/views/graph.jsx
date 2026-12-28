'use client';

import dynamic from 'next/dynamic';
import { useEffect, useMemo, useRef, useState } from 'react';
import { useTheme } from 'next-themes';
import { Expand, Network, Search, X } from 'lucide-react';
import { CommunityCard, communityColors } from '../../components/common/cards';

const ForceGraph = dynamic(() => import('react-force-graph-2d'), { ssr: false });
const api = process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000';

export async function requestDerivedSearch(filters, signal, fetcher = fetch) {
  const params = new URLSearchParams({ q: filters.query, mode: filters.mode, limit: String(filters.limit) });
  if (filters.kind) params.set('kind', filters.kind);
  const response = await fetcher(`${api}/api/search/derived?${params}`, { signal });
  if (!response.ok) throw new Error('Derived search is unavailable.');
  return response.json();
}

export async function requestChunkSearch(filters, signal, fetcher = fetch) {
  const params = new URLSearchParams({ q: filters.query, mode: filters.mode, limit: String(filters.limit) });
  const response = await fetcher(`${api}/api/search/chunks?${params}`, { signal });
  if (!response.ok) throw new Error('Chunk search is unavailable.');
  return response.json();
}

export function DerivedSearch() {
  const [query, setQuery] = useState('');
  const [kind, setKind] = useState('');
  const [mode, setMode] = useState('dense');
  const [limit, setLimit] = useState(10);
  const [result, setResult] = useState(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [source, setSource] = useState('derived');
  const request = useRef(null);
  useEffect(() => () => request.current?.abort(), []);

  function changeSource(event) {
    request.current?.abort();
    setSource(event.target.value);
    setResult(null);
    setError('');
    setLoading(false);
  }

  async function searchDerived(event) {
    event.preventDefault();
    if (!query.trim()) return;
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setLoading(true);
    setError('');
    setResult(null);
    try {
      const filters = { query, kind, mode, limit };
      const data = source === 'chunks'
        ? await requestChunkSearch(filters, controller.signal)
        : await requestDerivedSearch(filters, controller.signal);
      if (!controller.signal.aborted) setResult(data.items);
    } catch {
      if (!controller.signal.aborted) setError(source === 'chunks' ? 'Chunk search is unavailable.' : 'Derived search is unavailable.');
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }

  return <details style={{ padding: '16px 24px', borderTop: '1px solid var(--border)' }}>
    <summary style={{ cursor: 'pointer', fontWeight: 600 }}>Search derived records</summary>
    <form onSubmit={searchDerived} style={{ display: 'flex', flexWrap: 'wrap', gap: 12, alignItems: 'end', marginTop: 16 }}>
      <label>Query <input type="search" value={query} onChange={(event) => setQuery(event.target.value)} maxLength={2000} required /></label>
      <label>Source <select value={source} onChange={changeSource}><option value="derived">Derived records</option><option value="chunks">Document chunks</option></select></label>
      {source === 'derived' && <label>Kind <select value={kind} onChange={(event) => setKind(event.target.value)}><option value="">All kinds</option><option value="article_summary">Article summary</option><option value="entity">Entity</option><option value="event">Event</option><option value="community">Community</option></select></label>}
      <label>Mode <select value={mode} onChange={(event) => setMode(event.target.value)}><option value="dense">Dense</option><option value="sparse">Sparse</option></select></label>
      <label>Limit <input type="number" min="1" max="100" value={limit} onChange={(event) => setLimit(Math.max(1, Math.min(100, Number(event.target.value) || 1)))} /></label>
      <button className="outline-button" type="submit" disabled={loading || !query.trim()}><Search size={16} /> Search</button>
    </form>
    {loading && <p role="status">Searching...</p>}
    {error && <p role="alert">{error}</p>}
    {result && (result.length ? <ul>{result.map((item, index) => source === 'chunks'
      ? <li key={`${item.article_id}-${item.position}-${index}`} style={{ marginTop: 12, overflowWrap: 'anywhere' }}><strong>Article {item.article_id} / position {item.position}</strong>{typeof item.score === 'number' && <span> / score {item.score.toFixed(3)}</span>}<p>{item.text}</p></li>
      : <li key={`${item.kind}-${item.id}-${index}`} style={{ marginTop: 12, overflowWrap: 'anywhere' }}><strong>{item.kind} / {item.id}</strong>{typeof item.score === 'number' && <span> / score {item.score.toFixed(3)}</span>}<p>{item.text}</p><details><summary>Provenance</summary><pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify(item.provenance, null, 2)}</pre></details></li>)}</ul> : <p>{source === 'chunks' ? 'No document chunks found.' : 'No derived records found.'}</p>)}
  </details>;
}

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
      <div className="graph-controls"><div className="graph-controls-title"><strong>Explore graph</strong><button className="icon-button" onClick={() => setFullscreen(!fullscreen)} aria-label={fullscreen ? 'Exit fullscreen' : 'Enter fullscreen'} title={fullscreen ? 'Exit fullscreen' : 'Enter fullscreen'}><Expand size={16} /></button></div><label className="search"><Search size={16} /><input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search entities" aria-label="Search graph entities" /></label><label>Community<select value={community} onChange={(event) => setCommunity(event.target.value)}><option value="">All communities</option>{communities.map((item) => <option value={item.id} key={item.id}>{item.title || `Community ${item.id}`}</option>)}</select></label><label>Min. confidence <span>{Number(confidence).toFixed(2)}</span><input type="range" min="0" max="1" step="0.05" value={confidence} onChange={(event) => setConfidence(Number(event.target.value))} /></label><label>Node limit<input type="number" min="1" max="300" value={limit} onChange={(event) => setLimit(Math.max(1, Math.min(300, Number(event.target.value) || 1)))} /></label><span className="subtle">{data.nodes.length} nodes / {data.links.length} links</span></div>
      {!graph || !data.nodes.length ? <div className="graph-empty"><Network size={30} /><strong>{graph ? 'No entities in the graph' : 'Graph unavailable'}</strong><p>{graph ? 'Try another filter or check back after indexing.' : 'Connect the graph API to view the knowledge graph.'}</p></div> : <ForceGraph width={dimensions.width} height={dimensions.height} graphData={data} backgroundColor={resolvedTheme === 'dark' ? '#000000' : '#ffffff'} nodeLabel={(node) => `${node.name} - ${node.type || 'Entity'}`} linkLabel={(link) => (link.types || []).join(', ') || 'Relationship'} linkColor={() => resolvedTheme === 'dark' ? '#777777' : '#aaaaaa'} linkWidth={(link) => Math.min(5, Math.max(1, Number(link.weight) || 1))} linkLineDash={(link) => link.source_type === 'wikidata' || link.background ? [4, 3] : null} onNodeClick={onSelect} nodeCanvasObject={(node, context, globalScale) => { const radius = Math.max(4, Math.min(14, 5 + Math.sqrt(Number(node.pagerank) || 0) * 20)); context.beginPath(); context.arc(node.x, node.y, radius, 0, 2 * Math.PI); context.fillStyle = nodeColor(node); context.fill(); context.font = `${Math.max(3, 11 / globalScale)}px sans-serif`; context.textAlign = 'center'; context.textBaseline = 'top'; context.fillStyle = resolvedTheme === 'dark' ? '#ffffff' : '#171717'; context.fillText(node.name || '', node.x, node.y + radius + 3); }} />}
    </div>
    {!fullscreen && <DerivedSearch />}
    {!fullscreen && <section className="clusters" aria-label="Graph clusters"><div className="clusters-heading"><div><h2>Clusters</h2><span>{communities.length} {communities.length === 1 ? 'community' : 'communities'}{graph?.algorithm ? ` / ${graph.algorithm === 'leiden' ? 'Leiden' : graph.algorithm}` : ''}</span></div>{community && <button className="outline-button" type="button" onClick={() => setCommunity('')}>Show all</button>}</div>{communities.length ? <div className="cluster-grid">{communities.map((item) => <CommunityCard key={item.id} item={item} selected={String(item.id) === community} onSelect={(id) => setCommunity((current) => current === id ? '' : id)} />)}</div> : <p className="clusters-empty">No clusters yet.</p>}</section>}
  </section>;
}