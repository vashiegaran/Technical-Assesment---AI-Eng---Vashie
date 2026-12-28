'use client';

import { useState } from 'react';
import { ArrowUpRight, FileText, FileType, Globe, ImagePlus, LoaderCircle, RefreshCw, Trash2 } from 'lucide-react';

export const communityColors = ['#647fc0', '#ba7d66', '#78a88a', '#b09960', '#b47eaa', '#66a3a6'];

export function sourceUrl(value) {
  try {
    const parsed = new URL(value);
    return ['http:', 'https:'].includes(parsed.protocol) ? parsed : null;
  } catch {
    return null;
  }
}

export function SmallHeading({ children }) { return <div className="small-heading">{children}</div>; }
export function QuickCard({ title, value }) { return <div className="quick-card"><SmallHeading>{title}</SmallHeading><strong>{value ?? '\u2014'}</strong></div>; }

export const ingestionStages = ['preparing', 'deduplicating', 'chunking', 'extracting', 'indexing', 'saving'];

export function ingestionProgress(item) {
  const current = ingestionStages.indexOf(item.ingestion_stage);
  return ingestionStages.map((stage, index) => ({
    stage,
    state: item.status === 'completed' ? 'completed'
      : current < 0 ? 'waiting'
        : index < current ? 'completed'
          : index === current && item.status === 'failed' ? 'failed'
            : index === current && item.status === 'processing' ? 'processing' : 'waiting',
  }));
}

export function IngestionProgress({ item }) {
  const unknown = item.status === 'failed' && !ingestionStages.includes(item.ingestion_stage);
  return <section className="ingestion-progress" aria-label="Ingestion progress"><h3>Ingestion progress</h3>{unknown && <p className="ingestion-unknown" role="status">Failure stage unknown.</p>}<ol>{ingestionProgress(item).map(({ stage, state }) => <li key={stage} className={`ingestion-step ${state}`}><span className="ingestion-step-marker" aria-hidden="true" /><span className="ingestion-step-name">{stage}</span><span className="ingestion-step-state">{state}</span></li>)}</ol></section>;
}

export async function requestDocumentAction(api, id, action, fetcher = fetch) {
  const response = await fetcher(`${api}/api/documents/${encodeURIComponent(id)}${action === 'retry' ? '/retry' : ''}`, { method: action === 'retry' ? 'POST' : 'DELETE' });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    const messages = { 404: 'Document no longer exists.', 409: 'The document has a conflicting operation or cannot be retried.', 503: 'The ingestion worker is unavailable.' };
    const detail = typeof result.detail === 'string' ? result.detail : '';
    throw new Error([messages[response.status] || `Request failed (HTTP ${response.status}).`, detail && detail !== messages[response.status] ? detail : ''].filter(Boolean).join(' '));
  }
  return result;
}

export function DocumentActions({ item, online, workerReady, fresh, busy, inFlight, error, notice, workerError, onAction }) {
  const disabled = !online || !workerReady || !fresh || Boolean(busy) || inFlight || item.deletion_requested;
  return <section className="document-actions" aria-label="Document actions"><div className="document-action-buttons">{item.status === 'failed' && <button className="outline-button" type="button" disabled={disabled} onClick={() => onAction('retry')}><RefreshCw size={15} />{busy === 'retry' ? 'Requesting retry...' : 'Retry ingestion'}</button>}<button className="outline-button delete-button" type="button" disabled={disabled || item.status === 'processing'} onClick={() => onAction('delete')}><Trash2 size={15} />{busy === 'delete' ? 'Requesting deletion...' : 'Delete document'}</button></div><div className="document-action-status" aria-live="polite">{busy && <p>{busy === 'retry' ? 'Requesting retry...' : 'Requesting deletion...'}</p>}{notice && <p>{notice}</p>}{item.deletion_requested && <p>Deletion queued. Waiting for the worker to remove this document.</p>}{!fresh && <p>Document data may be out of date. Actions are unavailable until refresh succeeds.</p>}{fresh && !online && <p>Backend unavailable. Actions are disabled.</p>}{fresh && online && !workerReady && <p>Ingestion worker unavailable. Actions are disabled.</p>}{item.status === 'processing' && !item.deletion_requested && <p>Deletion is unavailable while processing.</p>}{workerError && <p className="document-action-error">Worker error: {String(workerError)}</p>}{error && <p className="document-action-error" role="alert">{error}</p>}</div></section>;
}

