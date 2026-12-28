const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { createRequire } = require('node:module');

function client(fetch) {
  const source = fs.readFileSync(path.join(__dirname, '../components/common/cards.jsx'), 'utf8');
  const start = source.indexOf('const commonsCache =');
  const end = source.indexOf('function useCommonsImage', start);
  assert.ok(start >= 0 && end > start);
  const context = vm.createContext({ URL, URLSearchParams, AbortSignal, fetch });
  vm.runInContext(`${source.slice(start, end)}\nthis.lookup = lookupCommons; this.lookup.byName = lookupCommonsByName;`, context);
  return context.lookup;
}

function page(overrides = {}) {
  return {
    index: 1,
    imageinfo: [{
      thumburl: 'https://upload.wikimedia.org/wikipedia/commons/thumb/a/ab/example.jpg/400px-example.jpg',
      descriptionurl: 'https://commons.wikimedia.org/wiki/File:Example.jpg',
      mime: 'image/jpeg',
      extmetadata: { Artist: { value: '<a href="/wiki/User:Example">Example &amp; Co</a>' }, LicenseShortName: { value: 'CC BY-SA 4.0' } },
      ...overrides,
    }],
  };
}

test('searches by structured entity ID and retains attribution while caching', async () => {
  let calls = 0;
  const lookup = client(async (url, options) => {
    calls += 1;
    const request = new URL(url);
    assert.equal(request.origin, 'https://commons.wikimedia.org');
    assert.equal(request.searchParams.get('gsrsearch'), 'haswbstatement:P180=Q42');
    assert.equal(request.searchParams.get('gsrlimit'), '5');
    assert.equal(options.credentials, 'omit');
    assert.equal(options.referrerPolicy, 'no-referrer');
    assert.ok(options.signal);
    return { ok: true, json: async () => ({ query: { pages: { 1: page() } } }) };
  });
  const image = await lookup('Q42');
  assert.equal(image.artist, 'Example & Co');
  assert.equal(image.license, 'CC BY-SA 4.0');
  assert.equal(image.source, 'https://commons.wikimedia.org/wiki/File:Example.jpg');
  assert.equal((await lookup('Q42')).url, image.url);
  assert.equal(calls, 1);
  await assert.rejects(lookup('Q42 OR cats'));
  assert.equal(calls, 1);
});

test('rejects untrusted URLs, missing attribution and unsupported formats', async () => {
  const lookup = client(async () => ({ ok: true, json: async () => ({ query: { pages: {
    1: page({ thumburl: 'https://upload.wikimedia.org.attacker.test/image.jpg' }),
    2: page({ descriptionurl: 'https://example.org/wiki/File:Example.jpg' }),
    3: page({ extmetadata: { LicenseShortName: { value: 'CC0' } } }),
    4: page({ mime: 'image/svg+xml' }),
  } } }) }));
  assert.equal(await lookup('Q99'), null);
});

test('errors can be retried without caching a failure', async () => {
  let calls = 0;
  const lookup = client(async () => {
    calls += 1;
    if (calls === 1) throw new Error('offline');
    return { ok: true, json: async () => ({ query: { pages: { 1: page() } } }) };
  });
  await assert.rejects(lookup('Q8'));
  assert.equal((await lookup('Q8')).license, 'CC BY-SA 4.0');
  assert.equal(calls, 2);
});

test('name search is sanitized, quoted, bounded and cached separately from IDs', async () => {
  const searches = [];
  const lookup = client(async (url) => {
    searches.push(new URL(url).searchParams.get('gsrsearch'));
    return { ok: true, json: async () => ({ query: { pages: { 1: page() } } }) };
  });
  assert.equal((await lookup.byName(' Q42 ")).* OR filetype:svg ')).license, 'CC BY-SA 4.0');
  await lookup.byName('Q42 OR filetype svg');
  await lookup.byName('Q42');
  await lookup('Q42');
  assert.deepEqual(searches, ['"Q42 OR filetype svg"', '"Q42"', 'haswbstatement:P180=Q42']);
  for (const invalid of ['', '   ', '!!!', 'x'.repeat(121), null, 123]) {
    await assert.rejects(lookup.byName(invalid));
  }
  assert.equal(searches.length, 3);
});

