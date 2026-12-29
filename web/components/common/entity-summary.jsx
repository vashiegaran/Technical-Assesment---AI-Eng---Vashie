'use client';

import dynamic from 'next/dynamic';
import { useEffect, useRef, useState } from 'react';
import { ExternalLink, FileText, Network } from 'lucide-react';
import { useTheme } from 'next-themes';

const ForceGraph = dynamic(() => import('react-force-graph-2d'), { ssr: false });

const TYPE_COLORS = {
  COMPANY: '#b24a3a', PERSON: '#2f806a', ORGANIZATION: '#5477a8', LOCATION: '#b27a2b',
  PRODUCT: '#8065a8', TECHNOLOGY: '#37899a', EVENT: '#a84f75', POLICY: '#687a43',
};

function safeSource(value) {
  try {
    const url = new URL(value);
    return ['http:', 'https:'].includes(url.protocol) ? url.href : null;
  } catch {
    return null;
  }
}

export async function requestEntitySummary(api, id, signal, fetcher = fetch) {
  const response = await fetcher(`${api}/api/graph/entities/${encodeURIComponent(id)}/summary`, { signal });
  if (!response.ok) throw new Error(response.status === 404 ? 'Entity summary is unavailable.' : `Unable to load entity summary (HTTP ${response.status}).`);
  return response.json();
}

export default function EntitySummary({ api, id, onOpenDocument }) {
  const [result, setResult] = useState(null);
  const [revision, setRevision] = useState(0);
  const networkRef = useRef(null);
  const [width, setWidth] = useState(360);
  const { resolvedTheme } = useTheme();

  useEffect(() => {
    const controller = new AbortController();
    setResult(null);
    requestEntitySummary(api, id, controller.signal)
      .then((data) => { if (!controller.signal.aborted) setResult({ api, id, data }); })
      .catch((error) => { if (!controller.signal.aborted) setResult({ api, id, error: error.message || 'Unable to load entity summary.' }); });
    return () => controller.abort();
  }, [api, id, revision]);

  useEffect(() => {
    const element = networkRef.current;
    if (!element) return undefined;
    const observer = new ResizeObserver(([entry]) => setWidth(Math.max(240, entry.contentRect.width)));
    observer.observe(element);
    return () => observer.disconnect();
  }, [result]);

  const current = result?.api === api && result?.id === id ? result : null;
  const data = current?.data;
  const mentions = Array.isArray(data?.mentions) ? data.mentions : [];
  const relationships = (Array.isArray(data?.relationships) ? data.relationships : [])
    .filter((item) => item.source_name && item.target_name && item.type
      && item.type !== item.source_type && item.type !== item.target_type);
  const graphNodes = data ? [
    { id: data.entity_id, name: data.name, type: data.type, focus: true },
    ...[...new Set(relationships.flatMap((item) => [item.source_id, item.target_id])
      .filter((entityId) => entityId !== data.entity_id))].map((entityId) => {
      const relation = relationships.find((item) => item.source_id === entityId || item.target_id === entityId);
      return { id: entityId, name: entityId === relation.source_id ? relation.source_name : relation.target_name,
        type: relation.source_id === entityId ? relation.source_type : relation.target_type };
    }),
  ] : [];
  const graphLinks = relationships.map((item) => ({ ...item, source: item.source_id, target: item.target_id }));

  return <section className="entity-profile" aria-label="Entity details">
    {!current ? <p className="entity-loading" role="status">Loading entity details...</p>
      : current.error ? <div className="entity-load-error"><span role="alert">{current.error}</span><button className="outline-button" type="button" onClick={() => setRevision((value) => value + 1)}>Retry</button></div>
        : <>
          <header className="entity-profile-header">
            <span className="entity-type-label">{data.type}</span>
            <h3>{data.name}</h3>
            {data.description && <p>{data.description}</p>}
            {data.description && <small>Description generated during document processing; matching source passages are listed below.</small>}
          </header>

          {graphLinks.length > 0 && <section className="entity-network" aria-label="Entity relationship graph">
            <div className="entity-section-heading"><Network size={15} /><h4>Relationships</h4><span>{graphLinks.length}</span></div>
            <div className="entity-network-canvas" ref={networkRef}>
              <ForceGraph width={width} height={250} graphData={{ nodes: graphNodes, links: graphLinks }}
                backgroundColor={resolvedTheme === 'dark' ? '#171918' : '#f7f8f6'} nodeRelSize={5}
                nodeColor={(node) => node.focus ? '#b24a3a' : TYPE_COLORS[node.type] || '#718078'}
                nodeLabel={(node) => `${node.name}${node.type ? ` · ${node.type}` : ''}`}
                linkLabel={(link) => `${link.type}${link.confidence == null ? '' : ` · ${Math.round(link.confidence * 100)}% confidence`}`}
                linkColor={() => resolvedTheme === 'dark' ? '#78827c' : '#87918b'}
                cooldownTicks={65} />
            </div>
            <ul className="entity-relationship-list">{relationships.map((relationship, index) => <li key={`${relationship.id}-${index}`}>
              <span><strong>{relationship.source_name}</strong><span className="entity-predicate">{relationship.type.replaceAll('_', ' ').toLowerCase()}</span><strong>{relationship.target_name}</strong></span>
              {relationship.article_title && <small>Evidence: {relationship.article_title}{onOpenDocument && relationship.article_id && <> · <button type="button" onClick={() => onOpenDocument(relationship.article_id)}>Open document</button></>}</small>}
            </li>)}</ul>
          </section>}

          <section className="entity-evidence" aria-label="Mention sources">
            <div className="entity-section-heading"><FileText size={15} /><h4>Source passages</h4><span>{mentions.length}</span></div>
            {mentions.length ? mentions.map((mention, index) => <article className="entity-evidence-item" key={`${mention.article_id}-${mention.chunk_id}-${index}`}>
              <div className="entity-evidence-title">
                <strong>{mention.article_title || 'Untitled source'}</strong>
                {safeSource(mention.article_url) && <a href={safeSource(mention.article_url)} target="_blank" rel="noreferrer" aria-label="Open original source"><ExternalLink size={13} /></a>}
                {onOpenDocument && mention.article_id && <button type="button" onClick={() => onOpenDocument(mention.article_id)}>Open document</button>}
              </div>
              <small>{[mention.publisher, mention.published_at].filter(Boolean).join(' · ') || 'Uploaded document'}</small>
              {mention.excerpt && <p>{mention.excerpt}{mention.excerpt_truncated ? '…' : ''}</p>}
            </article>) : <p className="entity-empty">No linked source passages were recorded for this entity.</p>}
          </section>
        </>}
  </section>;
}