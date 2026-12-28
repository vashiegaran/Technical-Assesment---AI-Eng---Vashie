'use client';

import { useEffect, useState } from 'react';
import { ArrowUpRight, Download } from 'lucide-react';
import { DocumentActions, IngestionFailure, IngestionProgress, sourceUrl } from './cards';
import styles from './document-details.module.css';

export async function requestDocumentDetails(api, id, signal, fetcher = fetch) {
  const response = await fetcher(`${api}/api/documents/${encodeURIComponent(id)}`, { signal });
  if (!response.ok) throw new Error(response.status === 404 ? 'This document is no longer available.' : `Unable to load document (HTTP ${response.status}).`);
  return response.json();
}

export async function requestOriginal(api, id, fetcher = fetch) {
  const response = await fetcher(`${api}/api/documents/${encodeURIComponent(id)}/original`);
  if (!response.ok) throw new Error(response.status === 409 ? 'The document is awaiting deletion.' : response.status === 404 ? 'The original file is unavailable.' : `Unable to download original (HTTP ${response.status}).`);
  const name = /^attachment; filename="([a-f0-9-]+\.(?:txt|pdf|html?|docx|xlsx))"$/i.exec(response.headers.get('content-disposition') || '')?.[1] || 'document';
  return { blob: await response.blob(), name };
}

export default function DocumentDetails({ api, id, item, online, workerReady, fresh, action, workerError, onAction }) {
  const [result, setResult] = useState(null);
  const [tab, setTab] = useState('summary');
  const [download, setDownload] = useState('');
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setResult(null);
    requestDocumentDetails(api, id, controller.signal)
      .then((data) => { if (!controller.signal.aborted) setResult({ id, data }); })
      .catch((error) => { if (!controller.signal.aborted) setResult({ id, error: error.message || 'Unable to load document.' }); });
    return () => controller.abort();
  }, [api, id, revision, item?.status, item?.deletion_requested]);

  async function downloadOriginal() {
    setDownload('loading');
    try {
      const { blob, name } = await requestOriginal(api, id);
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = name;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      setDownload('');
    } catch (error) { setDownload(error.message || 'Unable to download original.'); }
  }

  if (!result || result.id !== id) return <p role="status">Loading document...</p>;
  if (result.error) return <div><p role="alert">{result.error}</p><button className="outline-button" type="button" onClick={() => setRevision((value) => value + 1)}>Retry</button></div>;
  const documentItem = { ...item, ...result.data };
  const source = sourceUrl(documentItem.url);
  const text = tab === 'summary' ? documentItem.summary : documentItem.clean_text;
  function navigateTabs(event) {
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    event.preventDefault();
    const next = event.key === 'Home' ? 'summary' : event.key === 'End' ? 'text' : tab === 'summary' ? 'text' : 'summary';
    setTab(next);
    event.currentTarget.querySelector(next === 'summary' ? '#document-summary-tab' : '#document-text-tab')?.focus();
  }
  return <>
    <h2>{documentItem.title}</h2>
    {source && <a className="source-link" href={source.href} target="_blank" rel="noopener noreferrer">{source.hostname} <ArrowUpRight size={15} /></a>}
    <IngestionProgress item={documentItem} /><IngestionFailure item={documentItem} />
    <DocumentActions item={documentItem} online={online} workerReady={workerReady} fresh={fresh} inFlight={Boolean(action?.busy)} busy={action?.id === String(id) ? action.busy : null} error={action?.id === String(id) ? action.error : null} notice={action?.id === String(id) && documentItem.status === 'pending' ? action.notice : null} workerError={workerError} onAction={async (operation) => { await onAction(documentItem, operation); setRevision((value) => value + 1); }} />
    <button className={`outline-button ${styles.download}`} type="button" onClick={downloadOriginal} disabled={!online || download === 'loading' || documentItem.deletion_requested}><Download size={16} />{download === 'loading' ? 'Downloading...' : 'Download original'}</button>
    {download && download !== 'loading' && <p role="alert">{download}</p>}
    <div className={styles.tabs} role="tablist" aria-label="Document content" onKeyDown={navigateTabs}>
      <button id="document-summary-tab" type="button" role="tab" aria-controls="document-content-panel" tabIndex={tab === 'summary' ? 0 : -1} aria-selected={tab === 'summary'} onClick={() => setTab('summary')}>Summary</button>
      <button id="document-text-tab" type="button" role="tab" aria-controls="document-content-panel" tabIndex={tab === 'text' ? 0 : -1} aria-selected={tab === 'text'} onClick={() => setTab('text')}>Extracted text</button>
    </div>
    <section id="document-content-panel" tabIndex={0} className={styles.content} role="tabpanel" aria-labelledby={tab === 'summary' ? 'document-summary-tab' : 'document-text-tab'}>{typeof text === 'string' && text.trim() ? text : tab === 'summary' ? 'Summary is not available.' : 'Extracted text is not available.'}</section>
    <dl>{['status', 'media_type', 'publisher', 'published_at', 'created_at'].filter((key) => documentItem[key] != null).map((key) => <div key={key}><dt>{key.replaceAll('_', ' ')}</dt><dd>{String(documentItem[key])}</dd></div>)}</dl>
  </>;
}