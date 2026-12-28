'use client';

function safeUrl(value) {
  try {
    const url = new URL(value);
    return ['http:', 'https:'].includes(url.protocol) ? url.href : null;
  } catch {
    return null;
  }
}

export default function ChatSources({ sources = [] }) {
  const groups = new Map();
  for (const source of sources) {
    const key = `${source.url || ''}\u0000${source.title || ''}\u0000${source.publisher || ''}`;
    if (!groups.has(key)) groups.set(key, { title: source.title || 'Source', items: [] });
    groups.get(key).items.push(source);
  }

  return <div className="source-list">
    <strong>Sources ({sources.length})</strong>
    {[...groups.entries()].map(([key, group]) => {
      const url = safeUrl(group.items[0]?.url);
      return <section className="source-article" key={key}>
        <h4>{url ? <a href={url} target="_blank" rel="noreferrer">{group.title}</a> : group.title}</h4>
        {group.items.map((source, index) => <div className="source-item" id={`chat-source-${source.n}`} key={`${source.key}-${index}`}>
          <span className="source-number">{source.n || index + 1}</span>
          <div className="source-copy">
            <small>{source.publisher || source.type}{source.published_at ? ` · ${source.published_at}` : ''}</small>
            {source.snippet && <p>{source.snippet}</p>}
          </div>
        </div>)}
      </section>;
    })}
  </div>;
}