export function IngestionFailure({ item, compact = false }) {
  if (item.status !== 'failed') return null;
  const reason = typeof item.error === 'string' && item.error.trim() && item.error.trim() !== 'Ingestion failed'
    ? item.error
    : 'Failure details were not recorded.';
  const stage = ingestionStages.includes(item.ingestion_stage) ? item.ingestion_stage : 'unknown stage';
  return <span className={`ingestion-failure ${compact ? 'compact' : ''}`}><span className="ingestion-failure-heading">Ingestion failed: {stage}</span><span className="ingestion-failure-reason">{reason}</span></span>;
}

const commonsCache = new Map();
const COMMONS_API = 'https://commons.wikimedia.org/w/api.php';

function safeCommonsUrl(value, host) {
  try {
    const url = new URL(value);
    return url.protocol === 'https:' && url.hostname === host && !url.port && !url.username && !url.password ? url.href : null;
  } catch {
    return null;
  }
}

function metadataText(value) {
  const text = String(value || '').replace(/<[^>]*>/g, ' ').replace(/&(#x[\da-f]+|#\d+|amp|lt|gt|quot|apos|nbsp);/gi, (match, entity) => {
    const named = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ' };
    if (entity[0] !== '#') return named[entity.toLowerCase()] || match;
    const number = entity[1].toLowerCase() === 'x' ? parseInt(entity.slice(2), 16) : parseInt(entity.slice(1), 10);
    return number > 0 && number <= 0x10ffff && !(number >= 0xd800 && number <= 0xdfff) ? String.fromCodePoint(number) : '';
  }).replace(/\s+/g, ' ').trim();
  return text.length <= 300 ? text : '';
}

function commonsName(value) {
  if (typeof value !== 'string' || value.length > 120) return null;
  const name = value.replace(/[^\p{L}\p{M}\p{N}\s]/gu, ' ').replace(/\s+/g, ' ').trim();
  return name || null;
}

async function lookupCommons(id) {
  if (!/^Q[1-9]\d{0,11}$/.test(id || '')) throw new Error('Invalid entity ID');
  return searchCommons(`id:${id}`, `haswbstatement:P180=${id}`);
}

async function lookupCommonsByName(value) {
  const name = commonsName(value);
  if (!name) throw new Error('Invalid entity name');
  return searchCommons(`name:${name}`, `"${name}"`);
}

async function searchCommons(key, search) {
  const cached = commonsCache.get(key);
  if (cached && cached.expires > Date.now()) return cached.promise;
  const promise = (async () => {
    const parameters = new URLSearchParams({
      action: 'query', format: 'json', origin: '*', generator: 'search',
      gsrsearch: search, gsrnamespace: '6', gsrlimit: '5',
      prop: 'imageinfo', iiprop: 'url|mime|extmetadata', iiurlwidth: '400',
      iiextmetadatafilter: 'Artist|LicenseShortName',
    });
    const response = await fetch(`${COMMONS_API}?${parameters}`, {
      credentials: 'omit', referrerPolicy: 'no-referrer', redirect: 'error', signal: AbortSignal.timeout(8000),
    });
    if (!response.ok) throw new Error('Commons unavailable');
    const data = await response.json();
    if (data.error) throw new Error('Commons unavailable');
    const pages = Object.values(data.query?.pages || {}).sort((left, right) => (left.index || 0) - (right.index || 0));
    for (const page of pages) {
      const info = page.imageinfo?.[0];
      const url = safeCommonsUrl(info?.thumburl, 'upload.wikimedia.org');
      const source = safeCommonsUrl(info?.descriptionurl, 'commons.wikimedia.org');
      const artist = metadataText(info?.extmetadata?.Artist?.value);
      const license = metadataText(info?.extmetadata?.LicenseShortName?.value);
      if (url && source && new URL(source).pathname.startsWith('/wiki/File:') && /^image\/(jpeg|png|webp)$/.test(info?.mime || '') && artist && license) {
        return { url, source, artist, license };
      }
    }
    return null;
  })();
  commonsCache.set(key, { promise, expires: Date.now() + 6 * 60 * 60 * 1000 });
  if (commonsCache.size > 100) commonsCache.delete(commonsCache.keys().next().value);
  try {
    return await promise;
  } catch (error) {
    if (commonsCache.get(key)?.promise === promise) commonsCache.delete(key);
    throw error;
  }
}

