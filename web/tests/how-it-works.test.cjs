const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { createRequire } = require('node:module');

const viewsDirectory = path.join(__dirname, '../app/views');
const localRequire = createRequire(path.join(viewsDirectory, 'how-it-works.jsx'));
const babel = localRequire('next/dist/compiled/babel/bundle.js');
const React = localRequire('react');
const { renderToStaticMarkup } = localRequire('react-dom/server');
const css = new Proxy({}, { get: (_, property) => String(property) });
const cache = new Map();

function load(filename) {
  if (cache.has(filename)) return cache.get(filename).exports;
  const code = babel.core().transformSync(fs.readFileSync(filename, 'utf8'), {
    filename, babelrc: false, configFile: false,
    presets: [[babel.presetReact(), { runtime: 'automatic' }]],
    plugins: [babel.pluginTransformModulesCommonjs()],
  }).code;
  const moduleResult = { exports: {} };
  cache.set(filename, moduleResult);
  const resolve = (name) => [name, `${name}.js`, `${name}.jsx`].map((item) => path.resolve(path.dirname(filename), item)).find((item) => fs.existsSync(item) && fs.statSync(item).isFile());
  vm.runInNewContext(code, { module: moduleResult, exports: moduleResult.exports,
    require: (name) => name.endsWith('.module.css') ? { __esModule: true, default: css } : name.startsWith('.') ? load(resolve(name)) : localRequire(name) });
  return moduleResult.exports;
}

const { flows, flowOrder } = load(path.join(viewsDirectory, 'flow-data.js'));
const { layoutFlow, StepDetails, default: HowItWorksView } = load(path.join(viewsDirectory, 'how-it-works.jsx'));
const repositoryRoot = path.join(__dirname, '../..');

test('every flow has consistent nodes, edges and step order', () => {
  assert.equal(flowOrder.join(','), 'ingestion,chat');
  for (const id of flowOrder) {
    const flow = flows[id];
    const ids = flow.nodes.map((node) => node.id);
    assert.equal(new Set(ids).size, ids.length, `${id}: duplicate node ids`);
    assert.equal([...flow.order].sort().join(','), [...ids].sort().join(','), `${id}: order must list every node once`);
    for (const edge of flow.edges) {
      assert.ok(ids.includes(edge.from) && ids.includes(edge.to), `${id}: edge ${edge.from} to ${edge.to} has an unknown end`);
    }
    for (const node of flow.nodes) {
      for (const field of ['title', 'what', 'who', 'file', 'kind']) assert.ok(node[field], `${id}/${node.id}: missing ${field}`);
      assert.ok(fs.existsSync(path.join(repositoryRoot, node.file)), `${id}/${node.id}: ${node.file} does not exist`);
    }
  }
});

test('labels fit inside their boxes', () => {
  for (const id of flowOrder) {
    const { grid, nodes } = flows[id];
    const room = grid.w - 15;
    for (const node of nodes) {
      assert.ok(node.label[0].length * 6.3 <= room, `${id}/${node.id}: "${node.label[0]}" is too wide`);
      if (node.label[1]) assert.ok(node.label[1].length * 5.3 <= room, `${id}/${node.id}: "${node.label[1]}" is too wide`);
    }
  }
});

test('boxes stay inside the canvas, never overlap, and every arrow stays on the canvas', () => {
  for (const id of flowOrder) {
    const flow = flows[id];
    const { boxes, edges } = layoutFlow(flow);
    const list = Object.entries(boxes);
    for (const [name, box] of list) {
      assert.ok(box.x >= 0 && box.y >= 0 && box.right <= flow.width && box.bottom <= flow.height, `${id}/${name} is outside the canvas`);
    }
    for (let first = 0; first < list.length; first += 1) {
      for (let second = first + 1; second < list.length; second += 1) {
        const [, a] = list[first];
        const [, b] = list[second];
        const apart = a.right <= b.x || b.right <= a.x || a.bottom <= b.y || b.bottom <= a.y;
        assert.ok(apart, `${id}: ${list[first][0]} overlaps ${list[second][0]}`);
      }
    }
    for (const edge of edges) {
      assert.ok(edge.points.length >= 2);
      for (const [x, y] of edge.points) assert.ok(x >= 0 && x <= flow.width && y >= 0 && y <= flow.height, `${id}: ${edge.from}->${edge.to} leaves the canvas`);
    }
  }
});

