'use client';

import dynamic from 'next/dynamic';
import { useEffect, useRef, useState } from 'react';
import { useTheme } from 'next-themes';
import { Network } from 'lucide-react';

const ForceGraph = dynamic(() => import('react-force-graph-2d'), { ssr: false });

const TYPE_COLORS = {
  COMPANY: '#b24a3a', PERSON: '#2f806a', ORGANIZATION: '#5477a8', LOCATION: '#b27a2b',
  PRODUCT: '#8065a8', TECHNOLOGY: '#37899a', EVENT: '#a84f75', POLICY: '#687a43',
};

export default function ChatGraph({ graph }) {
  const containerRef = useRef(null);
  const [dimensions, setDimensions] = useState({ width: 600, height: 300 });
  const { resolvedTheme } = useTheme();
  const nodes = (graph?.nodes || []).slice(0, 40).map((node) => ({ ...node }));
  const ids = new Set(nodes.map((node) => node.id));
  const links = (graph?.edges || []).filter((edge) => ids.has(edge.source) && ids.has(edge.target)).slice(0, 60).map((edge) => ({ ...edge }));

  useEffect(() => {
    const element = containerRef.current;
    if (!element) return undefined;
    const observer = new ResizeObserver(([entry]) => setDimensions({
      width: Math.max(240, entry.contentRect.width), height: Math.max(240, entry.contentRect.height),
    }));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  if (!nodes.length || !links.length) return null;
  return <section className="chat-graph" aria-label="Graph relationships visualization">
    <div className="chat-graph-heading"><Network size={15} /><strong>Evidence graph</strong><span>{nodes.length} entities · {links.length} relationships</span></div>
    <div className="chat-graph-canvas" ref={containerRef}>
      <ForceGraph width={dimensions.width} height={dimensions.height} graphData={{ nodes, links }}
        backgroundColor={resolvedTheme === 'dark' ? '#171918' : '#f7f8f6'}
        nodeLabel={(node) => `${node.name} · ${node.type || 'Entity'}`}
        linkLabel={(link) => `${link.type || 'RELATED_TO'}${link.confidence == null ? '' : ` · confidence ${Number(link.confidence).toFixed(2)}`}`}
        linkColor={() => resolvedTheme === 'dark' ? '#78827c' : '#87918b'}
        linkWidth={(link) => link.on_path ? 2.5 : 1.25}
        nodeColor={(node) => TYPE_COLORS[node.type] || '#718078'}
        nodeRelSize={5} cooldownTicks={80} enableNodeDrag />
    </div>
  </section>;
}
