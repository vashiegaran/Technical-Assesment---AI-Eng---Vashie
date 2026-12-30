'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { Activity, ArrowLeft, ArrowRight, ArrowUpRight, CircleAlert, Database, FileText, RefreshCw, Search, Upload, X } from 'lucide-react';
import { toast } from 'sonner';
import TopBar, { views } from '../components/layout/top-bar';
import { DocumentCard, EntityCard, QuickCard, SmallHeading, requestDocumentAction } from '../components/common/cards';
import ChatView from './views/chat';
import GraphView from './views/graph';
import HistoryView from './views/history';
import HowItWorksView from './views/how-it-works';
import EvaluationView from './views/evaluation';
import SettingsView from './views/settings';
import TimelineView from './views/timeline';
import DocumentDetails from '../components/common/document-details';
import EntitySummary from '../components/common/entity-summary';
import WikimediaDetails from '../components/common/wikimedia-details';

const api = process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000';
const pageSize = 24;

async function get(path, signal) {
  const response = await fetch(`${api}${path}`, { signal });
  if (!response.ok) throw new Error(`Request failed (${response.status})`);
  return response.json();
}

async function getDocuments(signal, currentPage, search) {
  const params = new URLSearchParams({ limit: String(pageSize), offset: String((currentPage - 1) * pageSize) });
  if (search) params.set('search', search);
  return get(`/api/documents?${params}`, signal);
}

function readLocation() {
  if (typeof window === 'undefined') return { view: 'overview', search: '', page: 1, detail: null, conversation: null };
  const parts = window.location.pathname.split('/').filter(Boolean);
  const params = new URLSearchParams(window.location.search);
  return { view: views.some((item) => item.id === parts[0]) ? parts[0] : 'overview', search: params.get('q') || '', page: Math.max(1, Number.parseInt(params.get('page'), 10) || 1), detail: parts[1] || null, conversation: params.get('c') };
}

function Empty({ title, detail, action }) {
  return <div className="empty"><strong>{title}</strong><p>{detail}</p>{action}</div>;
}

