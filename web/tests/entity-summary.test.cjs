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
  };
  const module = { exports: {} };
  vm.runInNewContext(code, { module, exports: module.exports, AbortController, fetch: fetcher,
    require: (name) => name === 'react' ? fakeReact : localRequire(name) });
  const props = { api: '/backend', id: 'entity' };
  function render() { cursor = 0; effects.length = 0; return renderToStaticMarkup(module.exports.default(props)); }
  return { render, effects, props, exports: module.exports };
}

const flush = () => new Promise((resolve) => setImmediate(resolve));

test('loads and escapes the summary and separately labeled provenance', async () => {
  let request;
  const ui = harness(async (url, options) => {
    request = { url, signal: options.signal };
    return { ok: true, json: async () => ({ summary: '<script>record</script>', mentions: [{ article_id: '<article>', chunk_id: 'chunk' }], relationships: [{ id: 'r', source_id: 'a', type: '<related>', target_id: 'b', source: 'llm', article_id: 'article', chunk_id: 'chunk' }] }) };
  });
  assert.match(ui.render(), /Loading entity summary/);
  const cleanup = ui.effects[0]();
  await flush();
  const html = ui.render();
  assert.equal(request.url, '/backend/api/graph/entities/entity/summary');
  assert.match(html, /&lt;script&gt;record&lt;\/script&gt;/);
  assert.match(html, /Description provenance<\/dt><dd>Unattributed/);
  assert.match(html, /Article: &lt;article&gt;; chunk: chunk/);
  assert.match(html, /a \/ &lt;related&gt; \/ b; source: llm; article: article; chunk: chunk/);
  cleanup();
  assert.equal(request.signal.aborted, true);
});

test('distinguishes empty summaries from unavailable and failed requests', async () => {
  const empty = harness(async () => ({ ok: true, json: async () => ({ summary: '  ', mentions: [], relationships: [] }) }));
  empty.render(); empty.effects[0](); await flush();
  assert.match(empty.render(), /Entity summary is unavailable\..*No mention sources available\..*No recorded relationships available\./);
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
  assert.match(ui.render(), /Loading entity summary/);
  cleanup(); ui.effects[0]();
  requests[1].resolve({ ok: true, json: async () => ({ summary: 'Second' }) });
  await flush();
  requests[0].resolve({ ok: true, json: async () => ({ summary: 'Stale first' }) });
  await flush();
  const html = ui.render();
  assert.match(html, /Second/);
  assert.doesNotMatch(html, /Stale first/);
  assert.equal(requests[0].signal.aborted, true);
});