'use client';

import { useEffect, useState } from 'react';

const fields = [
  { key: 'llm_model', label: 'Primary model' },
  { key: 'llm_model_fast', label: 'Fast model' },
  { key: 'top_k', label: 'Search results', type: 'number', min: 1 },
  { key: 'graph_hops', label: 'Graph hops', type: 'number', min: 1, max: 3 },
];

export default function SettingsView({ api, online }) {
  const [data, setData] = useState(null);
  const [values, setValues] = useState({});
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!online) { setData(null); return; }
    const controller = new AbortController();
    fetch(`${api}/api/settings`, { signal: controller.signal })
      .then((response) => { if (!response.ok) throw new Error(`Request failed (${response.status}).`); return response.json(); })
      .then((result) => { setData(result); setValues(result.values || {}); setNotice(''); })
      .catch((error) => { if (error.name !== 'AbortError') setNotice(error.message); });
    return () => controller.abort();
  }, [api, online]);

  async function save(event) {
    event.preventDefault();
    setBusy(true);
    setNotice('');
    try {
      const response = await fetch(`${api}/api/settings`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(values) });
      if (!response.ok) throw new Error(`Settings could not be saved (${response.status}).`);
      setNotice('Settings saved.');
    } catch (error) { setNotice(error.message); }
    finally { setBusy(false); }
  }

  return <section className="panel settings-panel"><div className="panel-heading"><div><div className="eyebrow muted">CONFIGURATION</div><h2>Model and retrieval</h2></div></div>{!online ? <div className="view-message">Settings are unavailable while the API is disconnected.</div> : !data ? <div className="view-message" role="status">{notice || 'Loading settings...'}</div> : <form className="settings-form" onSubmit={save}><label>Provider<select value={values.llm_provider || ''} onChange={(event) => setValues({ ...values, llm_provider: event.target.value })}>{Object.entries(data.available_providers || {}).map(([provider, available]) => <option key={provider} value={provider} disabled={!available}>{provider}{available ? '' : ' (unavailable)'}</option>)}</select></label>{fields.map((field) => <label key={field.key}>{field.label}<input type={field.type || 'text'} min={field.min} max={field.max} value={values[field.key] ?? ''} onChange={(event) => setValues({ ...values, [field.key]: event.target.value })} /></label>)}{['use_wikidata', 'use_reranker'].map((key) => <label className="setting-check" key={key}><input type="checkbox" checked={values[key] === true || values[key] === 'true'} onChange={(event) => setValues({ ...values, [key]: String(event.target.checked) })} />{key === 'use_wikidata' ? 'Use Wikidata' : 'Use reranker'}</label>)}<div className="settings-actions"><button className="upload-button" type="submit" disabled={busy}>{busy ? 'Saving...' : 'Save settings'}</button>{notice && <span role="status">{notice}</span>}</div></form>}</section>;
}