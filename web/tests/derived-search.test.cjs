const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { createRequire } = require('node:module');

const filename = path.join(__dirname, '../app/views/graph.jsx');
const localRequire = createRequire(filename);
const babel = localRequire('next/dist/compiled/babel/bundle.js');
const code = babel.core().transformSync(fs.readFileSync(filename, 'utf8'), {
  filename, babelrc: false, configFile: false,
  presets: [[babel.presetReact(), { runtime: 'automatic' }]],
  plugins: [babel.pluginTransformModulesCommonjs()],
}).code;
const React = localRequire('react');
const { renderToStaticMarkup } = localRequire('react-dom/server');

function load(states = [], { fetcher, interactive = false } = {}) {
  const moduleUnderTest = { exports: {} };
  let stateIndex = 0;
  const ref = { current: null };
  const fakeReact = { ...React, useState: (initial) => {
    const index = stateIndex++;
    return [states[index] ?? initial, interactive ? (value) => { states[index] = value; } : () => {}];
  }, useRef: () => ref, useEffect: () => {} };
  function requireModule(name) {
    if (name === 'react') return fakeReact;
    if (name === 'next/dynamic') return () => () => null;
    if (name === '../../components/common/cards') return { CommunityCard: () => null, communityColors: [] };
    return localRequire(name);
  }
  vm.runInContext(code, vm.createContext({ module: moduleUnderTest, exports: moduleUnderTest.exports,
    require: requireModule, process: { env: {} }, URLSearchParams, AbortController,
    fetch: fetcher || (() => { throw new Error('Unexpected network request'); }),
  }));
  return { ...moduleUnderTest.exports, render: () => { stateIndex = 0; return moduleUnderTest.exports.DerivedSearch(); } };
}

function findElement(element, predicate) {
  if (!element || typeof element !== 'object') return undefined;
  if (predicate(element)) return element;
  for (const child of React.Children.toArray(element.props?.children)) {
    const found = findElement(child, predicate);
    if (found) return found;
  }
  return undefined;
}

function control(tree, label) {
  const parent = findElement(tree, (element) => element.type === 'label' && React.Children.toArray(element.props.children)[0] === label);
  assert.ok(parent, `Missing ${label} control`);
  return findElement(parent, (element) => element.type === 'input' || element.type === 'select');
}

test('derived search sends encoded filters to the local API and sanitizes failures', async () => {
  const { requestDerivedSearch } = load();
  const controller = new AbortController();
  let captured;
  const response = await requestDerivedSearch({ query: 'chips & AI', kind: 'entity', mode: 'sparse', limit: 3 }, controller.signal,
    async (url, options) => { captured = { url: new URL(url), options }; return { ok: true, json: async () => ({ items: [] }) }; });
  assert.deepEqual(response, { items: [] });
  assert.equal(captured.url.origin, 'http://localhost:8000');
  assert.equal(captured.url.pathname, '/api/search/derived');
  assert.equal(captured.url.searchParams.get('q'), 'chips & AI');
  assert.equal(captured.url.searchParams.get('kind'), 'entity');
  assert.equal(captured.url.searchParams.get('mode'), 'sparse');
  assert.equal(captured.url.searchParams.get('limit'), '3');
  assert.equal(captured.options.signal, controller.signal);
  await assert.rejects(requestDerivedSearch({ query: 'x', kind: '', mode: 'dense', limit: 10 }, controller.signal,
    async () => ({ ok: false, status: 503 })), /Derived search is unavailable/);
});

test('search controls and escaped results render without making a request', () => {
  const result = [{ kind: 'entity', id: 'a', text: '<stored>', score: 0.75, provenance: { article_ids: ['doc1'] } }];
  const { DerivedSearch } = load(['chips', 'entity', 'sparse', 3, result, '', false]);
  const html = renderToStaticMarkup(DerivedSearch());
  assert.match(html, /Search derived records/);
  assert.match(html, /<option value="entity" selected="">Entity<\/option>/);
  assert.match(html, /&lt;stored&gt;/);
  assert.match(html, /score 0\.750/);
  assert.match(html, /Provenance/);
  assert.match(html, /doc1/);
});