function Count({ value }) {
  const [count, setCount] = useState(0);
  useEffect(() => {
    if (typeof value !== 'number') return;
    let frame;
    const start = performance.now();
    const tick = (now) => { const progress = Math.min(1, (now - start) / 1500); setCount(Math.round(value * (1 - (1 - progress) ** 4))); if (progress < 1) frame = requestAnimationFrame(tick); };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [value]);
  return typeof value === 'number' ? count : '\u2014';
}

export default function Dashboard() {
  const [location, setLocation] = useState({ view: 'overview', search: '', page: 1, detail: null, conversation: null });
  const [health, setHealth] = useState(null);
  const [documents, setDocuments] = useState(null);
  const [documentsFresh, setDocumentsFresh] = useState(false);
  const [documentAction, setDocumentAction] = useState(null);
  const [graph, setGraph] = useState(null);
  const [connection, setConnection] = useState('loading');
  const [refreshing, setRefreshing] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [type, setType] = useState('');
  const [community, setCommunity] = useState('');
  const [graphSelection, setGraphSelection] = useState(null);
  const [searchInput, setSearchInput] = useState('');
  const [hour, setHour] = useState(null);
  const inputRef = useRef(null);
  const searchTimer = useRef(null);
  const refreshVersion = useRef(0);
  const appliedRefreshVersion = useRef(0);
  const actionInFlight = useRef(false);
  const { view, search, page, detail, conversation } = location;

  useEffect(() => { const sync = () => { const next = readLocation(); setLocation(next); setSearchInput(next.search); }; sync(); window.addEventListener('popstate', sync); return () => { window.removeEventListener('popstate', sync); clearTimeout(searchTimer.current); }; }, []);
  useEffect(() => { setHour(new Date().getHours()); }, []);
  function navigate(nextView, options = {}) {
    clearTimeout(searchTimer.current);
    const params = new URLSearchParams();
    if (options.search) params.set('q', options.search);
    if (options.page > 1) params.set('page', String(options.page));
    if (options.conversation) params.set('c', options.conversation);
    const path = nextView === 'overview' ? '/' : `/${nextView}${options.detail ? `/${encodeURIComponent(options.detail)}` : ''}`;
    window.history[options.replace ? 'replaceState' : 'pushState']({}, '', `${path}${params.size ? `?${params}` : ''}`);
    setLocation(readLocation());
    setSearchInput(options.search || '');
    setGraphSelection(null);
  }

  const refresh = useCallback(async (signal, showSpinner = false) => {
    const version = ++refreshVersion.current;
    if (showSpinner) setRefreshing(true);
    const [healthResult, documentsResult, graphResult] = await Promise.allSettled([
      get('/api/health', signal), getDocuments(signal, view === 'documents' ? page : 1, view === 'documents' ? search : ''), get('/api/graph?limit=300', signal),
    ]);
    if (signal?.aborted || version < appliedRefreshVersion.current) return;
    appliedRefreshVersion.current = version;
    setHealth(healthResult.status === 'fulfilled' ? healthResult.value : null);
    if (documentsResult.status === 'fulfilled') setDocuments(documentsResult.value);
    setDocumentsFresh(documentsResult.status === 'fulfilled');
    setGraph(graphResult.status === 'fulfilled' ? graphResult.value : null);
    setConnection(healthResult.status !== 'fulfilled' ? 'offline' : healthResult.value?.status !== 'ok' || documentsResult.status !== 'fulfilled' || graphResult.status !== 'fulfilled' ? 'degraded' : 'online');
    setRefreshing(false);
  }, [page, search, view]);

  const pending = (health?.queue?.pending || 0) + (health?.queue?.processing || 0);
  const deletionPending = documents?.items?.some((item) => item.deletion_requested);
  useEffect(() => {
    const controller = new AbortController();
    refresh(controller.signal);
    const timer = setInterval(() => refresh(controller.signal), pending || deletionPending ? 2000 : 5000);
    return () => { controller.abort(); clearInterval(timer); };
  }, [refresh, Boolean(pending), Boolean(deletionPending)]);

  async function uploadFiles(files) {
    const chosen = Array.from(files || []);
    if (!chosen.length) return;
    setUploading(true);
    for (const file of chosen) {
      if (!/\.(pdf|txt|html?|docx|xlsx)$/i.test(file.name)) { toast.error(`${file.name}: select a PDF, TXT, HTML, DOCX, or XLSX file.`); continue; }
      if (file.size > 10 * 1024 * 1024) { toast.error(`${file.name}: file exceeds 10 MB.`); continue; }
      const body = new FormData();
      body.append('file', file);
      const notification = toast.loading(`Uploading ${file.name}...`);
      try {
        const response = await fetch(`${api}/api/documents`, { method: 'POST', body });
        if (!response.ok) { const result = await response.json().catch(() => ({})); throw new Error(result.detail || `HTTP ${response.status}`); }
        toast.success(`${file.name} uploaded`, { id: notification });
      } catch (error) { toast.error(`${file.name}: ${error.message}`, { id: notification }); }
    }
    setUploading(false);
    refresh();
  }

  const online = connection === 'online' || connection === 'degraded';
  const capabilities = health?.capabilities || {};
  const items = Array.isArray(documents?.items) ? documents.items : [];
  const nodes = Array.isArray(graph?.nodes) ? graph.nodes : [];
  const term = search.trim().toLowerCase();
  const filteredDocuments = items.filter((item) => `${item.title || ''} ${item.publisher || ''}`.toLowerCase().includes(term));
  const filteredNodes = nodes.filter((item) => `${item.name || ''} ${item.type || ''}`.toLowerCase().includes(term) && (!type || item.type === type) && (!community || String(item.community_id) === community));
  const documentListing = [];
  documentListing.length = documents?.total || 0;
  filteredDocuments.forEach((item, index) => { documentListing[(page - 1) * pageSize + index] = item; });
  const listing = view === 'documents' ? documentListing : filteredNodes;
  const selected = view === 'graph' ? (graphSelection && (nodes.find((item) => item.id === graphSelection.id) || graphSelection)) : detail ? (view === 'documents' ? items : nodes).find((item) => String(item.id) === decodeURIComponent(detail)) : null;
  const heading = views.find((item) => item.id === view)?.label;
  const canUpload = online && capabilities.upload && !uploading;
  const stats = [
    { label: 'Documents', value: documents?.total, icon: FileText, target: 'documents' },
    { label: 'Processing', value: health?.queue?.processing, icon: Activity, target: 'documents' },
    { label: 'Entities', value: health?.counts?.entities, icon: Database, target: 'entities' },
    { label: 'Failed', value: health?.queue?.failed, icon: CircleAlert, target: 'documents' },
  ];
  const period = hour == null ? 'night' : hour < 12 ? 'morning' : hour < 17 ? 'afternoon' : hour < 21 ? 'evening' : 'night';
  const greeting = hour == null ? 'Welcome, Atlas' : period === 'morning' ? 'Good morning, Atlas' : period === 'afternoon' ? 'Good afternoon, Atlas' : period === 'evening' ? 'Good evening, Atlas' : 'Good night, Atlas';
  const selectItem = (item) => view === 'graph' ? setGraphSelection(item) : navigate(view === 'overview' ? 'documents' : view, { detail: item.id });
  const closeDetails = () => view === 'graph' ? setGraphSelection(null) : navigate(view, { search, page });

  async function handleDocumentAction(item, action) {
    if (actionInFlight.current || !online || !documentsFresh || !health?.ingestion?.ready || item.deletion_requested || item.status === 'processing' || (action === 'retry' && item.status !== 'failed')) return;
    const name = item.title || 'Untitled document';
    const prompt = action === 'delete'
      ? `Delete "${name}"? The worker removes its record and indexed data asynchronously. Older or unverified upload files are retained on disk.`
      : `Retry ingestion for "${name}"? This may call a paid provider and incur costs.`;
    if (!window.confirm(prompt)) return;
    actionInFlight.current = true;
    setDocumentAction({ id: String(item.id), busy: action });
    try {
      const result = await requestDocumentAction(api, item.id, action);
      appliedRefreshVersion.current = ++refreshVersion.current;
      setDocuments((previous) => previous && { ...previous, items: previous.items.map((entry) => String(entry.id) === String(item.id) ? { ...entry, ...result, ...(action === 'retry' ? { error: null, ingestion_stage: null } : {}) } : entry) });
      setDocumentAction({ id: String(item.id), notice: action === 'retry' ? 'Retry requested. Waiting for the worker.' : '' });
    } catch (error) {
      setDocumentAction({ id: String(item.id), error: error.message || 'Request failed. Check your connection and try again.' });
    } finally {
      actionInFlight.current = false;
      refresh();
    }
  }

  return <div className="app-shell"><TopBar view={view} navigate={navigate} connection={connection} health={health} />
    {connection === 'offline' && <div className="connection-alert" role="alert"><span>Backend unavailable. Retrying...</span><button onClick={() => refresh(undefined, true)}>Retry</button></div>}
    {!documentsFresh && documents && <div className="connection-alert" role="status">Document data may be out of date. Retrying refresh...</div>}
    <input ref={inputRef} type="file" accept=".pdf,.txt,.html,.htm,.docx,.xlsx" multiple hidden onChange={(event) => { uploadFiles(event.target.files); event.target.value = ''; }} />
    <main className="main"><div className={`content ${view === 'chat' ? 'chat-content' : ''}`}>
      {view !== 'chat' && <><div className="breadcrumbs">App <span>/</span> <strong>{heading}</strong>{selected && <><span>/</span> {selected.title || selected.name}</>}</div><div className="section-nav">{(view === 'overview' || view === 'documents') && <button className="outline-button" onClick={() => inputRef.current?.click()} disabled={!canUpload}><Upload size={16} />{uploading ? 'Uploading...' : 'Upload'}</button>}<button className="outline-button" onClick={() => refresh(undefined, true)}><RefreshCw size={16} className={refreshing ? 'spin' : ''} />Refresh</button></div>{view !== 'overview' && <h1 className="page-title">{heading}</h1>}</>}
      {view === 'overview' && <><section className={`hero hero-${period}`}><div><div className="hero-kicker">YOUR KNOWLEDGE WORKSPACE</div><h1>{greeting}.</h1><p>Your knowledge base has <strong>{documents?.total ?? '\u2014'}</strong> documents and <strong>{health?.counts?.entities ?? '\u2014'}</strong> entities.</p></div><div className="hero-actions"><button className="primary-button" onClick={() => inputRef.current?.click()} disabled={!canUpload}><Upload size={16} /> Upload document</button><button className="hero-button" onClick={() => navigate('chat')}>Ask a question <ArrowUpRight size={15} /></button><button className="hero-button" onClick={() => navigate('graph')}>Open graph <ArrowUpRight size={15} /></button></div></section><div className="stats-grid">{stats.map(({ label, value, icon: Icon, target }) => <button className="stat" key={label} onClick={() => navigate(target)}><div className="stat-top"><span>{label}</span><Icon size={18} /></div><strong><Count value={value} /></strong><small>View {label.toLowerCase()} <ArrowUpRight size={13} /></small></button>)}</div><section className="atlas-section"><div className="section-heading"><div><SmallHeading>Library</SmallHeading><h2>Recent documents</h2></div><button className="text-button" onClick={() => navigate('documents')}>View all <ArrowUpRight size={15} /></button></div>{items.length ? <div className="recent-grid">{items.slice(0, 4).map((item) => <DocumentCard key={item.id} item={item} onSelect={selectItem} landscape />)}</div> : <Empty title={documents ? 'No documents yet' : 'Documents unavailable'} detail={documents ? 'Your uploaded documents will appear here.' : 'Connect the API to view your library.'} action={documents && <button className="outline-button" disabled={!canUpload} onClick={() => inputRef.current?.click()}>Upload your first document</button>} />}</section><section className="atlas-section"><div className="section-heading"><div><SmallHeading>Ingestion</SmallHeading><h2>Queue status</h2></div><button className="icon-button" onClick={() => refresh(undefined, true)} aria-label="Refresh queue" title="Refresh queue"><RefreshCw size={16} className={refreshing ? 'spin' : ''} /></button></div><div className="queue-grid"><QuickCard title="Pending" value={health?.queue?.pending} /><QuickCard title="Processing" value={health?.queue?.processing} /><QuickCard title="Failed" value={health?.queue?.failed} /></div></section></>}
      {view === 'chat' && (capabilities.query ? <ChatView api={api} online={online} initialConversationId={conversation} onNew={() => navigate('chat', { replace: true })} /> : <Empty title="Chat unavailable" detail={online ? 'The query backend has not been implemented yet.' : 'Connect the API to use chat.'} />)}
      {view === 'history' && (capabilities.history ? <HistoryView api={api} online={online} onOpen={(id) => navigate('chat', { conversation: id })} /> : <Empty title="History unavailable" detail={online ? 'Conversation history has not been implemented yet.' : 'Connect the API to view history.'} />)}
      {view === 'evaluation' && <EvaluationView api={api} online={online} />}
      {view === 'how-it-works' && <HowItWorksView navigate={navigate} />}
      {view === 'settings' && <>{capabilities.settings ? <SettingsView api={api} online={online} /> : <Empty title="Settings unavailable" detail={online ? 'Settings management has not been implemented yet.' : 'Connect the API to manage settings.'} />}{health && <section className="atlas-section"><SmallHeading>System</SmallHeading><div className="queue-grid"><QuickCard title="Provider" value={health.provider} /><QuickCard title="Documents" value={health.counts?.articles} /><QuickCard title="Entities" value={health.counts?.entities} /><QuickCard title="Chunks" value={health.counts?.chunks} /><QuickCard title="Queue pending" value={health.queue?.pending} /><QuickCard title="Communities" value={health.counts?.communities} /></div></section>}</>}
      {(view === 'documents' || view === 'entities') && <section className="atlas-section"><div className="section-heading"><div><SmallHeading>{view === 'documents' ? 'Library' : 'Knowledge graph'}</SmallHeading><h2>{view === 'documents' ? 'Documents' : 'Entities'}</h2></div>{view === 'entities' && <label className="search"><Search size={16} /><input value={searchInput} onChange={(event) => { setSearchInput(event.target.value); clearTimeout(searchTimer.current); searchTimer.current = setTimeout(() => navigate('entities', { search: event.target.value }), 250); }} placeholder="Search entities" aria-label="Search entities" /></label>}</div>{listing.length ? <div className="card-grid">{listing.slice((page - 1) * pageSize, page * pageSize).map((item) => view === 'documents' ? <DocumentCard key={item.id} item={item} onSelect={selectItem} /> : <EntityCard key={item.id} item={item} onSelect={selectItem} />)}</div> : <Empty title={`No ${view} found`} detail={documents || graph ? 'Try a different search or upload a document to build the knowledge base.' : `Connect the API to view ${view}.`} />}{view === 'documents' && documents?.total > pageSize && <div className="pagination"><button className="outline-button" disabled={page <= 1} onClick={() => navigate('documents', { search, page: page - 1 })}>Previous</button><span>Page {page} of {Math.ceil(documents.total / pageSize)}</span><button className="outline-button" disabled={page >= Math.ceil(documents.total / pageSize)} onClick={() => navigate('documents', { search, page: page + 1 })}>Next</button></div>}</section>}
      {view === 'graph' && <GraphView graph={graph} onSelect={selectItem} />}
      {view === 'timeline' && <TimelineView api={api} online={online} onOpenDocument={(id) => navigate('documents', { detail: id })} />}
      {(selected || (view === 'documents' && detail)) && <div className="drawer-backdrop" onClick={closeDetails}><aside className="drawer" role="dialog" aria-modal="true" aria-label="Details" onClick={(event) => event.stopPropagation()}><div className="drawer-head"><SmallHeading>Details</SmallHeading><button className="icon-button" onClick={closeDetails} aria-label="Close details" title="Close details"><X size={18} /></button></div>{view === 'documents' ? <DocumentDetails key={detail} api={api} id={decodeURIComponent(detail)} item={selected} online={online} workerReady={Boolean(health?.ingestion?.ready)} fresh={documentsFresh} action={documentAction} workerError={health?.ingestion?.error} onAction={handleDocumentAction} /> : selected && <>{view !== 'entities' && view !== 'graph' && <h2>{selected.title || selected.name}</h2>}{(view === 'entities' || view === 'graph') && <><EntitySummary key={selected.id} api={api} id={selected.id} onOpenDocument={(articleId) => { closeDetails(); navigate('documents', { detail: articleId }); }} /><WikimediaDetails key={selected.id} entity={selected} /></>}{view !== 'entities' && view !== 'graph' && <dl>{Object.entries(selected).filter(([, value]) => value != null && typeof value !== 'object').map(([key, value]) => <div key={key}><dt>{key.replaceAll('_', ' ')}</dt><dd>{String(value)}</dd></div>)}</dl>}</>}</aside></div>}
    </div></main></div>;
}