'use client';

import { useState } from 'react';
import { ClipboardCheck } from 'lucide-react';

export async function requestEvaluation(api, messageId, fetcher = fetch) {
  const response = await fetcher(`${api}/api/messages/${encodeURIComponent(messageId)}/evaluation`, { method: 'POST' });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.detail || 'Evaluation could not be completed.');
  return body;
}

export default function AnswerEvaluation({ api, messageId, initialEvaluation, online }) {
  const [evaluation, setEvaluation] = useState(initialEvaluation || null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function evaluate() {
    setBusy(true);
    setError('');
    try {
      setEvaluation(await requestEvaluation(api, messageId));
    } catch (failure) {
      setError(failure.message || 'Evaluation could not be completed.');
    } finally {
      setBusy(false);
    }
  }

  return <section className="answer-evaluation" aria-label="Answer evaluation">
    <button className="outline-button" type="button" onClick={evaluate} disabled={busy || !online}>
      <ClipboardCheck size={14} /> {busy ? 'Evaluating...' : evaluation ? 'Evaluate again' : 'Evaluate answer'}
    </button>
    <small className="answer-evaluation-notice"> Uses the configured fast model; provider charges may apply.</small>
    {busy && <span role="status"> Evaluating answer...</span>}
    {error && <p role="alert">{error}</p>}
    {evaluation && <div className="answer-evaluation-results">
      {evaluation.judge ? <>
        <p><strong>Relevance {evaluation.judge.relevance.score}/5</strong> {evaluation.judge.relevance.reason}</p>
        <p><strong>Completeness {evaluation.judge.completeness.score}/5</strong> {evaluation.judge.completeness.reason}</p>
        <small>Estimated by {evaluation.judge_model || 'the configured model'} against the available source excerpts.</small>
      </> : <p>LLM judge unavailable in mock mode or without a configured provider.</p>}
      {evaluation.answer_similarity != null && <p>Question-answer similarity: {evaluation.answer_similarity.toFixed(2)}</p>}
      {evaluation.context_relevance_scores?.length > 0 && <p>Source relevance scores: {evaluation.context_relevance_scores.map((score) => score.toFixed(2)).join(', ')}</p>}
      <small>Similarity and judge scores are estimates, not correctness or confidence percentages.</small>
    </div>}
  </section>;
}