test('name search validates results and retries failures', async () => {
  let calls = 0;
  const lookup = client(async () => {
    calls += 1;
    if (calls === 1) return { ok: false };
    if (calls === 2) return { ok: true, json: async () => ({ error: { code: 'error' } }) };
    return { ok: true, json: async () => ({ query: { pages: {
      1: page({ thumburl: 'https://example.org/image.jpg' }),
      2: page({ mime: 'image/svg+xml' }),
      3: page({ extmetadata: { Artist: { value: 'Artist' } } }),
    } } }) };
  });
  await assert.rejects(lookup.byName('Example'));
  await assert.rejects(lookup.byName('Example'));
  assert.equal(await lookup.byName('Example'), null);
  assert.equal(await lookup.byName('Example'), null);
  assert.equal(calls, 3);
});

test('lookup starts only on user action and follows the current entity', async () => {
  const source = fs.readFileSync(path.join(__dirname, '../components/common/cards.jsx'), 'utf8');
  const start = source.indexOf('const commonsCache =');
  const end = source.indexOf('function CommonsControls', start);
  const searches = [];
  let state = null;
  const context = vm.createContext({ URL, URLSearchParams, AbortSignal,
    useState: () => [state, (value) => { state = value; }],
    fetch: async (url) => {
      searches.push(new URL(url).searchParams.get('gsrsearch'));
      return { ok: true, json: async () => ({ query: { pages: { 1: page() } } }) };
    },
  });
  vm.runInContext(`${source.slice(start, end)}\nthis.useImage = useCommonsImage;`, context);
  const entity = { name: 'Example' };
  let image = context.useImage(entity);
  assert.equal(searches.length, 0);
  const pending = image.load();
  assert.equal(context.useImage(entity).state.status, 'loading');
  await pending;
  image = context.useImage(entity);
  assert.equal(image.state.status, 'ready');
  assert.equal(image.state.image.artist, 'Example & Co');
  assert.equal(context.useImage({ name: 'Another' }).state, null);
  const identified = context.useImage({ name: 'Example', wikidata_id: 'Q42' });
  assert.equal(identified.state, null);
  await identified.load();
  assert.deepEqual(searches, ['"Example"', 'haswbstatement:P180=Q42']);
});