function useCommonsImage(entity) {
  const id = /^Q[1-9]\d{0,11}$/.test(entity?.wikidata_id || '') ? entity.wikidata_id : null;
  const name = id ? null : commonsName(entity?.name);
  const key = id ? `id:${id}` : name ? `name:${name}` : null;
  const [result, setResult] = useState(null);
  const state = key && result?.key === key ? result : null;
  async function load() {
    if (!key) return;
    setResult({ key, status: 'loading' });
    try {
      const image = id ? await lookupCommons(id) : await lookupCommonsByName(name);
      setResult({ key, status: image ? 'ready' : 'empty', image });
    } catch {
      setResult({ key, status: 'error' });
    }
  }
  return { id, name, state, load };
}

function CommonsControls({ entity, lookup, compact = false }) {
  const { id, name, state, load } = lookup;
  if (!id && !name) return null;
  const description = id ? `Depicts ${entity.name}` : `Search result for ${entity.name}`;
  if (state?.status === 'ready') return <a className={`commons-credit ${compact ? 'compact' : ''}`} href={state.image.source} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer" title={`${description}. ${state.image.artist}, ${state.image.license}. View file on Wikimedia Commons.`}>{description} &middot; {state.image.artist} &middot; {state.image.license} / Commons</a>;
  if (state?.status === 'empty') return <span className={`commons-message ${compact ? 'compact' : ''}`}>{id ? 'No verified Commons image' : 'No Commons search result'}</span>;
  return <button type="button" className={`commons-load ${compact ? 'compact' : ''}`} onClick={load} disabled={state?.status === 'loading'} title={`Search Wikimedia Commons for ${id || name}; your browser connects to Commons`} aria-label={id ? `Load Commons image for ${entity.name}` : `Search Commons for ${entity.name}`}><ImagePlus size={14} />{state?.status === 'loading' ? 'Loading' : state?.status === 'error' ? 'Retry image' : id ? 'Load image' : 'Search Commons'}</button>;
}

function CardImage({ src, alt = '' }) {
  const [loaded, setLoaded] = useState(false);
  const [failed, setFailed] = useState(false);
  if (!src || failed) return null;
  return <img src={src} alt={alt} loading="lazy" referrerPolicy="no-referrer" draggable={false} onLoad={() => setLoaded(true)} onError={() => setFailed(true)} className={`card-image ${loaded ? 'loaded' : ''}`} />;
}

function imageUrl(value) {
  try {
    const url = new URL(value);
    return url.protocol === 'https:' && !url.username && !url.password && !url.port ? url.href : null;
  } catch {
    return null;
  }
}

function documentFormat(item) {
  const mediaType = item.media_type || '';
  if (mediaType.includes('pdf')) return { label: 'PDF', className: 'document-cover-pdf', Icon: FileText };
  if (mediaType.includes('wordprocessingml') || /\.docx?$/i.test(item.title || '')) return { label: 'DOCX', className: 'document-cover-docx', Icon: FileType };
  if (mediaType.includes('spreadsheet') || /\.xlsx?$/i.test(item.title || '')) return { label: 'XLSX', className: 'document-cover-xlsx', Icon: FileType };
  if (mediaType.includes('html')) return { label: 'HTML', className: 'document-cover-html', Icon: Globe };
  return { label: 'TXT', className: 'document-cover-text', Icon: FileText };
}

function DocumentCover({ item, src }) {
  const format = documentFormat(item);
  const FormatIcon = format.Icon;
  return <span className={`document-cover ${format.className}`} aria-label={`${format.label} document cover`}><span className="document-cover-fallback"><FormatIcon size={50} strokeWidth={1} /><strong>{format.label}</strong></span><CardImage src={src} alt="" /></span>;
}

