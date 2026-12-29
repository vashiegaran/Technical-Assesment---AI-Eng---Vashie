'use client';

import { useEffect, useState } from 'react';
import { ArrowUpRight, BarChart3, RefreshCw } from 'lucide-react';
import styles from './evaluation.module.css';

function format(value, digits = 2) {
  return typeof value === 'number' ? value.toFixed(digits) : '\u2014';
}

function Metric({ label, value, detail }) {
  return <div className={styles.metric}><span>{label}</span><strong>{value}</strong><small>{detail}</small></div>;
}

export default function EvaluationView({ api, online }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState('');
  const [reload, setReload] = useState(0);

  useEffect(() => {
    if (!online) { setData(null); return; }
    const controller = new AbortController();
    fetch(`${api}/api/evaluations?database_limit=100`, { signal: controller.signal })
      .then((response) => { if (!response.ok) throw new Error(`Request failed (${response.status}).`); return response.json(); })
      .then((result) => { setData(result); setError(''); })
      .catch((failure) => { if (failure.name !== 'AbortError') setError(failure.message); });
    return () => controller.abort();
  }, [api, online, reload]);

  return <section className={styles.workspace}>
    <div className={styles.heading}>
      <div><div className="eyebrow muted">ANSWER QUALITY</div><h2>Evaluation metrics</h2><p>Aggregate scores from answers evaluated in Chat.</p></div>
      <button className="outline-button" onClick={() => setReload((value) => value + 1)} disabled={!online}><RefreshCw size={15} />Refresh</button>
    </div>
    {error ? <div className="view-message" role="alert">{error}</div> : !online ? <div className="view-message">Evaluation metrics are unavailable while the API is disconnected.</div> : data === null ? <div className="view-message">Loading evaluation metrics...</div> : <>
      <div className={styles.metrics}>
        <Metric label="Evaluated answers" value={data.total ?? 0} detail="Stored evaluations" />
        <Metric label="Relevance" value={`${format(data.averages?.relevance, 1)} / 5`} detail="Model-judged average" />
        <Metric label="Completeness" value={`${format(data.averages?.completeness, 1)} / 5`} detail="Model-judged average" />
        <Metric label="Answer similarity" value={format(data.averages?.answer_similarity)} detail="Question-answer embedding similarity" />
      </div>
      <div className={styles.secondaryMetrics}>
        <span><BarChart3 size={15} /> Mean source relevance <strong>{format(data.averages?.context_relevance)}</strong></span>
        <span>Scores are estimates, not correctness or confidence percentages.</span>
      </div>
      <section className={`panel ${styles.results}`}>
        <div className="panel-heading"><div><div className="eyebrow muted">LATEST RESULTS</div><h2>Evaluated answers</h2></div><span className="subtle">{data.total ?? 0} total</span></div>
        {!data.items?.length ? <div className="view-message">No evaluated answers yet. Evaluate an answer from Chat to start building this report.</div> : <div className={styles.list}>{data.items.map((item) => <article className={styles.row} key={item.message_id}>
          <div className={styles.question}><strong>{item.question || 'Question unavailable'}</strong><p>{item.answer || 'Answer unavailable'}</p><small>{item.evaluated_at ? new Date(item.evaluated_at).toLocaleString() : 'Evaluation date unavailable'}{item.judge_model ? ` · ${item.judge_model}` : ''}</small></div>
          <div className={styles.scores}>
            <span>Relevance <strong>{item.relevance == null ? '\u2014' : `${item.relevance}/5`}</strong></span>
            <span>Completeness <strong>{item.completeness == null ? '\u2014' : `${item.completeness}/5`}</strong></span>
            <span>Similarity <strong>{format(item.answer_similarity)}</strong></span>
            <span>Sources <strong>{item.source_count ?? 0}</strong></span>
          </div>
          {item.conversation_id && <a className={styles.open} href={`/chat?c=${encodeURIComponent(item.conversation_id)}`} aria-label="Open conversation"><ArrowUpRight size={16} /></a>}
        </article>)}</div>}
      </section>
    </>}
  </section>;
}