test('chunk search sends only encoded chunk filters and sanitizes failures', async () => {
  const { requestChunkSearch } = load();
  const controller = new AbortController();
  let captured;
  const response = await requestChunkSearch({ query: 'chips & AI', kind: 'entity', mode: 'sparse', limit: 3 }, controller.signal,
    async (url, options) => { captured = { url: new URL(url), options }; return { ok: true, json: async () => ({ items: [] }) }; });
  assert.deepEqual(response, { items: [] });
  assert.equal(captured.url.pathname, '/api/search/chunks');
  assert.equal(captured.url.searchParams.get('q'), 'chips & AI');
  assert.equal(captured.url.searchParams.get('mode'), 'sparse');
  assert.equal(captured.url.searchParams.get('limit'), '3');
  assert.equal(captured.url.searchParams.has('kind'), false);
  assert.equal(captured.options.signal, controller.signal);
  await assert.rejects(requestChunkSearch({ query: 'x', mode: 'dense', limit: 10 }, controller.signal,
    async () => ({ ok: false, status: 503 })), /Chunk search is unavailable/);
});

test('chunk selection searches and renders chunk fields and empty results', async () => {
  let items = [{ article_id: 'doc<1>', position: 0, text: '<chunk>', score: 0.75 }];
  let captured;
  const { render } = load([], { interactive: true, fetcher: async (url, options) => {
    captured = { url: new URL(url), options };
    return { ok: true, json: async () => ({ items }) };
  } });
  let tree = render();
  control(tree, 'Query ').props.onChange({ target: { value: 'chips & AI' } });
  control(tree, 'Kind ').props.onChange({ target: { value: 'entity' } });
  control(tree, 'Source ').props.onChange({ target: { value: 'chunks' } });
  tree = render();
  assert.equal(findElement(tree, (element) => element.type === 'label' && React.Children.toArray(element.props.children)[0] === 'Kind '), undefined);
  control(tree, 'Mode ').props.onChange({ target: { value: 'sparse' } });
  control(tree, 'Limit ').props.onChange({ target: { value: '3' } });
  tree = render();
  await findElement(tree, (element) => element.type === 'form').props.onSubmit({ preventDefault() {} });
  assert.equal(captured.url.pathname, '/api/search/chunks');
  assert.equal(captured.url.searchParams.get('q'), 'chips & AI');
  assert.equal(captured.url.searchParams.get('mode'), 'sparse');
  assert.equal(captured.url.searchParams.get('limit'), '3');
  assert.equal(captured.url.searchParams.has('kind'), false);
  let html = renderToStaticMarkup(render());
  assert.match(html, /Article doc&lt;1&gt; \/ position 0/);
  assert.match(html, /&lt;chunk&gt;/);
  assert.match(html, /score 0\.750/);
  assert.doesNotMatch(html, /Provenance/);
  items = [];
  await findElement(render(), (element) => element.type === 'form').props.onSubmit({ preventDefault() {} });
  html = renderToStaticMarkup(render());
  assert.match(html, /No document chunks found\./);
  control(render(), 'Source ').props.onChange({ target: { value: 'derived' } });
  html = renderToStaticMarkup(render());
  assert.match(html, /<option value="entity" selected="">Entity<\/option>/);
  assert.doesNotMatch(html, /No document chunks found/);
});

test('chunk loading, errors, and source switches handle pending requests', async () => {
  let resolveResponse;
  let signal;
  let fail = false;
  const { render } = load(['chips', '', 'dense', 10, null, '', false, 'chunks'], {
    interactive: true,
    fetcher: (_url, options) => {
      signal = options.signal;
      if (fail) return Promise.reject(new Error('secret'));
      return new Promise((resolve) => { resolveResponse = resolve; });
    },
  });
  let tree = render();
  const pending = findElement(tree, (element) => element.type === 'form').props.onSubmit({ preventDefault() {} });
  assert.match(renderToStaticMarkup(render()), /role="status">Searching/);
  control(render(), 'Source ').props.onChange({ target: { value: 'derived' } });
  assert.equal(signal.aborted, true);
  resolveResponse({ ok: true, json: async () => ({ items: [{ article_id: 'stale', position: 0, text: 'stale', score: 1 }] }) });
  await pending;
  assert.doesNotMatch(renderToStaticMarkup(render()), /Searching|stale/);
  control(render(), 'Source ').props.onChange({ target: { value: 'chunks' } });
  fail = true;
  tree = render();
  await findElement(tree, (element) => element.type === 'form').props.onSubmit({ preventDefault() {} });
  const html = renderToStaticMarkup(render());
  assert.match(html, /role="alert">Chunk search is unavailable\./);
  assert.doesNotMatch(html, /secret|Searching/);
});