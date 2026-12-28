const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { createRequire } = require('node:module');

const cardsFile = path.join(__dirname, '../components/common/cards.jsx');
const localRequire = createRequire(cardsFile);
const babel = localRequire('next/dist/compiled/babel/bundle.js');
const React = localRequire('react');
const { renderToStaticMarkup } = localRequire('react-dom/server');

function compile(filename) {
  return babel.core().transformSync(fs.readFileSync(filename, 'utf8'), {
    filename, babelrc: false, configFile: false,
    presets: [[babel.presetReact(), { runtime: 'automatic' }]],
    plugins: [babel.pluginTransformModulesCommonjs()],
  }).code;
}

function loadCards(fetcher) {
  const module = { exports: {} };
  vm.runInNewContext(compile(cardsFile), { module, exports: module.exports, require: localRequire, URL, URLSearchParams, AbortSignal, fetch: fetcher });
  return module.exports;
}

function response(data, status = 200) {
  return { ok: status >= 200 && status < 300, status, json: async () => data };
}

test('Wikimedia details show linked data or a No Wikidata warning without buttons', () => {
  const filename = path.join(__dirname, '../components/common/wikimedia-details.jsx');
  const module = { exports: {} };
  vm.runInNewContext(compile(filename), { module, exports: module.exports, require: localRequire, URL });
  const render = (entity) => renderToStaticMarkup(React.createElement(module.exports.default, { entity }));
  const missing = render({ id: '1', name: 'Test' });
  assert.match(missing, /No Wikidata/);
  assert.doesNotMatch(missing, /<button/);
  const linked = render({ id: '1', name: 'Test', wikimedia: {
    wikidata_id: 'Q42', wikidata_url: 'https://www.wikidata.org/wiki/Q42', wikipedia_summary: 'External summary',
    image_url: 'https://upload.wikimedia.org/a.png', image_source: 'https://commons.wikimedia.org/wiki/File:A.png', image_license: 'CC BY 4.0',
  } });
  assert.match(linked, /External summary/);
  assert.match(linked, /upload\.wikimedia\.org\/a\.png/);
  assert.match(linked, /<figure class="wikimedia-figure">/);
  assert.match(linked, /<figcaption>/);
  assert.match(linked, /class="wikimedia-links".*Wikidata.*class="wikimedia-summary".*Overview.*External summary/);
  assert.doesNotMatch(linked, /No Wikidata|<button/);
  const withoutLinks = render({ id: '2', name: 'Test', wikimedia: { wikidata_description: 'Description only' } });
  assert.match(withoutLinks, /class="wikimedia-description">Description only/);
  assert.doesNotMatch(withoutLinks, /wikimedia-links|wikimedia-summary|wikimedia-figure/);
});

test('document operations use the contract and report HTTP errors', async () => {
  const { requestDocumentAction } = loadCards();
  const calls = [];
  const fetcher = async (url, options) => {
    calls.push({ url, method: options.method });
    return response({ id: 'a/b', status: 'pending', deletion_requested: options.method === 'DELETE' }, 202);
  };
  assert.equal((await requestDocumentAction('http://local', 'a/b', 'retry', fetcher)).status, 'pending');
  assert.equal((await requestDocumentAction('http://local', 'a/b', 'delete', fetcher)).deletion_requested, true);
  assert.deepEqual(calls, [
    { url: 'http://local/api/documents/a%2Fb/retry', method: 'POST' },
    { url: 'http://local/api/documents/a%2Fb', method: 'DELETE' },
  ]);
  for (const [status, message] of [[404, /no longer exists/i], [409, /conflicting operation/i], [503, /worker is unavailable/i], [500, /HTTP 500/]]) {
    await assert.rejects(requestDocumentAction('', 'id', 'retry', async () => response({ detail: 'Backend detail' }, status)), (error) => message.test(error.message) && error.message.includes('Backend detail'));
  }
  await assert.rejects(requestDocumentAction('', 'id', 'delete', async () => { throw new Error('offline'); }), /offline/);
});

