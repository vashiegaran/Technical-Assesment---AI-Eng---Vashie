'use client';

import { useEffect, useState } from 'react';
import { ExternalLink, RefreshCw, TriangleAlert } from 'lucide-react';

const api = process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000';
const reasons = {
  no_candidates: 'No Wikidata candidates were found.',
  disambiguation_only: 'Only disambiguation candidates were found.',
  low_score: 'No candidate reached the matching threshold.',
  ambiguous: 'The best candidates were too close to distinguish.',
  already_linked: 'The selected Wikidata item is already linked to another entity.',
  processing_error: 'Matching could not be completed.',
  incompatible_type: 'All candidates have an incompatible type.',
};

function safeSource(value, ...hostnames) {
  try {
    const url = new URL(value);
    return url.protocol === 'https:' && hostnames.includes(url.hostname) && !url.username && !url.password && !url.port ? url.href : null;
  } catch {
    return null;
  }
}

function plainText(value) {
  return String(value || '').replace(/<[^>]*>/g, ' ').replace(/&(?:amp|#38);/gi, '&').replace(/\s+/g, ' ').trim();
}

function MatchCandidates({ outcome }) {
  if (!outcome?.candidates?.length) return null;
  return <details><summary>Matching candidates</summary><ul>{outcome.candidates.map((candidate) => <li key={candidate.id}>{candidate.label} ({candidate.id}): {candidate.score.toFixed(2)}{candidate.rerank_score != null ? ` - reranker: ${candidate.rerank_score.toFixed(2)}` : ''}{candidate.type_status ? ` - type: ${candidate.type_status}` : ''}{candidate.description ? ` - ${candidate.description}` : ''}</li>)}</ul></details>;
}

export default function WikimediaDetails({ entity }) {
  const [status, setStatus] = useState(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setStatus(null);
    setError('');
    fetch(`${api}/api/graph/entities/${encodeURIComponent(entity.id)}/wikidata-status`, { signal: controller.signal })
      .then((response) => { if (!response.ok) throw new Error('Wikidata status is unavailable.'); return response.json(); })
      .then(setStatus)
      .catch((failure) => { if (failure.name !== 'AbortError') setError(failure.message); });
    return () => controller.abort();
  }, [entity.id, revision]);

  async function retry() {
    setBusy(true);
    setError('');
    try {
      const response = await fetch(`${api}/api/graph/entities/${encodeURIComponent(entity.id)}/wikidata-retry`, { method: 'POST' });
      if (!response.ok) throw new Error('Could not queue Wikidata retry.');
      setRevision((value) => value + 1);
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy(false);
    }
  }

  const details = entity.wikimedia && typeof entity.wikimedia === 'object' ? entity.wikimedia : null;
  if (!details) return <section className="wikimedia-details" aria-label="Wikimedia information">
    <div className="wikimedia-heading"><h3>Wikimedia</h3><span>External knowledge</span></div>
    {error && <p role="alert">{error}</p>}
    {!status && !error && <p role="status">Checking Wikidata status...</p>}
    {status?.state === 'linked' && <p>Linked to <a href={`https://www.wikidata.org/wiki/${encodeURIComponent(status.wikidata_id)}`} target="_blank" rel="noopener noreferrer">{status.wikidata_id}</a>. Refresh the graph to view details.</p>}
    {status?.state === 'queued' && <p role="status">{status.worker?.enabled === false ? 'Wikidata enrichment is disabled.' : status.worker?.running ? 'Queued for Wikidata enrichment.' : 'Wikidata worker is not running.'}</p>}
    {status?.state === 'queued' && status.worker?.error && <p role="alert">Wikidata worker: {status.worker.error}</p>}
    {status?.state === 'unmatched' && <>
      <p className="wikimedia-warning" role="status"><TriangleAlert size={14} /> {reasons[status.outcome?.reason] || 'No match was recorded; the previous attempt did not save a reason.'}</p>
      <MatchCandidates outcome={status.outcome} />
      <button type="button" className="outline-button" disabled={busy} onClick={retry}><RefreshCw size={14} /> {busy ? 'Queuing...' : 'Retry Wikidata'}</button>
    </>}
    {status?.state === 'queued' && <button type="button" className="outline-button" onClick={() => setRevision((value) => value + 1)}><RefreshCw size={14} /> Refresh status</button>}
  </section>;
  const wikipedia = safeSource(details?.wikipedia_url, 'en.wikipedia.org');
  const wikidata = safeSource(details?.wikidata_url, 'www.wikidata.org');
  const image = safeSource(details?.image_url, 'upload.wikimedia.org', 'thumb.wikimedia.org');
  const imageSource = safeSource(details?.image_source, 'commons.wikimedia.org');
  return <section className="wikimedia-details" aria-label="Wikimedia information">
    <div className="wikimedia-heading"><h3>Wikimedia</h3><span>External knowledge</span></div>
    <MatchCandidates outcome={status?.outcome} />
    {image && <figure className="wikimedia-figure">
      <img className="wikimedia-image" src={image} alt={entity.name || ''} referrerPolicy="no-referrer" />
      {imageSource && <figcaption><a href={imageSource} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer">{[plainText(details.image_artist), plainText(details.image_license)].filter(Boolean).join(' · ')} / Commons <ExternalLink size={12} /></a></figcaption>}
    </figure>}
    {details?.wikidata_description && <p className="wikimedia-description">{details.wikidata_description}</p>}
    {(wikidata || wikipedia) && <div className="wikimedia-links">{wikidata && <a href={wikidata} target="_blank" rel="noopener noreferrer">Wikidata <ExternalLink size={12} /></a>}{wikipedia && <a href={wikipedia} target="_blank" rel="noopener noreferrer">Wikipedia <ExternalLink size={12} /></a>}</div>}
    {details?.wikipedia_summary && <div className="wikimedia-summary"><h4>Overview</h4><p>{details.wikipedia_summary}</p></div>}
  </section>;
}