test('cards and communities render opt-in controls without fetching', () => {
  const filename = path.join(__dirname, '../components/common/cards.jsx');
  const localRequire = createRequire(filename);
  const babel = localRequire('next/dist/compiled/babel/bundle.js');
  const code = babel.core().transformSync(fs.readFileSync(filename, 'utf8'), {
    filename, babelrc: false, configFile: false,
    presets: [[babel.presetReact(), { runtime: 'automatic' }]],
    plugins: [babel.pluginTransformModulesCommonjs()],
  }).code;
  const module = { exports: {} };
  const context = vm.createContext({ module, exports: module.exports, require: localRequire, URL, URLSearchParams, AbortSignal,
    fetch: () => { throw new Error('Unexpected network request'); } });
  vm.runInContext(`${code}\nmodule.exports.CommonsControls = CommonsControls;`, context);
  const React = localRequire('react');
  const { renderToStaticMarkup } = localRequire('react-dom/server');
  const entity = { name: 'Example', wikidata_id: 'Q42' };
  const document = renderToStaticMarkup(React.createElement(module.exports.DocumentCard, {
    item: { title: 'Report', main_entity: entity }, onSelect: () => {},
  }));
  assert.match(document, /Load Commons image for Example/);
  assert.match(document, /Report/);
  const community = renderToStaticMarkup(React.createElement(module.exports.CommunityImage, { entity }));
  assert.match(community, /Load Commons image for Example/);
  const storedEntity = { name: 'Example', image_url: 'https://example.test/entity.jpg' };
  const entityCard = renderToStaticMarkup(React.createElement(module.exports.EntityCard, { item: storedEntity, onSelect: () => {} }));
  assert.match(entityCard, /https:\/\/example\.test\/entity\.jpg/);
  const storedCommunity = renderToStaticMarkup(React.createElement(module.exports.CommunityImage, { entity: storedEntity }));
  assert.match(storedCommunity, /https:\/\/example\.test\/entity\.jpg/);
  const cluster = renderToStaticMarkup(React.createElement(module.exports.CommunityCard, {
    item: { id: 3, title: 'Example cluster', size: 2, main_entity: storedEntity }, selected: true, onSelect: () => {},
  }));
  assert.match(cluster, /Example cluster/);
  assert.match(cluster, /2 entities/);
  assert.match(cluster, /aria-pressed="true"/);
  assert.match(cluster, /https:\/\/example\.test\/entity\.jpg/);
  let selected = null;
  const clusterElement = module.exports.CommunityCard({ item: { id: 3, size: 2 }, selected: false, onSelect: (id) => { selected = id; } });
  clusterElement.props.children[1].props.onClick();
  assert.equal(selected, '3');
  const unsafeEntity = renderToStaticMarkup(React.createElement(module.exports.EntityCard, { item: { name: 'Unsafe', image_url: 'http://example.test/image.jpg' }, onSelect: () => {} }));
  assert.doesNotMatch(unsafeEntity, /http:\/\/example\.test/);
  const unknown = renderToStaticMarkup(React.createElement(module.exports.CommunityImage, { entity: { name: 'Unknown' } }));
  assert.match(unknown, /Search Commons for Unknown/);
  const invalid = renderToStaticMarkup(React.createElement(module.exports.CommunityImage, { entity: { name: '!!!' } }));
  assert.doesNotMatch(invalid, /Search Commons/);
  const credit = renderToStaticMarkup(React.createElement(module.exports.CommonsControls, {
    entity: { name: 'Unknown' }, lookup: { name: 'Unknown', state: { status: 'ready', image: {
      source: 'https://commons.wikimedia.org/wiki/File:Example.jpg', artist: 'Example', license: 'CC BY-SA 4.0',
    } } },
  }));
  assert.match(credit, /Search result for Unknown/);
  assert.match(credit, /Example.*CC BY-SA 4\.0.*Commons/);
  assert.doesNotMatch(credit, /Depicts|verified/i);

  const failed = renderToStaticMarkup(React.createElement(module.exports.DocumentCard, {
    item: { title: 'Failed report', status: 'failed', error: 'Vector indexing failed: <unsafe>' }, onSelect: () => {},
  }));
  assert.match(failed, /Ingestion failed/);
  assert.match(failed, /Vector indexing failed: &lt;unsafe&gt;/);
  const docx = renderToStaticMarkup(React.createElement(module.exports.DocumentCard, {
    item: { title: 'Untitled document.docx', media_type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' }, onSelect: () => {},
  }));
  assert.match(docx, /DOCX document cover/);
  assert.match(docx, /document-cover-docx/);
  const legacy = renderToStaticMarkup(React.createElement(module.exports.IngestionFailure, {
    item: { status: 'failed', error: 'Ingestion failed' },
  }));
  assert.match(legacy, /Failure details were not recorded/);
  const completed = renderToStaticMarkup(React.createElement(module.exports.IngestionFailure, {
    item: { status: 'completed', error: null },
  }));
  assert.equal(completed, '');
});

test('ingestion progress reflects known, unknown, pending and completed stages', () => {
  const filename = path.join(__dirname, '../components/common/cards.jsx');
  const localRequire = createRequire(filename);
  const babel = localRequire('next/dist/compiled/babel/bundle.js');
  const code = babel.core().transformSync(fs.readFileSync(filename, 'utf8'), {
    filename, babelrc: false, configFile: false,
    presets: [[babel.presetReact(), { runtime: 'automatic' }]],
    plugins: [babel.pluginTransformModulesCommonjs()],
  }).code;
  const module = { exports: {} };
  vm.runInNewContext(code, { module, exports: module.exports, require: localRequire, URL, URLSearchParams, AbortSignal });
  const states = (item) => Array.from(module.exports.ingestionProgress(item), (step) => `${step.stage}:${step.state}`);
  assert.deepEqual(states({ status: 'processing', ingestion_stage: 'extracting' }), ['preparing:completed', 'deduplicating:completed', 'chunking:completed', 'extracting:processing', 'indexing:waiting', 'saving:waiting']);
  assert.deepEqual(states({ status: 'failed', ingestion_stage: 'indexing' }), ['preparing:completed', 'deduplicating:completed', 'chunking:completed', 'extracting:completed', 'indexing:failed', 'saving:waiting']);
  assert.ok(states({ status: 'failed', ingestion_stage: null }).every((step) => step.endsWith(':waiting')));
  assert.ok(states({ status: 'pending', ingestion_stage: null }).every((step) => step.endsWith(':waiting')));
  assert.ok(states({ status: 'completed' }).every((step) => step.endsWith(':completed')));
  const React = localRequire('react');
  const { renderToStaticMarkup } = localRequire('react-dom/server');
  const legacy = renderToStaticMarkup(React.createElement(module.exports.IngestionProgress, { item: { status: 'failed' } }));
  assert.match(legacy, /Failure stage unknown/);
  assert.doesNotMatch(legacy, />completed</);
});