export function DocumentCard({ item, onSelect, landscape = false }) {
  const source = sourceUrl(item.url);
  const lookup = useCommonsImage(item.main_entity);
  const src = lookup.state?.image?.url || imageUrl(item.main_entity?.image_url);
  return <div className={`document-card-wrap ${landscape ? 'landscape' : 'portrait'}`}><button className="image-card document-card" onClick={() => onSelect(item)}><DocumentCover item={item} src={src} /><span className="image-overlay" /><span className="image-card-copy"><span>{source?.hostname || item.publisher || item.media_type || 'Document'}</span><strong>{item.title || 'Untitled document'}</strong><IngestionFailure item={item} compact /></span>{(item.deletion_requested || (item.status && item.status !== 'completed')) && <span className={`card-status ${item.status}`}>{item.status === 'processing' && <LoaderCircle size={12} className="spin" />}{item.deletion_requested ? 'Deletion queued' : item.status === 'processing' && ingestionStages.includes(item.ingestion_stage) ? item.ingestion_stage : item.status}</span>}</button>{source && <a className="card-source-link" href={source.href} target="_blank" rel="noopener noreferrer" title={`Open source at ${source.hostname}`} aria-label={`Open source at ${source.hostname}`}><ArrowUpRight size={16} /></a>}<CommonsControls entity={item.main_entity} lookup={lookup} /></div>;
}

export function EntityCard({ item, onSelect }) {
  const color = item.community_id == null ? '#777777' : communityColors[Math.abs(Number(item.community_id) || 0) % communityColors.length];
  const initials = (item.name || '?').split(/\s+/).slice(0, 2).map((word) => word[0]).join('').toUpperCase();
  const lookup = useCommonsImage(item);
  const src = lookup.state?.image?.url || imageUrl(item.image_url);
  return <div className="document-card-wrap portrait"><button className="image-card entity-card" style={{ '--community-color': color, height: '100%' }} onClick={() => onSelect(item)}><span className="entity-initials">{initials}</span><CardImage key={src} src={src} /><span className="image-overlay" /><span className="entity-type">{item.type || 'Entity'}</span><span className="community-dot" /><span className="image-card-copy"><strong>{item.name || 'Unnamed entity'}</strong></span></button><CommonsControls entity={item} lookup={lookup} /></div>;
}

export function CommunityImage({ entity }) {
  const lookup = useCommonsImage(entity);
  const [failedUrl, setFailedUrl] = useState(null);
  const image = lookup.state?.image;
  const src = image?.url || imageUrl(entity?.image_url);
  return <div className="community-image"><div className="community-image-frame">{src && src !== failedUrl ? <img src={src} alt={entity?.name || 'Community representative'} loading="lazy" referrerPolicy="no-referrer" onError={() => setFailedUrl(src)} /> : <span aria-hidden="true">{(entity?.name || '?').slice(0, 1).toUpperCase()}</span>}</div><CommonsControls entity={entity} lookup={lookup} compact /></div>;
}

export function CommunityCard({ item, selected, onSelect }) {
  const color = communityColors[Math.abs(Number(item.id) || 0) % communityColors.length];
  return <article className={`cluster-card ${selected ? 'selected' : ''}`} style={{ '--community-color': color }}><CommunityImage entity={item.main_entity} /><button type="button" className="cluster-select" onClick={() => onSelect(String(item.id))} aria-pressed={selected}><span className="cluster-label"><i />Cluster {item.id}</span><strong>{item.title || `Community ${item.id}`}</strong><span>{item.size} {item.size === 1 ? 'entity' : 'entities'}</span>{item.main_entity?.name && <span className="cluster-representative">{item.main_entity.name}</span>}</button><details style={{ padding: '0 12px 12px', fontSize: 12, overflowWrap: 'anywhere' }}><summary style={{ cursor: 'pointer' }}>Summary and members</summary>{item.summary ? <><strong>Last indexed summary</strong><p>{item.summary}</p></> : <p>Summary unavailable.</p>}{item.member_names?.length ? <><strong>Current members</strong><ul>{item.member_names.map((name, index) => <li key={`${name}-${index}`}>{name}</li>)}</ul>{item.member_count > item.member_names.length && <p>Showing {item.member_names.length} of {item.member_count} members.</p>}</> : <p>{Array.isArray(item.member_names) ? 'No members.' : 'Member list unavailable.'}</p>}</details></article>;
}