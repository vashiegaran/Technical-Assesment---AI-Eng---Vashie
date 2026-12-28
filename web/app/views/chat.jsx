'use client';

import { useEffect, useState } from 'react';
import { ArrowUp, FileText, Plus } from 'lucide-react';

function safeUrl(value) {
  try {
    const url = new URL(value);
    return ['http:', 'https:'].includes(url.protocol) ? url.href : null;
  } catch {
    return null;
  }
}

export default function ChatView({ api, online, initialConversationId, onNew }) {
  const [question, setQuestion] = useState('');
  const [messages, setMessages] = useState([]);
  const [conversationId, setConversationId] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!initialConversationId || !online) { setBusy(false); return; }
    const controller = new AbortController();
    setBusy(true);
    fetch(`${api}/api/conversations/${encodeURIComponent(initialConversationId)}`, { signal: controller.signal })
      .then((response) => { if (!response.ok) throw new Error(`Request failed (${response.status}).`); return response.json(); })
      .then((data) => {
        const turns = [];
        for (const message of data.messages || []) {
          if (message.role === 'user') turns.push({ question: message.content, answer: '', sources: [] });
          else if (message.role === 'assistant' && turns.length) {
            turns[turns.length - 1].answer = message.content;
            turns[turns.length - 1].sources = Array.isArray(message.metadata?.sources) ? message.metadata.sources : [];
          }
        }
        setMessages(turns);
        setConversationId(initialConversationId);
        setError('');
      })
      .catch((failure) => { if (failure.name !== 'AbortError') setError(failure.message || 'Conversation could not be loaded.'); })
      .finally(() => { if (!controller.signal.aborted) setBusy(false); });
    return () => controller.abort();
  }, [api, initialConversationId, online]);

  async function submit(event) {
    event.preventDefault();
    const text = question.trim();
    if (!text || !online || busy) return;
    setError('');
    setBusy(true);
    try {
      const response = await fetch(`${api}/api/query`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ question: text, ...(conversationId ? { conversation_id: conversationId } : {}), mode: 'agentic' }),
      });
      if (!response.ok) throw new Error(`Request failed (${response.status}).`);
      const result = await response.json();
      if (typeof result.answer !== 'string') throw new Error('The response did not contain an answer.');
      setMessages((previous) => [...previous, { question: text, answer: result.answer, sources: Array.isArray(result.sources) ? result.sources : [] }]);
      setConversationId(result.conversation_id || null);
      setQuestion('');
    } catch (failure) {
      setError(failure.message || 'The question could not be sent.');
    } finally {
      setBusy(false);
    }
  }

  return <section className="panel chat-panel">
    <div className="panel-heading"><div><div className="eyebrow muted">RESEARCH ASSISTANT</div><h2>Conversation</h2></div><button className="text-button" onClick={() => { setMessages([]); setConversationId(null); setQuestion(''); setError(''); onNew(); }} disabled={busy}><Plus size={15} /> New conversation</button></div>
    <div className="chat-messages" aria-live="polite">{messages.length === 0 ? <div className="chat-empty"><div className="empty-icon"><FileText size={19} /></div><strong>Start with a question</strong><p>Answers and supporting sources will appear here.</p></div> : messages.map((message, index) => <article className="chat-turn" key={`${index}-${message.question}`}><div className="chat-question"><span>YOU</span><p>{message.question}</p></div><div className="chat-answer"><span>ASSISTANT</span><p>{message.answer}</p>{message.sources.length > 0 && <div className="source-list"><strong>Sources</strong>{message.sources.map((source, sourceIndex) => { const url = safeUrl(source.url); return <div className="source-item" key={`${source.n || sourceIndex}-${source.title || ''}`}><span className="source-number">{source.n || sourceIndex + 1}</span><div>{url ? <a href={url} target="_blank" rel="noopener noreferrer">{source.title || 'Source'}</a> : <strong>{source.title || 'Source'}</strong>}{source.publisher && <small>{source.publisher}</small>}{source.snippet && <p>{source.snippet}</p>}</div></div>; })}</div>}</div></article>)}{busy && <p className="chat-waiting">Preparing answer...</p>}</div>
    {error && <div className="chat-error" role="alert">{error}</div>}
    <form className="chat-form" onSubmit={submit}><label htmlFor="chat-question" className="sr-only">Question</label><textarea id="chat-question" placeholder={online ? 'Ask about your documents...' : 'Connect the API to ask a question'} value={question} onChange={(event) => setQuestion(event.target.value)} maxLength={1000} disabled={!online || busy} rows={2} /><button className="send-button" type="submit" title="Send question" aria-label="Send question" disabled={!online || busy || !question.trim()}><ArrowUp size={18} /></button></form>
  </section>;
}