test('arrows connect box edges without running through other boxes', () => {
  for (const id of flowOrder) {
    const { boxes, edges } = layoutFlow(flows[id]);
    for (const edge of edges) {
      for (let index = 1; index < edge.points.length; index += 1) {
        const [x1, y1] = edge.points[index - 1];
        const [x2, y2] = edge.points[index];
        for (const [name, box] of Object.entries(boxes)) {
          if (name === edge.from || name === edge.to) continue;
          const crosses = Math.max(x1, x2) > box.x && Math.min(x1, x2) < box.right && Math.max(y1, y2) > box.y && Math.min(y1, y2) < box.bottom;
          assert.ok(!crosses, `${id}: ${edge.from}->${edge.to} passes through ${name}`);
        }
      }
    }
  }
});

test('the view opens on ingestion, lists both flows and works without an API', () => {
  const html = renderToStaticMarkup(React.createElement(HowItWorksView, {}));
  assert.match(html, /From an uploaded file to a searchable knowledge graph/);
  assert.match(html, /Step 1 of 14/);
  assert.match(html, /Upload an? document|Upload a document/);
  assert.match(html, /aria-selected="true"[^>]*>Ingestion/);
  assert.match(html, />Chatbot</);
  assert.match(html, /Numbers that matter/);
});

test('step details show the actors, stage and limits of a step', () => {
  const chat = flows.chat;
  const html = renderToStaticMarkup(React.createElement(StepDetails, { flow: chat, node: chat.nodes.find((node) => node.id === 'verify'), onSelect() {} }));
  assert.match(html, /Check the answer against its citations/);
  assert.match(html, /Decided by: Code plus one LLM call/);
  assert.match(html, /At most 25 sentences/);
  const ingestion = flows.ingestion;
  const stage = renderToStaticMarkup(React.createElement(StepDetails, { flow: ingestion, node: ingestion.nodes.find((node) => node.id === 'extract'), onSelect() {} }));
  assert.match(stage, /Documents page shows: extracting/);
});

test('chat flow explains that reviewers see cited chunk excerpts and answer markers map to source entries', () => {
  const chat = flows.chat;
  const research = chat.nodes.find((node) => node.id === 'research');
  const reviewer = chat.nodes.find((node) => node.id === 'reviewer');
  const writer = chat.nodes.find((node) => node.id === 'writer');
  assert.equal(research.diagramTag, 'AGENTIC');
  assert.match(research.what, /adaptive decide-act-observe loop/);
  assert.equal(reviewer.diagramTag, 'REVIEW LOOP');
  assert.match(reviewer.title, /delegate focused follow-ups/);
  assert.match(reviewer.what, /up to two targeted follow-up searches/);
  assert.match(reviewer.what, /does not call retrieval tools itself/);
  assert.equal(chat.edges.find((edge) => edge.from === 'reviewer' && edge.to === 'research').mode, 'review-loop');
  assert.match(chat.sections.find((section) => section.title === 'Where is the agentic behavior?').items[1][1],
    /delegation-and-review cycle is capped at one round/);
  assert.match(reviewer.what, /each claim with its source-chunk excerpts/);
  assert.match(reviewer.what, /does not call retrieval tools itself/);
  assert.match(writer.what, /Each number points to a Sources entry below the answer/);
  assert.match(writer.what, /supporting chunk excerpt/);
  assert.match(writer.what, /not just links or the article summary/);
});
