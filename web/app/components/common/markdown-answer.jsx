'use client';

import { Fragment } from 'react';

const INLINE_PATTERN = /(\*\*[^*]+\*\*|\*[^*]+\*|`[^`]+`|\[(\d+)\]|\[([^\]]+)\]\((https?:\/\/[^\s)]+)\))/g;

export function renderInlineMarkdown(text, sources = []) {
  const parts = [];
  let cursor = 0;
  let match;
  INLINE_PATTERN.lastIndex = 0;
  while ((match = INLINE_PATTERN.exec(text))) {
    if (match.index > cursor) parts.push(text.slice(cursor, match.index));
    const token = match[0];
    if (match[2]) {
      const number = Number(match[2]);
      const source = sources.find((item) => item.n === number);
      parts.push(source
        ? <a className="chat-citation" href={`#chat-source-${number}`} key={`${match.index}-${number}`}>[{number}]</a>
        : <sup key={`${match.index}-${number}`}>[{number}]</sup>);
    } else if (match[3]) {
      let safe = false;
      try { safe = ['http:', 'https:'].includes(new URL(match[4]).protocol); } catch { safe = false; }
      parts.push(safe
        ? <a href={match[4]} target="_blank" rel="noreferrer" key={match.index}>{match[3]}</a>
        : match[3]);
    } else if (token.startsWith('**')) {
      parts.push(<strong key={match.index}>{token.slice(2, -2)}</strong>);
    } else if (token.startsWith('*')) {
      parts.push(<em key={match.index}>{token.slice(1, -1)}</em>);
    } else {
      parts.push(<code key={match.index}>{token.slice(1, -1)}</code>);
    }
    cursor = INLINE_PATTERN.lastIndex;
  }
  if (cursor < text.length) parts.push(text.slice(cursor));
  return parts.map((part, index) => <Fragment key={typeof part === 'string' ? `text-${index}` : part.key || `node-${index}`}>{part}</Fragment>);
}

function tableCells(line) {
  return line.trim().replace(/^\||\|$/g, '').split('|').map((cell) => cell.trim());
}

function isTableDivider(line) {
  const cells = tableCells(line);
  return cells.length > 0 && cells.every((cell) => /^:?-{3,}:?$/.test(cell));
}

export default function MarkdownAnswer({ content, sources = [] }) {
  const lines = String(content || '').replaceAll('\r\n', '\n').split('\n');
  const blocks = [];
  let index = 0;
  while (index < lines.length) {
    const line = lines[index].trim();
    if (!line) { index += 1; continue; }
    const heading = /^(#{1,3})\s+(.+)$/.exec(line);
    if (heading) {
      const Tag = `h${heading[1].length + 1}`;
      blocks.push(<Tag key={`heading-${index}`}>{renderInlineMarkdown(heading[2], sources)}</Tag>);
      index += 1;
      continue;
    }
    if (line.startsWith('|') && index + 1 < lines.length && isTableDivider(lines[index + 1])) {
      const headers = tableCells(line);
      index += 2;
      const rows = [];
      while (index < lines.length && lines[index].trim().startsWith('|')) {
        rows.push(tableCells(lines[index]));
        index += 1;
      }
      blocks.push(<div className="chat-markdown-table-wrap" key={`table-${index}`}><table><thead><tr>{headers.map((cell, cellIndex) => <th key={cellIndex}>{renderInlineMarkdown(cell, sources)}</th>)}</tr></thead><tbody>{rows.map((row, rowIndex) => <tr key={rowIndex}>{headers.map((_cell, cellIndex) => <td key={cellIndex}>{renderInlineMarkdown(row[cellIndex] || '', sources)}</td>)}</tr>)}</tbody></table></div>);
      continue;
    }
    const listMatch = /^\s*([-*+]\s+|\d+[.)]\s+)/.exec(lines[index]);
    if (listMatch) {
      const ordered = /^\d/.test(listMatch[1]);
      const items = [];
      while (index < lines.length && /^\s*([-*+]\s+|\d+[.)]\s+)/.test(lines[index])) {
        items.push(lines[index].replace(/^\s*([-*+]\s+|\d+[.)]\s+)/, '').trim());
        index += 1;
      }
      const Tag = ordered ? 'ol' : 'ul';
      blocks.push(<Tag key={`list-${index}`}>{items.map((item, itemIndex) => <li key={itemIndex}>{renderInlineMarkdown(item, sources)}</li>)}</Tag>);
      continue;
    }
    if (line.startsWith('>')) {
      const quote = [];
      while (index < lines.length && lines[index].trim().startsWith('>')) {
        quote.push(lines[index].trim().replace(/^>\s?/, ''));
        index += 1;
      }
      blocks.push(<blockquote key={`quote-${index}`}>{renderInlineMarkdown(quote.join(' '), sources)}</blockquote>);
      continue;
    }
    const paragraph = [line];
    index += 1;
    while (index < lines.length && lines[index].trim() && !/^(#{1,3})\s/.test(lines[index].trim())
      && !/^\s*([-*+]\s+|\d+[.)]\s+)/.test(lines[index]) && !lines[index].trim().startsWith('|')
      && !lines[index].trim().startsWith('>')) {
      paragraph.push(lines[index].trim());
      index += 1;
    }
    blocks.push(<p key={`paragraph-${index}`}>{renderInlineMarkdown(paragraph.join(' '), sources)}</p>);
  }
  return <div className="chat-markdown">{blocks}</div>;
}
