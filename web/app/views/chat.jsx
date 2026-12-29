'use client';

import { useEffect, useRef, useState } from 'react';
import { ArrowUp, CircleStop, FileText, Plus } from 'lucide-react';
import MarkdownAnswer from '../components/common/markdown-answer';
import ChatGraph from '../components/common/chat-graph';
import ChatSources from '../components/common/chat-sources';
import AnswerEvaluation from '../components/common/answer-evaluation';
import './chat.module.css';

export default function ChatView({ api, online, initialConversationId, onNew }) {
  const [question, setQuestion] = useState('');
  const [messages, setMessages] = useState([]);
  const [conversationId, setConversationId] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [progress, setProgress] = useState([]);
  const activeController = useRef(null);

  useEffect(() => {
    if (!initialConversationId || !online) { setBusy(false); return; }
    const controller = new AbortController();
    setBusy(true);
    fetch(`${api}/api/conversations/${encodeURIComponent(initialConversationId)}`, { signal: controller.signal })
      .then((response) => { if (!response.ok) throw new Error(`Request failed (${response.status}).`); return response.json(); })
      .then((data) => {
        const turns = [];
        for (const message of data.messages || []) {
          if (message.role === 'user') turns.push({ question: message.content, answer: '', sources: [], metadata: null, traces: [], streaming: false });
          else if (message.role === 'assistant' && turns.length) {
            turns[turns.length - 1].answer = message.content.replace(/^\[Mock\]\s*/, '');
            turns[turns.length - 1].sources = Array.isArray(message.metadata?.sources) ? message.metadata.sources : [];
            turns[turns.length - 1].metadata = message.metadata || null;
            turns[turns.length - 1].messageId = message.id;
            turns[turns.length - 1].verification = message.metadata?.verification || null;
            turns[turns.length - 1].answerMode = message.metadata?.answer_mode
              || (message.content.startsWith('[Mock]') ? 'demo' : 'llm');
          }
        }
        for (const turn of turns) {
          turn.traces = (data.agent_traces || []).filter((trace) => trace.request_id === turn.metadata?.request_id);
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
    setProgress([]);
    const controller = new AbortController();
    activeController.current = controller;
    const turnIndex = messages.length;
    setMessages((previous) => [...previous, { question: text, answer: '', sources: [], plan: [], findings: [],
      challenges: [], verification: null, subgraph: null, timeline: null, traces: [], streaming: true }]);
    try {
      const response = await fetch(`${api}/api/query/stream`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ question: text, ...(conversationId ? { conversation_id: conversationId } : {}), mode: 'agentic' }),
        signal: controller.signal,
      });
      if (!response.ok) {
        const result = await response.json().catch(() => ({}));
        throw new Error(result.detail || `Request failed (${response.status}).`);
      }
      if (!response.body) throw new Error('Streaming is not available in this browser.');
      await readSse(response.body, (name, data) => {
        if (name === 'meta') {
          if (data.conversation_id) setConversationId(data.conversation_id);
          updateTurn(turnIndex, (turn) => ({ ...turn, standalone: data.standalone, assumptions: data.assumptions || [], route: data.route }));
        } else if (name === 'progress') {
          setProgress((previous) => upsertProgress(previous, data));
        } else if (name === 'plan') {
          updateTurn(turnIndex, (turn) => ({ ...turn, plan: data.tasks || [] }));
        } else if (name === 'finding') {
          updateTurn(turnIndex, (turn) => ({ ...turn, findings: [...(turn.findings || []), data] }));
        } else if (name === 'challenge') {
          updateTurn(turnIndex, (turn) => ({ ...turn, challenges: [...(turn.challenges || []), data] }));
        } else if (name === 'sources') {
          updateTurn(turnIndex, (turn) => ({ ...turn, sources: data || [] }));
        } else if (name === 'token') {
          updateTurn(turnIndex, (turn) => ({ ...turn, answer: turn.answer + (data.text || '') }));
        } else if (name === 'verification') {
          updateTurn(turnIndex, (turn) => ({ ...turn, verification: data }));
        } else if (name === 'subgraph') {
          updateTurn(turnIndex, (turn) => ({ ...turn, subgraph: data }));
        } else if (name === 'timeline') {
          updateTurn(turnIndex, (turn) => ({ ...turn, timeline: data }));
        } else if (name === 'done') {
          if (data.conversation_id) setConversationId(data.conversation_id);
          updateTurn(turnIndex, (turn) => ({ ...turn, answer: data.answer || turn.answer,
            sources: data.sources || turn.sources, plan: data.plan || turn.plan,
            verification: data.verification || turn.verification, subgraph: data.subgraph || turn.subgraph,
            timeline: data.timeline || turn.timeline, traces: data.agent_traces || [], answerMode: data.answer_mode || 'llm',
            metadata: data, streaming: false }));
        } else if (name === 'error') {
          setError(data.message || 'The question could not be completed.');
        }
      });
      setQuestion('');
    } catch (failure) {
      if (failure.name !== 'AbortError') setError(failure.message || 'The question could not be sent.');
      updateTurn(turnIndex, (turn) => ({ ...turn, streaming: false }));
    } finally {
      activeController.current = null;
      setBusy(false);
    }
  }

  function updateTurn(index, update) {
    setMessages((previous) => previous.map((turn, turnIndex) => turnIndex === index ? update(turn) : turn));
  }

  function stop() {
    activeController.current?.abort();
    setBusy(false);
  }

  return <section className="panel chat-panel">
    <div className="panel-heading"><div><div className="eyebrow muted">RESEARCH ASSISTANT</div><h2>Conversation</h2></div><button className="text-button" onClick={() => { setMessages([]); setConversationId(null); setQuestion(''); setError(''); onNew(); }} disabled={busy}><Plus size={15} /> New conversation</button></div>
    <div className="chat-messages" aria-live="polite">{messages.length === 0 ? <div className="chat-empty"><div className="empty-icon"><FileText size={19} /></div><strong>Start with a question</strong><p>Answers and supporting sources will appear here.</p></div> : messages.map((message, index) => <article className="chat-turn" key={`${index}-${message.question}`}><div className="chat-question"><span>YOU</span><p>{message.question}</p></div><div className="chat-answer"><span>ASSISTANT {message.route && <b className="chat-route">{message.route}</b>}</span>{message.standalone && message.standalone !== message.question && <p className="chat-interpreted">Interpreted as: {message.standalone}</p>}{message.assumptions?.map((assumption) => <p className="chat-interpreted" key={assumption}>{assumption}</p>)}{message.answerMode === 'demo' && <p className="chat-answer-notice">Demo response · the configured provider is Mock</p>}{message.answerMode === 'fallback' && <p className="chat-answer-notice" role="status">Fallback response · the model answer could not be completed</p>}<MarkdownAnswer content={message.answer} sources={message.sources} /><ChatGraph graph={message.subgraph} />{message.streaming && progress.length > 0 && <ol className="chat-progress" aria-label="Research progress">{progress.map((item, itemIndex) => <li key={`${item.node}-${itemIndex}`} className={`chat-progress-${item.status}`}><span>{item.node.replaceAll('_', ' ')}</span><small>{item.status}{item.elapsed_ms ? ` · ${item.elapsed_ms} ms` : ''}</small></li>)}</ol>}{message.plan?.length > 0 && <details className="chat-plan"><summary>Research plan ({message.plan.length})</summary>{message.plan.map((task) => <div className="chat-task" key={task.id}><strong>{task.id} · {task.agent} · {task.kind}</strong><p>{task.question}</p>{task.checklist?.map((item) => <small key={item.id}>{item.met ? '✓' : '○'} {item.text}</small>)}</div>)}</details>}{message.challenges?.map((challenge, challengeIndex) => <p className="chat-challenge" key={`${challenge.claim_id}-${challengeIndex}`}>Review: {challenge.verdict.replaceAll('_', ' ')} · {challenge.note}</p>)}{message.verification && <small className="chat-verification">Evidence check: {Math.round(message.verification.faithfulness * 100)}% supported</small>}{message.timeline?.events?.length > 0 && <div className="chat-timeline"><strong>Timeline</strong>{message.timeline.events.map((event) => <div key={`${event.date}-${event.what}`}><time>{event.date}</time><span>{event.what}</span></div>)}</div>}{message.subgraph?.edges?.length > 0 && <details className="chat-paths"><summary>Relationship details ({message.subgraph.edges.length})</summary>{message.subgraph.edges.map((edge, edgeIndex) => <div key={`${edge.source}-${edge.target}-${edge.type}-${edgeIndex}`}>{edge.source_name} —{edge.type}→ {edge.target_name}{edge.on_path ? ' · path' : ''}</div>)}</details>}{message.sources.length > 0 && <ChatSources sources={message.sources} />}{message.traces?.length > 0 && <details className="chat-traces"><summary>Agent observability ({message.traces.length} steps)</summary>{message.traces.map((trace) => <details className="chat-trace" key={`${trace.sequence}-${trace.node}`}><summary><span>{trace.node.replaceAll('_', ' ')}</span><small>{trace.status}{trace.elapsed_ms != null ? ` · ${trace.elapsed_ms} ms` : ''}{trace.error_code ? ` · ${trace.error_code}` : ''}</small></summary><div className="chat-trace-payload"><strong>Input</strong><pre>{JSON.stringify(trace.input, null, 2)}</pre><strong>Output</strong><pre>{trace.output == null ? 'No output recorded' : JSON.stringify(trace.output, null, 2)}</pre></div></details>)}</details>}
    {!message.streaming && (message.messageId || message.metadata?.message_id) && <AnswerEvaluation key={message.messageId || message.metadata.message_id} api={api} messageId={message.messageId || message.metadata.message_id} initialEvaluation={message.metadata?.evaluation} online={online} />}
    </div></article>)}{busy && <p className="chat-waiting">Researching the archive...</p>}</div>
    {error && <div className="chat-error" role="alert">{error}</div>}
    <form className="chat-form" onSubmit={submit}><label htmlFor="chat-question" className="sr-only">Question</label><textarea id="chat-question" placeholder={online ? 'Ask about your documents...' : 'Connect the API to ask a question'} value={question} onChange={(event) => setQuestion(event.target.value)} maxLength={1000} disabled={!online || busy} rows={2} />{busy ? <button className="send-button" type="button" title="Stop response" aria-label="Stop response" onClick={stop}><CircleStop size={18} /></button> : <button className="send-button" type="submit" title="Send question" aria-label="Send question" disabled={!online || !question.trim()}><ArrowUp size={18} /></button>}</form>
  </section>;
}

async function readSse(stream, onEvent) {
  const reader = stream.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true }).replaceAll('\r\n', '\n');
    let boundary;
    while ((boundary = buffer.indexOf('\n\n')) >= 0) {
      const block = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);
      let name = 'message';
      const data = [];
      for (const line of block.split('\n')) {
        if (line.startsWith('event:')) name = line.slice(6).trim();
        else if (line.startsWith('data:')) data.push(line.slice(5).trimStart());
      }
      if (data.length) {
        try { onEvent(name, JSON.parse(data.join('\n'))); } catch { /* Ignore malformed SSE data. */ }
      }
    }
  }
}

function upsertProgress(items, update) {
  const index = items.findIndex((item) => item.node === update.node && item.task_id === update.task_id);
  if (index < 0) return [...items, update];
  return items.map((item, itemIndex) => itemIndex === index ? { ...item, ...update } : item);
}