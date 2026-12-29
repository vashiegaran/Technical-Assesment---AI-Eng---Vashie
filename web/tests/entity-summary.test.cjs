const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { createRequire } = require('node:module');

const filename = path.join(__dirname, '../components/common/entity-summary.jsx');
const localRequire = createRequire(filename);
const babel = localRequire('next/dist/compiled/babel/bundle.js');
const React = localRequire('react');
const { renderToStaticMarkup } = localRequire('react-dom/server');
const code = babel.core().transformSync(fs.readFileSync(filename, 'utf8'), {
  filename, babelrc: false, configFile: false,
  presets: [[babel.presetReact(), { runtime: 'automatic' }]],
  plugins: [babel.pluginTransformModulesCommonjs()],
}).code;

function harness(fetcher) {
  const states = [];
  const effects = [];
  let cursor = 0;
  const fakeReact = {
    useState(initial) {
      const index = cursor++;
      if (!(index in states)) states[index] = initial;
      return [states[index], (value) => { states[index] = typeof value === 'function' ? value(states[index]) : value; }];
    },
    useEffect(effect) { effects.push(effect); },
    useRef(initial) { return { current: initial }; },
  };
  const module = { exports: {} };
  vm.runInNewContext(code, { module, exports: module.exports, AbortController, URL, fetch: fetcher,
    ResizeObserver: class { observe() {} disconnect() {} },
    require: (name) => name === 'react' ? fakeReact
      : name === 'next/dynamic' ? () => () => null
        : name === 'next-themes' ? { useTheme: () => ({ resolvedTheme: 'light' }) }
          : name === 'lucide-react' ? { ExternalLink: () => null, FileText: () => null, Network: () => null }
            : localRequire(name) });
  const props = { api: '/backend', id: 'entity', onOpenDocument: () => {} };
  function render() { cursor = 0; effects.length = 0; return renderToStaticMarkup(module.exports.default(props)); }
  return { render, effects, props, exports: module.exports };
}

const flush = () => new Promise((resolve) => setImmediate(resolve));

test('renders a readable profile, linked article evidence and relationships without raw IDs', async () => {
  let request;
  const ui = harness(async (url, options) => {
    request = { url, signal: options.signal };
    return { ok: true, json: async () => ({ name: 'Alpha', type: 'COMPANY', description: '<script>record</script>', mentions: [{ article_id: 'internal-article-id', chunk_id: 'internal-chunk-id', article_title: 'Chip facility opens', article_url: 'https://example.com/report', publisher: 'News desk', published_at: '2025-02-18', excerpt: 'Alpha opened a facility.' }], relationships: [{ id: 'internal-edge-id', source_id: 'internal-a', source_name: 'Alpha', source_type: 'COMPANY', type: 'EXPANDS_IN', target_id: 'internal-b', target_name: 'Penang', target_type: 'LOCATION', source: 'llm', article_id: 'internal-article-id', article_title: 'Chip facility opens', chunk_id: 'internal-chunk-id' }] }) };
  });
  assert.match(ui.render(), /Loading entity details/);
  const cleanup = ui.effects[0]();
  await flush();
  const html = ui.render();
  assert.equal(request.url, '/backend/api/graph/entities/entity/summary');
  assert.match(html, /Alpha/);
  assert.match(html, /COMPANY/);
  assert.match(html, /&lt;script&gt;record&lt;\/script&gt;/);
  assert.match(html, /generated during document processing/);
  assert.match(html, /Entity relationship graph/);
  assert.match(html, /expands in/);
  assert.match(html, /Chip facility opens/);
  assert.match(html, /Alpha opened a facility\./);
  assert.match(html, /Open document/);
  assert.doesNotMatch(html, /internal-(?:article|chunk|edge|a|b)-id/);
  cleanup();
  assert.equal(request.signal.aborted, true);
});

test('distinguishes empty source evidence from unavailable and failed requests', async () => {
  const empty = harness(async () => ({ ok: true, json: async () => ({ summary: '  ', mentions: [], relationships: [] }) }));
  empty.render(); empty.effects[0](); await flush();
  assert.match(empty.render(), /No linked source passages were recorded/);
  const unavailable = harness(async () => ({ ok: false, status: 404 }));
  unavailable.render(); unavailable.effects[0](); await flush();
  assert.match(unavailable.render(), /role="alert">Entity summary is unavailable\./);
  const failed = harness(async () => ({ ok: false, status: 500 }));
  failed.render(); failed.effects[0](); await flush();
  assert.match(failed.render(), /role="alert">Unable to load entity summary \(HTTP 500\)/);
  assert.match(failed.render(), /Retry/);
});

test('encodes entity IDs and ignores late responses after selection changes', async () => {
  const requests = [];
  const ui = harness((url, options) => new Promise((resolve) => requests.push({ url, signal: options.signal, resolve })));
  ui.props.id = 'first / <id>';
  ui.render(); const cleanup = ui.effects[0]();
  assert.equal(requests[0].url, '/backend/api/graph/entities/first%20%2F%20%3Cid%3E/summary');
  ui.props.id = 'second';
  assert.match(ui.render(), /Loading entity details/);
  cleanup(); ui.effects[0]();
  requests[1].resolve({ ok: true, json: async () => ({ name: 'Second', type: 'COMPANY', mentions: [], relationships: [] }) });
  await flush();
  requests[0].resolve({ ok: true, json: async () => ({ name: 'Stale first', type: 'PERSON', mentions: [], relationships: [] }) });
  await flush();
  const html = ui.render();
  assert.match(html, /Second/);
  assert.doesNotMatch(html, /Stale first/);
  assert.equal(requests[0].signal.aborted, true);
});