test('action controls reflect eligibility, queued deletion, errors and accessibility', () => {
  const { DocumentActions, DocumentCard } = loadCards();
  const render = (props) => renderToStaticMarkup(React.createElement(DocumentActions, { online: true, workerReady: true, fresh: true, onAction: () => {}, ...props }));
  const failed = { id: '1', title: 'Test', status: 'failed', ingestion_stage: 'indexing', error: 'Index failed' };
  assert.match(render({ item: failed }), /Retry ingestion/);
  assert.doesNotMatch(render({ item: failed }), /disabled/);
  assert.match(render({ item: failed, fresh: false }), /out of date/);
  assert.match(render({ item: failed, online: false }), /Backend unavailable/);
  assert.match(render({ item: failed, workerReady: false }), /worker unavailable/i);
  assert.match(render({ item: failed, inFlight: true, busy: 'retry' }), /Requesting retry/);
  assert.match(render({ item: { ...failed, deletion_requested: true }, workerError: 'Disk full' }), /Deletion queued.*Worker error: Disk full/);
  assert.match(render({ item: failed, error: 'Conflict' }), /role="alert">Conflict/);
  const processing = render({ item: { ...failed, status: 'processing' } });
  assert.doesNotMatch(processing, /Retry ingestion/);
  assert.match(processing, /disabled=""/);
  assert.match(processing, /unavailable while processing/);
  const card = renderToStaticMarkup(React.createElement(DocumentCard, { item: { ...failed, status: 'processing', error: null }, onSelect: () => {} }));
  assert.match(card, /indexing/);
  const failure = renderToStaticMarkup(React.createElement(DocumentCard, { item: failed, onSelect: () => {} }));
  assert.match(failure, /Ingestion failed: indexing/);
  assert.doesNotMatch(failure, /re-upload/i);
});

function dashboardHarness(initialPath = '/documents/1') {
  const filename = path.join(__dirname, '../app/page.jsx');
  const states = [];
  const effects = [];
  const timers = [];
  const prompts = [];
  let cursor = 0;
  let mounted = false;
  let document = { id: '1', title: 'Report', status: 'failed', ingestion_stage: 'indexing', deletion_requested: false };
  let failDocuments = false;
  let worker = { ready: true, error: null };
  let confirm = true;
  let operationFailure = null;
  let heldDocuments = null;
  const requests = [];
  const fakeReact = {
    useState(initial) {
      const index = cursor++;
      if (!(index in states)) states[index] = initial;
      return [states[index], (value) => { states[index] = typeof value === 'function' ? value(states[index]) : value; }];
    },
    useRef(initial) {
      const index = cursor++;
      if (!(index in states)) states[index] = { current: initial };
      return states[index];
    },
    useCallback(callback) { cursor++; return callback; },
    useEffect(effect) { cursor++; if (!mounted) effects.push(effect); },
  };
  const fetch = async (url, options = {}) => {
    requests.push({ url, method: options.method || 'GET' });
    if (options.method && operationFailure) return response({ detail: 'Backend conflict detail' }, operationFailure);
    if (options.method === 'DELETE') {
      document = { ...document, deletion_requested: true };
      return response({ id: '1', status: document.status, deletion_requested: true }, 202);
    }
    if (options.method === 'POST') {
      document = { ...document, status: 'pending', ingestion_stage: null, error: null };
      return response({ id: '1', status: 'pending', deletion_requested: false }, 202);
    }
    if (url.endsWith('/api/health')) return response({ status: worker.error ? 'degraded' : 'ok', ingestion: worker, queue: {}, capabilities: {} });
    if (url.includes('/api/documents?')) {
      if (failDocuments) throw new Error('offline');
      const snapshot = response({ items: document ? [{ ...document }] : [], total: document ? 1 : 0 });
      if (heldDocuments) {
        const hold = heldDocuments;
        heldDocuments = null;
        return new Promise((resolve) => { hold.release = () => resolve(snapshot); });
      }
      return snapshot;
    }
    return response({ nodes: [] });
  };
  const cards = loadCards(fetch);
  const window = {
    location: { pathname: initialPath, search: '' },
    history: {
      pushState(_state, _title, url) { const parsed = new URL(url, 'http://localhost'); window.location.pathname = parsed.pathname; window.location.search = parsed.search; },
      replaceState(_state, _title, url) { this.pushState(_state, _title, url); },
    },
    addEventListener() {}, removeEventListener() {},
    confirm(message) { prompts.push(message); return confirm; },
  };
  const module = { exports: {} };
  const stub = () => null;
  const documentDetails = () => null;
  const timeline = () => null;
  const requireMock = (name) => {
    if (name === 'react') return fakeReact;
    if (name === '../components/common/cards') return cards;
    if (name === '../components/common/wikimedia-details') return { __esModule: true, default: stub };
    if (name === '../components/common/entity-summary') return { __esModule: true, default: stub };
    if (name === '../components/common/document-details') return { __esModule: true, default: documentDetails };
    if (name === '../components/layout/top-bar') return { __esModule: true, default: stub, views: [{ id: 'documents', label: 'Documents' }, { id: 'timeline', label: 'Timeline' }] };
    if (name === './views/timeline') return { __esModule: true, default: timeline };
    if (name.startsWith('./views/')) return stub;
    if (name === 'sonner') return { toast: {} };
    return localRequire(name);
  };
  vm.runInNewContext(compile(filename), { module, exports: module.exports, require: requireMock, process: { env: {} }, window, URLSearchParams, AbortController, fetch, setInterval: (callback) => { timers.push(callback); return timers.length; }, clearInterval() {}, clearTimeout() {}, setTimeout() {} });
  function render() { cursor = 0; return module.exports.default(); }
  function find(element, predicate) {
    if (!element || typeof element !== 'object') return null;
    if (predicate(element)) return element;
    for (const child of React.Children.toArray(element.props?.children)) {
      const found = find(child, predicate);
      if (found) return found;
    }
    return null;
  }
  function actions(tree) {
    const props = find(tree, (element) => element.type === documentDetails)?.props;
    if (!props?.item) return undefined;
    return { ...props, item: props.item, notice: props.action?.notice, error: props.action?.error,
      onAction: (operation) => props.onAction(props.item, operation) };
  }
  async function flush() { await new Promise((resolve) => setImmediate(resolve)); }
  return { render, find, actions, flush, requests, prompts, timers, window, timeline, documentDetails, mount: async () => { render(); mounted = true; effects.forEach((effect) => effect()); await flush(); }, holdDocuments: () => { heldDocuments = {}; return heldDocuments; }, setOperationFailure: (value) => { operationFailure = value; }, setFailDocuments: (value) => { failDocuments = value; }, setDocument: (value) => { document = value; }, setWorker: (value) => { worker = value; }, setConfirm: (value) => { confirm = value; } };
}

