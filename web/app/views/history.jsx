'use client';

import { useEffect, useState } from 'react';
import { ArrowUpRight, MessageSquare } from 'lucide-react';

export default function HistoryView({ api, online, onOpen }) {
  const [items, setItems] = useState(null);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!online) { setItems(null); return; }
    const controller = new AbortController();
    fetch(`${api}/api/conversations`, { signal: controller.signal })
      .then((response) => { if (!response.ok) throw new Error(`Request failed (${response.status}).`); return response.json(); })
      .then((data) => { setItems(Array.isArray(data.items) ? data.items : []); setError(''); })
      .catch((failure) => { if (failure.name !== 'AbortError') setError(failure.message); });
    return () => controller.abort();
  }, [api, online]);

  return <section className="panel history-panel"><div className="panel-heading"><div><div className="eyebrow muted">YOUR RESEARCH</div><h2>Conversations</h2></div></div>{error ? <div className="view-message" role="alert">{error}</div> : !online ? <div className="view-message">Conversation history is unavailable while the API is disconnected.</div> : items === null ? <div className="view-message">Loading conversations...</div> : items.length === 0 ? <div className="view-message">No conversations yet.</div> : <div className="history-list">{items.map((item) => <button className="history-row" key={item.id} onClick={() => onOpen(item.id)}><span className="history-icon"><MessageSquare size={16} /></span><span className="history-main"><strong>{item.title || 'Untitled conversation'}</strong><small>{item.last_summary || `${item.message_count || 0} messages`}</small></span><ArrowUpRight size={16} /></button>)}</div>}</section>;
}