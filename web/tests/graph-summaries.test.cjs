const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { createRequire } = require('node:module');

const filename = path.join(__dirname, '../components/common/cards.jsx');
const localRequire = createRequire(filename);
const babel = localRequire('next/dist/compiled/babel/bundle.js');
const code = babel.core().transformSync(fs.readFileSync(filename, 'utf8'), {
  filename, babelrc: false, configFile: false,
  presets: [[babel.presetReact(), { runtime: 'automatic' }]],
  plugins: [babel.pluginTransformModulesCommonjs()],
}).code;
const moduleUnderTest = { exports: {} };
vm.runInContext(code, vm.createContext({ module: moduleUnderTest, exports: moduleUnderTest.exports,
  require: localRequire, URL, URLSearchParams, AbortSignal,
  fetch: () => { throw new Error('Unexpected network request'); },
}));
const React = localRequire('react');
const { renderToStaticMarkup } = localRequire('react-dom/server');

function render(item) {
  return renderToStaticMarkup(React.createElement(moduleUnderTest.exports.CommunityCard,
    { item, selected: false, onSelect: () => {} }));
}

test('cluster summary and members are escaped in a closed disclosure with truncation', () => {
  const html = render({ id: 1, size: 53, summary: 'Stored <record>', member_names: ['Alpha', '<Beta>'], member_count: 53 });
  assert.match(html, /<details(?:\s[^>]*)?>/);
  assert.doesNotMatch(html, /<details[^>]*\sopen(?:[=>\s])/);
  assert.match(html, /Last indexed summary/);
  assert.match(html, /Stored &lt;record&gt;/);
  assert.match(html, /<li>Alpha<\/li><li>&lt;Beta&gt;<\/li>/);
  assert.match(html, /Showing 2 of 53 members/);
  assert.match(html, /aria-pressed="false"/);
});

test('empty and unavailable cluster information is distinguished', () => {
  assert.match(render({ id: 2, size: 0, member_names: [], member_count: 0 }), /Summary unavailable\..*No members\./);
  assert.match(render({ id: 3, size: 1 }), /Member list unavailable\./);
});