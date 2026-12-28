const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { createRequire } = require('node:module');

const filename = path.join(__dirname, '../app/views/timeline.jsx');
const localRequire = createRequire(filename);
const babel = localRequire('next/dist/compiled/babel/bundle.js');
const React = localRequire('react');
const { renderToStaticMarkup } = localRequire('react-dom/server');
const code = babel.core().transformSync(fs.readFileSync(filename, 'utf8'), {
  filename, babelrc: false, configFile: false,
  presets: [[babel.presetReact(), { runtime: 'automatic' }]],
  plugins: [babel.pluginTransformModulesCommonjs()],
}).code;
const moduleResult = { exports: {} };
const css = new Proxy({}, { get: (_, property) => String(property) });
vm.runInNewContext(code, { module: moduleResult, exports: moduleResult.exports, URLSearchParams,
  require: (name) => name.endsWith('.module.css') ? { __esModule: true, default: css } : localRequire(name) });
const { formatEventDate, requestTimeline, TimelineEvent, default: TimelineView } = moduleResult.exports;

test('formats dates without adding precision or shifting time zones', () => {
  assert.equal(formatEventDate('2024', 'year'), '2024');
  assert.equal(formatEventDate('2024-05', 'month'), 'May 2024');
  assert.equal(formatEventDate('2024-05-01', 'day'), 'May 1, 2024');
  assert.equal(formatEventDate('2024-05', 'day'), '2024-05');
  assert.equal(formatEventDate('2024-13', 'month'), '2024-13');
});

test('requests encoded filters and reports HTTP errors', async () => {
  let request;
  const fetcher = async (url, options) => { request = { url, options }; return { ok: true, json: async () => ({ items: [], total: 0 }) }; };
  const signal = {};
  await requestTimeline('/backend', { search: 'AMD & Co', start_date: '2024-01-01', end_date: '' }, 20, signal, fetcher);
  assert.equal(request.url, '/backend/api/events?limit=20&offset=20&search=AMD+%26+Co&start_date=2024-01-01');
  assert.equal(request.options.signal, signal);
  await assert.rejects(requestTimeline('', {}, 0, signal, async () => ({ ok: false, status: 422 })), /HTTP 422/);
});

test('renders participants, partial dates, evidence and truncated excerpts', () => {
  const item = { date: '2024-05', precision: 'month', what: 'A launch', importance: 70, article_count: 1, source_count: 1,
    participants: [{ name: 'AMD' }], participants_truncated: false, sources_truncated: true,
    sources: [{ chunk_id: 'c', article_id: 'a', article_title: 'Report', chunk_position: 0, excerpt: 'Evidence text', excerpt_truncated: true, date_text: 'May 2024', precision: 'month' }] };
  const html = renderToStaticMarkup(React.createElement(TimelineEvent, { item, onOpenDocument() {} }));
  assert.match(html, /dateTime="2024-05">May 2024/);
  assert.match(html, /AMD/);
  assert.match(html, /Report.*chunk 1/);
  assert.match(html, /Evidence text\.\.\./);
  assert.match(html, /Reported: May 2024 \(month precision\)/);
  assert.match(html, /Additional sources are not shown/);
  assert.doesNotMatch(html, /May 1, 2024/);
});

test('offline view does not show stale results', () => {
  const html = renderToStaticMarkup(React.createElement(TimelineView, { api: '', online: false }));
  assert.match(html, /API is disconnected/);
  assert.match(html, /disabled=""/);
});

test('pagination updates requests and cancels the previous request', async () => {
  const states = [];
  const effects = [];
  const requests = [];
  let cursor = 0;
  const fakeReact = {
    useState(initial) {
      const index = cursor++;
      if (!(index in states)) states[index] = initial;
      return [states[index], (value) => { states[index] = typeof value === 'function' ? value(states[index]) : value; }];
    },
    useEffect(effect) { effects.push(effect); },
  };
  const loaded = { exports: {} };
  const fetcher = async (url, options) => {
    requests.push({ url, signal: options.signal });
    return { ok: true, json: async () => ({ items: Array.from({ length: 20 }, (_, index) => ({ id: index })), total: 40 }) };
  };
  vm.runInNewContext(code, { module: loaded, exports: loaded.exports, URLSearchParams, AbortController, fetch: fetcher,
    require: (name) => name === 'react' ? fakeReact : name.endsWith('.module.css') ? { __esModule: true, default: css } : localRequire(name) });
  const render = () => { cursor = 0; effects.length = 0; return loaded.exports.default({ api: '/backend', online: true }); };
  const find = (element, label) => {
    if (!element || typeof element !== 'object') return null;
    if (element.props?.['aria-label'] === label) return element;
    for (const child of React.Children.toArray(element.props?.children)) {
      const match = find(child, label);
      if (match) return match;
    }
    return null;
  };
  render();
  const cleanup = effects[0]();
  await new Promise((resolve) => setImmediate(resolve));
  const first = render();
  assert.equal(find(first, 'Previous page').props.disabled, true);
  find(first, 'Next page').props.onClick();
  cleanup();
  assert.equal(requests[0].signal.aborted, true);
  render();
  effects[0]();
  await new Promise((resolve) => setImmediate(resolve));
  assert.match(requests[1].url, /offset=20/);
  const second = render();
  assert.equal(find(second, 'Next page').props.disabled, true);
  assert.equal(find(second, 'Previous page').props.disabled, false);
});