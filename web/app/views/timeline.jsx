'use client';

import { useEffect, useState } from 'react';
import { ChevronLeft, ChevronRight, Search } from 'lucide-react';
import styles from './timeline.module.css';

const PAGE_SIZE = 20;
const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];

export function formatEventDate(value, precision) {
  if (typeof value !== 'string') return 'Unknown date';
  if (precision === 'year' && /^\d{4}$/.test(value)) return value;
  const match = /^(\d{4})-(\d{2})(?:-(\d{2}))?$/.exec(value);
  if (!match || Number(match[2]) < 1 || Number(match[2]) > 12) return value;
  const month = MONTHS[Number(match[2]) - 1];
  if (precision === 'month' && !match[3]) return `${month} ${match[1]}`;
  if (precision === 'day' && match[3]) return `${month} ${Number(match[3])}, ${match[1]}`;
  return value;
}

export async function requestTimeline(api, filters, offset, signal, fetcher = fetch) {
  const params = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String(offset) });
  for (const [key, value] of Object.entries(filters)) if (value) params.set(key, value);
  const response = await fetcher(`${api}/api/events?${params}`, { signal });
  if (!response.ok) throw new Error(`Unable to load events (HTTP ${response.status}).`);
  return response.json();
}

export function TimelineEvent({ item, onOpenDocument }) {
  return <article className={styles.event}>
    <div className={styles.date}><time dateTime={item.date}>{formatEventDate(item.date, item.precision)}</time><span>{item.precision} precision</span></div>
    <div className={styles.body}>
      <h3>{item.what}</h3>
      <div className={styles.metadata}><span>Importance {item.importance}/100</span><span>{item.article_count} {item.article_count === 1 ? 'document' : 'documents'}</span><span>{item.source_count} {item.source_count === 1 ? 'source' : 'sources'}</span></div>
      {item.participants.length > 0 && <p className={styles.participants}>{item.participants.map((participant) => participant.name).join(' / ')}{item.participants_truncated && ' / more'}</p>}
      <details className={styles.evidence}><summary>Evidence ({item.sources.length}{item.sources_truncated ? '+' : ''})</summary>
        {item.sources.length ? <ul>{item.sources.map((source) => <li key={source.chunk_id}>
          <div className={styles.sourceHeading}>{onOpenDocument ? <button type="button" onClick={() => onOpenDocument(source.article_id)}>{source.article_title}</button> : <strong>{source.article_title}</strong>} <span> / chunk {source.chunk_position + 1}</span></div>
          <p>{source.excerpt}{source.excerpt_truncated ? '...' : ''}</p>
          <small>Reported: {source.date_text || formatEventDate(source.reported_date, source.precision)} ({source.precision} precision)</small>
        </li>)}</ul> : <p>No source evidence available.</p>}
        {item.sources_truncated && <p>Additional sources are not shown.</p>}
      </details>
    </div>
  </article>;
}

export default function TimelineView({ api, online, onOpenDocument }) {
  const [draft, setDraft] = useState({ search: '', start_date: '', end_date: '' });
  const [filters, setFilters] = useState({ search: '', start_date: '', end_date: '' });
  const [offset, setOffset] = useState(0);
  const [result, setResult] = useState(null);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!online) { setResult(null); setError(''); return; }
    const controller = new AbortController();
    setResult(null);
    setError('');
    requestTimeline(api, filters, offset, controller.signal)
      .then((data) => { if (!controller.signal.aborted) setResult(data); })
      .catch((failure) => { if (!controller.signal.aborted) setError(failure.message); });
    return () => controller.abort();
  }, [api, online, filters, offset]);

  function applyFilters(event) {
    event.preventDefault();
    if (draft.start_date && draft.end_date && draft.start_date > draft.end_date) {
      setError('Start date must not be after end date.');
      return;
    }
    setError('');
    setOffset(0);
    setFilters({ ...draft });
  }

  return <section className={styles.timeline} aria-labelledby="timeline-title">
    <header className={styles.header}><div><div className={styles.eyebrow}>RESEARCH</div><h2 id="timeline-title">Event timeline</h2></div>{result && <span>{result.total} events</span>}</header>
    <form className={styles.filters} onSubmit={applyFilters}>
      <label className={styles.search}><span>Search events</span><div><Search size={16} /><input type="search" maxLength={200} value={draft.search} onChange={(event) => setDraft({ ...draft, search: event.target.value })} /></div></label>
      <label><span>From</span><input type="date" value={draft.start_date} onChange={(event) => setDraft({ ...draft, start_date: event.target.value })} /></label>
      <label><span>To</span><input type="date" value={draft.end_date} onChange={(event) => setDraft({ ...draft, end_date: event.target.value })} /></label>
      <button type="submit" disabled={!online}>Apply filters</button>
    </form>
    {!online ? <p className={styles.message}>Timeline unavailable while the API is disconnected.</p> : error ? <p className={styles.error} role="alert">{error}</p> : !result ? <p className={styles.message}>Loading events...</p> : !result.items.length ? <p className={styles.message}>No events found.</p> : <div className={styles.list}>{result.items.map((item) => <TimelineEvent key={item.id} item={item} onOpenDocument={onOpenDocument} />)}</div>}
    {online && result && !error && <footer className={styles.pagination}><span>{result.total ? `${offset + 1}-${offset + result.items.length} of ${result.total}` : '0 events'}</span><button type="button" aria-label="Previous page" title="Previous page" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}><ChevronLeft size={17} /></button><button type="button" aria-label="Next page" title="Next page" disabled={offset + PAGE_SIZE >= result.total || offset + PAGE_SIZE > 1000000} onClick={() => setOffset(offset + PAGE_SIZE)}><ChevronRight size={17} /></button></footer>}
  </section>;
}