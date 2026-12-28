const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { createRequire } = require('node:module');

const filename = path.join(__dirname, '../components/common/document-details.jsx');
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
  const cards = { DocumentActions: () => null, IngestionProgress: () => null, IngestionFailure: () => null, sourceUrl: () => null };
  const module = { exports: {} };
  const css = new Proxy({}, { get: (_, property) => String(property) });
  vm.runInNewContext(code, { module, exports: module.exports, AbortController, fetch: fetcher, URL,
    require: (name) => name === 'react' ? fakeReact : name === './cards' ? cards : name.endsWith('.module.css') ? { __esModule: true, default: css } : localRequire(name) });
  const props = { api: '/backend', id: 'outside-page', online: true, fresh: true, onAction: async () => {} };
  function render() { cursor = 0; effects.length = 0; return module.exports.default(props); }
  function find(element, predicate) {
    if (!element || typeof element !== 'object') return null;
    if (predicate(element)) return element;
    for (const child of React.Children.toArray(element.props?.children)) {
      const found = find(child, predicate);
      if (found) return found;
    }
    return null;
  }
  return { render, find, effects, exports: module.exports };
}

const flush = () => new Promise((resolve) => setImmediate(resolve));

test('loads a document outside the list and switches between escaped content tabs', async () => {
  let request;
  const ui = harness(async (url, options) => {
    request = { url, signal: options.signal };
    return { ok: true, json: async () => ({ id: 'outside-page', title: 'Source', status: 'completed', summary: '<script>summary</script>', clean_text: 'First line\nSecond line' }) };
  });
  assert.match(renderToStaticMarkup(ui.render()), /Loading document/);
  const cleanup = ui.effects[0]();
  await flush();
  assert.equal(request.url, '/backend/api/documents/outside-page');
  let tree = ui.render();
  assert.match(renderToStaticMarkup(tree), /&lt;script&gt;summary&lt;\/script&gt;/);
  ui.find(tree, (element) => element.props?.role === 'tab' && element.props.children === 'Extracted text').props.onClick();
  tree = ui.render();
  assert.match(renderToStaticMarkup(tree), /First line\nSecond line/);
  cleanup();
  assert.equal(request.signal.aborted, true);
});

test('shows unavailable summary and extraction and exposes loading errors', async () => {
  const ui = harness(async () => ({ ok: true, json: async () => ({ id: 'outside-page', title: 'Source', status: 'pending', summary: null, clean_text: null }) }));
  ui.render(); ui.effects[0](); await flush();
  let tree = ui.render();
  assert.match(renderToStaticMarkup(tree), /Summary is not available/);
  ui.find(tree, (element) => element.props?.role === 'tab' && element.props.children === 'Extracted text').props.onClick();
  assert.match(renderToStaticMarkup(ui.render()), /Extracted text is not available/);
  const failed = harness(async () => ({ ok: false, status: 404 }));
  failed.render(); failed.effects[0](); await flush();
  assert.match(renderToStaticMarkup(failed.render()), /role="alert">This document is no longer available/);
});

test('tab keyboard navigation and download errors are visible', async () => {
  const ui = harness(async (url) => url.endsWith('/original') ? { ok: false, status: 404 } :
    { ok: true, json: async () => ({ id: 'outside-page', title: 'Source', status: 'pending', summary: 'Summary', clean_text: 'Text' }) });
  ui.render(); ui.effects[0](); await flush();
  let tree = ui.render();
  let focusTarget;
  ui.find(tree, (element) => element.props?.role === 'tablist').props.onKeyDown({ key: 'ArrowRight', preventDefault() {}, currentTarget: { querySelector(selector) { focusTarget = selector; return { focus() {} }; } } });
  assert.equal(focusTarget, '#document-text-tab');
  tree = ui.render();
  assert.match(renderToStaticMarkup(tree), /aria-selected="true">Extracted text/);
  const button = ui.find(tree, (element) => element.type === 'button' && React.Children.toArray(element.props.children).includes('Download original'));
  await button.props.onClick();
  assert.match(renderToStaticMarkup(ui.render()), /role="alert">The original file is unavailable/);
});

test('detail and original requests encode IDs and report errors', async () => {
  const ui = harness();
  let requested;
  const response = { ok: true, headers: { get: () => 'attachment; filename="e12b8ab1-2db1-4717-91f7-a9059a9fc120.html"' }, blob: async () => 'file bytes' };
  const original = await ui.exports.requestOriginal('/api-root', 'a/b', async (url) => { requested = url; return response; });
  assert.equal(requested, '/api-root/api/documents/a%2Fb/original');
  assert.equal(original.name, 'e12b8ab1-2db1-4717-91f7-a9059a9fc120.html');
  assert.equal(original.blob, 'file bytes');
  await assert.rejects(ui.exports.requestOriginal('', 'id', async () => ({ ok: false, status: 404 })), /original file is unavailable/i);
  await assert.rejects(ui.exports.requestOriginal('', 'id', async () => ({ ok: false, status: 409 })), /awaiting deletion/i);
  await assert.rejects(ui.exports.requestDocumentDetails('', 'id', {}, async () => ({ ok: false, status: 500 })), /HTTP 500/);
});