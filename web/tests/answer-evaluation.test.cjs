const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { createRequire } = require('node:module');

const filename = path.join(__dirname, '../app/components/common/answer-evaluation.jsx');
const localRequire = createRequire(filename);
const babel = localRequire('next/dist/compiled/babel/bundle.js');
const { renderToStaticMarkup } = localRequire('react-dom/server');
const code = babel.core().transformSync(fs.readFileSync(filename, 'utf8'), {
  filename, babelrc: false, configFile: false,
  presets: [[babel.presetReact(), { runtime: 'automatic' }]],
  plugins: [babel.pluginTransformModulesCommonjs()],
}).code;
const moduleUnderTest = { exports: {} };
vm.runInNewContext(code, { module: moduleUnderTest, exports: moduleUnderTest.exports, fetch: () => {},
  require: (name) => name === 'react' ? { useState: (initial) => [initial, () => {}] }
    : name === 'lucide-react' ? { ClipboardCheck: () => null } : localRequire(name) });

test('posts to the encoded message endpoint and reports errors', async () => {
  let url;
  const result = await moduleUnderTest.exports.requestEvaluation('/backend', 'id / one', async (input, options) => {
    url = input;
    assert.equal(options.method, 'POST');
    return { ok: true, json: async () => ({ judge: null }) };
  });
  assert.equal(url, '/backend/api/messages/id%20%2F%20one/evaluation');
  assert.equal(result.judge, null);
  await assert.rejects(moduleUnderTest.exports.requestEvaluation('/backend', 'id', async () => ({
    ok: false, json: async () => ({ detail: 'Try again.' }),
  })), /Try again/);
});

test('shows saved judge results and labels them as estimates', () => {
  const html = renderToStaticMarkup(moduleUnderTest.exports.default({ api: '/backend', messageId: 'id', online: true,
    initialEvaluation: { judge: { relevance: { score: 4, reason: 'Relevant' }, completeness: { score: 3, reason: 'Partial' } },
      answer_similarity: 0.6, context_relevance_scores: [0.75], judge_model: 'test-model' } }));
  assert.match(html, /Relevance 4\/5/);
  assert.match(html, /Completeness 3\/5/);
  assert.match(html, /not correctness or confidence percentages/);
});