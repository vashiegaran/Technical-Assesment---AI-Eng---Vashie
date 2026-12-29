const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { createRequire } = require('node:module');

const filename = path.join(__dirname, '../components/common/wikimedia-details.jsx');
const localRequire = createRequire(filename);
const babel = localRequire('next/dist/compiled/babel/bundle.js');
const { renderToStaticMarkup } = localRequire('react-dom/server');
const code = babel.core().transformSync(fs.readFileSync(filename, 'utf8'), {
  filename, babelrc: false, configFile: false,
  presets: [[babel.presetReact(), { runtime: 'automatic' }]],
  plugins: [babel.pluginTransformModulesCommonjs()],
}).code;

function render(status) {
  let index = 0;
  const states = [status, '', false, 0];
  const module = { exports: {} };
  vm.runInNewContext(code, { module, exports: module.exports, process: { env: {} }, URL,
    require: (name) => name === 'react' ? { useState: () => [states[index++], () => {}], useEffect: () => {} }
      : name === 'lucide-react' ? { ExternalLink: () => null, TriangleAlert: () => null, RefreshCw: () => null }
        : localRequire(name) });
  return renderToStaticMarkup(module.exports.default({ entity: { id: 'penang', name: 'Penang' } }));
}

test('shows legacy misses and a retry command', () => {
  const html = render({ state: 'unmatched', outcome: null });
  assert.match(html, /previous attempt did not save a reason/);
  assert.match(html, /Retry Wikidata/);
});

test('shows rejection reason and candidate score', () => {
  const html = render({ state: 'unmatched', outcome: { reason: 'low_score',
    candidates: [{ id: 'Q188096', label: 'Penang', description: 'state', score: 0.61, rerank_score: -0.63, type_status: 'unknown' }] } });
  assert.match(html, /matching threshold/);
  assert.match(html, /Penang \(Q188096\): 0.61/);
  assert.match(html, /type: unknown/);
  assert.match(html, /reranker: -0.63/);
});

test('shows queue and worker failures', () => {
  const html = render({ state: 'queued', worker: { running: true, enabled: true, error: 'Wikimedia returned HTTP 429.' } });
  assert.match(html, /Queued for Wikidata enrichment/);
  assert.match(html, /HTTP 429/);
  assert.match(html, /Refresh status/);
});