'use client';

import { useEffect, useState } from 'react';

export async function requestEntitySummary(api, id, signal, fetcher = fetch) {
  const response = await fetcher(`${api}/api/graph/entities/${encodeURIComponent(id)}/summary`, { signal });
  if (!response.ok) throw new Error(response.status === 404 ? 'Entity summary is unavailable.' : `Unable to load entity summary (HTTP ${response.status}).`);
  return response.json();
}

export default function EntitySummary({ api, id }) {
  const [result, setResult] = useState(null);
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setResult(null);
    requestEntitySummary(api, id, controller.signal)
      .then((data) => { if (!controller.signal.aborted) setResult({ api, id, data }); })
      .catch((error) => { if (!controller.signal.aborted) setResult({ api, id, error: error.message || 'Unable to load entity summary.' }); });
    return () => controller.abort();
  }, [api, id, revision]);

  const current = result?.api === api && result?.id === id ? result : null;
  const data = current?.data;
  const mentions = Array.isArray(data?.mentions) ? data.mentions : [];
  const relationships = Array.isArray(data?.relationships) ? data.relationships : [];

  return <section aria-label="Entity summary">
    <dl><div><dt>Entity summary</dt><dd>
      {!current ? <span role="status">Loading entity summary...</span> : current.error ? <><span role="alert">{current.error}</span> <button className="outline-button" type="button" onClick={() => setRevision((value) => value + 1)}>Retry</button></> : typeof data?.summary === 'string' && data.summary.trim() ? data.summary : 'Entity summary is unavailable.'}
    </dd></div></dl>
    {data && <dl>
      <div><dt>Description provenance</dt><dd>Unattributed</dd></div>
      <div><dt>Selected mention sources</dt><dd>{mentions.length ? <ul>{mentions.map((mention, index) => <li key={`${mention.article_id}-${mention.chunk_id}-${index}`}>Article: {mention.article_id ?? 'Unavailable'}; chunk: {mention.chunk_id ?? 'Unavailable'}</li>)}</ul> : 'No mention sources available.'}</dd></div>
      <div><dt>Recorded relationships and sources</dt><dd>{relationships.length ? <ul>{relationships.map((relationship, index) => <li key={`${relationship.id}-${index}`}>{relationship.source_id} / {relationship.type} / {relationship.target_id}; source: {relationship.source ?? 'Unknown'}; article: {relationship.article_id ?? 'Unavailable'}; chunk: {relationship.chunk_id ?? 'Unavailable'}</li>)}</ul> : 'No recorded relationships available.'}</dd></div>
    </dl>}
  </section>;
}