test('timeline source opens independent details for a document outside the current page', async () => {
  const dashboard = dashboardHarness('/timeline');
  await dashboard.mount();
  const timeline = dashboard.find(dashboard.render(), (element) => element.type === dashboard.timeline);
  assert.equal(timeline.props.online, true);
  timeline.props.onOpenDocument('outside-page');
  assert.equal(dashboard.window.location.pathname, '/documents/outside-page');
  const details = dashboard.find(dashboard.render(), (element) => element.type === dashboard.documentDetails);
  assert.equal(details.props.id, 'outside-page');
  assert.equal(details.props.item, undefined);
});

test('dashboard preserves selection on failed refresh and polls queued deletion until removal', async () => {
  const dashboard = dashboardHarness();
  await dashboard.mount();
  let actions = dashboard.actions(dashboard.render());
  assert.equal(actions.item.title, 'Report');
  assert.equal(actions.fresh, true);
  dashboard.setFailDocuments(true);
  dashboard.timers[0]();
  await dashboard.flush();
  actions = dashboard.actions(dashboard.render());
  assert.equal(actions.item.title, 'Report');
  assert.equal(actions.fresh, false);
  dashboard.setFailDocuments(false);
  dashboard.timers[0]();
  await dashboard.flush();
  actions = dashboard.actions(dashboard.render());
  dashboard.setConfirm(false);
  await actions.onAction('delete');
  assert.equal(dashboard.requests.filter((request) => request.method === 'DELETE').length, 0);
  dashboard.setConfirm(true);
  await actions.onAction('delete');
  await dashboard.flush();
  actions = dashboard.actions(dashboard.render());
  assert.equal(actions.item.deletion_requested, true);
  assert.match(dashboard.prompts.at(-1), /Report.*worker.*asynchronously/i);
  dashboard.setWorker({ ready: false, error: 'Deletion failed' });
  dashboard.timers[0]();
  await dashboard.flush();
  actions = dashboard.actions(dashboard.render());
  assert.equal(actions.workerError, 'Deletion failed');
  dashboard.setDocument(null);
  dashboard.timers[0]();
  await dashboard.flush();
  const tree = dashboard.render();
  assert.equal(dashboard.actions(tree), undefined);
  assert.ok(dashboard.find(tree, (element) => element.props?.id === '1' && element.props?.onAction));
});

test('retry asks about provider costs and updates the document to pending', async () => {
  const dashboard = dashboardHarness();
  await dashboard.mount();
  await dashboard.actions(dashboard.render()).onAction('retry');
  await dashboard.flush();
  const actions = dashboard.actions(dashboard.render());
  assert.match(dashboard.prompts[0], /Report.*paid provider.*costs/i);
  assert.equal(actions.item.status, 'pending');
  assert.equal(actions.item.ingestion_stage, null);
  assert.match(actions.notice, /Retry requested/);
});

test('older refresh cannot undo an accepted deletion', async () => {
  const dashboard = dashboardHarness();
  await dashboard.mount();
  const held = dashboard.holdDocuments();
  dashboard.timers[0]();
  await dashboard.actions(dashboard.render()).onAction('delete');
  await dashboard.flush();
  assert.equal(dashboard.actions(dashboard.render()).item.deletion_requested, true);
  held.release();
  await dashboard.flush();
  assert.equal(dashboard.actions(dashboard.render()).item.deletion_requested, true);
});

test('dashboard retains server conflict details after an action fails', async () => {
  const dashboard = dashboardHarness();
  await dashboard.mount();
  dashboard.setOperationFailure(409);
  await dashboard.actions(dashboard.render()).onAction('retry');
  await dashboard.flush();
  const actions = dashboard.actions(dashboard.render());
  assert.equal(actions.item.status, 'failed');
  assert.match(actions.error, /conflicting operation.*Backend conflict detail/i);
});