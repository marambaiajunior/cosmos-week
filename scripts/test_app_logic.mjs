// Offline regression checks for application logic; no browser or live services.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';

const source = await readFile(new URL('../assets/js/app.js', import.meta.url), 'utf8');
const bookSource = await readFile(new URL('../assets/js/book.js', import.meta.url), 'utf8');
let passed = 0;

function element() {
  const attrs = new Map();
  const classes = new Set();
  return {
    dataset: {}, value: '', innerHTML: '', textContent: '', style: {}, listeners: new Map(),
    classList: {
      add: (...names) => names.forEach(name => classes.add(name)),
      remove: (...names) => names.forEach(name => classes.delete(name)),
      contains: name => classes.has(name),
      toggle(name, force = !classes.has(name)) { if (force) classes.add(name); else classes.delete(name); return force; },
    },
    setAttribute(name, value) { attrs.set(name, String(value)); },
    getAttribute(name) { return attrs.get(name) ?? null; },
    removeAttribute(name) { attrs.delete(name); },
    addEventListener(name, fn) { this.listeners.set(name, [...(this.listeners.get(name) || []), fn]); },
    appendChild() {}, insertAdjacentElement() {}, focus() {},
    querySelector() { return null; }, querySelectorAll() { return []; },
  };
}

function runtime({ brokenStorage = false } = {}) {
  const nodes = new Map();
  const listeners = new Map();
  const requests = [];
  const memory = new Map();
  const location = { pathname: '/', search: '', hash: '', href: 'https://www.cosmosweek.com/', origin: 'https://www.cosmosweek.com', reload() {}, assign() {} };
  const document = {
    readyState: 'loading', title: '', body: element(), documentElement: element(),
    addEventListener(type, fn) { listeners.set(type, [...(listeners.get(type) || []), fn]); },
    getElementById(id) { if (!nodes.has(id)) nodes.set(id, element()); return nodes.get(id); },
    querySelector() { return null; }, querySelectorAll() { return []; },
    createElement(tag) {
      const node = element();
      if (tag === 'textarea') Object.defineProperty(node, 'value', { get: () => node.innerHTML });
      if (tag === 'div') Object.defineProperty(node, 'textContent', { get: () => node.innerHTML.replace(/<[^>]*>/g, '') });
      return node;
    },
  };
  const storage = {
    getItem(key) { if (brokenStorage) throw new Error('Storage denied'); return memory.get(key) || null; },
    setItem(key, value) { if (brokenStorage) throw new Error('Storage denied'); memory.set(key, value); },
  };
  const context = vm.createContext({
    console, document, location, URL, URLSearchParams, AbortController, CSS: { escape: String },
    localStorage: storage, sessionStorage: storage, navigator: {},
    setTimeout, clearTimeout, requestAnimationFrame: fn => fn(),
    history: { state: null, replaceState() {}, pushState() {} },
    addEventListener() {}, scrollTo() {}, matchMedia: () => ({ matches: false }),
    fetch: async url => { requests.push(url); throw new Error('Offline'); },
  });
  context.window = context;
  vm.runInContext(source, context);
  return { context, nodes, requests, document, listeners, run: code => vm.runInContext(code, context) };
}

async function check(name, fn) {
  await fn();
  passed += 1;
  console.log(`PASS ${name}`);
}

await check('blocked storage does not prevent startup or language selection', () => {
  const env = runtime({ brokenStorage: true });
  env.run('applyUIStrings = () => {}; rerenderCurrentView = () => {}; syncCurrentRouteUrl = () => {};');
  return env.run("setLanguage('en')").then(() => assert.equal(env.run('currentLang'), 'en'));
});

await check('returning visitors fetch the current edition even with cached stories', async () => {
  const env = runtime();
  env.run("DB = [{slug:'old-story',title:'Old',publishedIso:'2026-01-01'}];");
  let calls = 0;
  env.context.fetch = async () => { calls += 1; return { ok: true, json: async () => [{ slug: 'new-story', title: 'New', publishedIso: '2026-09-07' }] }; };
  await Promise.all([env.run('ensureSummaryFeedLoaded()'), env.run('ensureSummaryFeedLoaded()')]);
  assert.equal(calls, 1);
  assert.equal(env.run('DB[0].slug'), 'new-story');
  assert.equal(env.run('fullArchiveLoaded'), false);
});

await check('refresh failures remain failures instead of claiming success', async () => {
  const env = runtime();
  await assert.rejects(env.run('ensureSummaryFeedLoaded(true)'));
  assert.equal(env.run('summaryFeedLoaded'), false);
});

await check('archive failure is reported and retry can recover', async () => {
  const env = runtime();
  await env.run('ensureFullArchiveLoaded()');
  assert.equal(env.run('fullArchiveLoaded'), false);
  assert.equal(env.run('archiveLoadFailed'), true);
  assert.match(env.run('archiveStatusMarkup()'), /Tentar novamente/);
  env.context.fetch = async () => ({ ok: true, json: async () => [{ slug: 'recovered', title: 'Recovered' }] });
  await env.run('ensureFullArchiveLoaded()');
  assert.equal(env.run('fullArchiveLoaded'), true);
  assert.equal(env.run('archiveLoadFailed'), false);
});

await check('Portuguese article body does not satisfy an English article request', () => {
  const env = runtime();
  env.run("var article = {body:'p'.repeat(200),body_pt:'p'.repeat(200)};");
  assert.equal(env.run("articleHasBody(article, 'pt')"), true);
  assert.equal(env.run("articleHasBody(article, 'en')"), false);
});

await check('navigation away invalidates a pending article response', () => {
  const env = runtime();
  const token = env.run('articleNavigationToken');
  env.run("activatePage('home')");
  assert.equal(env.run('articleNavigationToken'), token + 1);
});

await check('search loads the complete archive and renders only a page of results', async () => {
  const env = runtime();
  env.run('markNav = () => {}; updateMetaStatic = () => {}; cardMarkup = post => `<article>${post.slug}</article>`;');
  env.context.fetch = async () => ({ ok: true, json: async () => Array.from({ length: 100 }, (_, i) => ({ slug: `star-${i}`, title: 'Estrela distante' })) });
  env.run("renderSearch('estrela')");
  await env.run('ensureFullArchiveLoaded()');
  await Promise.resolve();
  assert.equal(env.run('currentSearchResults.length'), 100);
  assert.equal((env.nodes.get('searchGrid').innerHTML.match(/<article>/g) || []).length, 30);
  assert.equal(env.nodes.get('searchLoadMore').hidden, false);
  assert.match(env.nodes.get('searchLoadMore').textContent, /70/);
});

function listRuntime() {
  const env = runtime();
  env.run(`
    DB = Array.from({length: 80}, (_, i) => ({slug: 'star-' + i, title: 'Estrela distante', cat: 'Astronomia'}));
    fullArchiveLoaded = true;
    applyUIStrings = updateMetaStatic = renderTopicNav = () => {};
    visualCardMarkup = cardMarkup = compactMarkup = post => '<article>' + post.slug + '</article>';
    history.replaceState = state => { history.state = state; };
  `);
  env.context.scrollY = 2300;
  env.context.scrollTo = ({ top }) => { env.context.lastScroll = top; };
  return env;
}

await check('Back restores the expanded search and a new query starts at page one', async () => {
  const { run, context, document, nodes } = listRuntime();
  const lookup = document.getElementById.bind(document);
  document.getElementById = id => id === 'searchLoadMore' ? nodes.get(id) || null : lookup(id);
  const grid = lookup('searchGrid');
  grid.insertAdjacentElement = (_, node) => nodes.set(node.id, node);
  context.location.search = '?q=estrela';
  await run('parseRoute()');
  nodes.get('searchLoadMore').listeners.get('click')[0]();
  assert.match(grid.innerHTML, /star-59</);
  run("storeCurrentScrollInHistory(); activatePage('article')");
  await run('parseRoute({historyNavigation:true})');
  assert.match(grid.innerHTML, /star-59</);
  assert.equal(context.lastScroll, 2300);
  run("renderSearch('distante')");
  assert.equal((grid.innerHTML.match(/<article>/g) || []).length, 30);
});

await check('Back restores the selected archive topic and expanded list', async () => {
  const { run, context, nodes } = listRuntime();
  context.location.pathname = '/arquivo/';
  await run('parseRoute()');
  run("setCategory('Astronomia'); loadMoreArchive()");
  assert.match(nodes.get('archiveList').innerHTML, /star-63</);
  run("storeCurrentScrollInHistory(); activatePage('article'); currentCategory = 'all'");
  await run('parseRoute({historyNavigation:true})');
  assert.equal(run('currentCategory'), 'Astronomia');
  assert.match(nodes.get('archiveList').innerHTML, /star-63</);
  assert.equal(context.lastScroll, 2300);
  run("setCategory('all')");
  assert.equal((nodes.get('archiveList').innerHTML.match(/<article>/g) || []).length, 30);
});

await check('the current edition survives archive loads without retaining obsolete cached slugs', async () => {
  const env = runtime();
  env.run("DB = [{slug:'gone',title:'Stale',publishedIso:'2026-11-10'}]");
  const edition = [{slug:'featured',title:'Current edition',publishedIso:'2026-01-01',sub:'Deck'}];
  const history = Array.from({ length: 110 }, (_, i) => ({
    slug: 'archive-' + i, title: 'News', publishedIso: new Date(Date.UTC(2026, 5, 30 - i)).toISOString(),
  }));
  env.context.fetch = async () => ({ ok: true, json: async () => edition });
  await env.run('ensureSummaryFeedLoaded()');
  assert.equal(env.run('DB.length'), 1);
  env.context.fetch = async () => ({ ok: true, json: async () => [...history, {slug:'featured'}] });
  await env.run('ensureFullArchiveLoaded()');
  assert.equal(env.run('DB.length'), 100);
  assert.equal(env.run("DB.find(p => p.slug === 'featured').sub"), 'Deck');
  assert.ok(env.run("DB.some(p => p.slug === 'archive-98')"));
  assert.ok(!env.run("DB.some(p => p.slug === 'archive-99')"));
  env.context.fetch = async () => { throw new Error('Offline'); };
  await assert.rejects(env.run('ensureSummaryFeedLoaded(true)'));
  await env.run('ensureFullArchiveLoaded(true)');
  assert.equal(env.run('DB.length'), 100);
  env.context.fetch = async () => ({ ok: true, json: async () => history.slice(0, 5) });
  await env.run('ensureFullArchiveLoaded(true)');
  assert.equal(env.run('DB.length'), 6);
  assert.ok(!env.run("DB.some(p => p.slug === 'archive-98')"));
});

await check('refresh rotates the edition and archive together while keeping historical cards out of the lead', async () => {
  const env = runtime();
  let edition = [{slug:'previous',title:'Previous'}];
  let archive = [...edition, {slug:'retired',title:'Retired'}];
  env.context.fetch = async url => ({ok:true, json:async () => url.includes('archive') ? archive : edition});
  await env.run('ensureSummaryFeedLoaded()');
  await env.run('ensureFullArchiveLoaded()');
  assert.equal(env.run('filteredRegularPosts().length'), 1);
  edition = [{slug:'fresh',title:'New'}];
  archive = [...edition, {slug:'previous',title:'Previous'}];
  await env.run('ensureSummaryFeedLoaded(true)');
  assert.equal(env.run('filteredRegularPosts()[0].slug'), 'fresh');
  assert.equal(env.run('DB.length'), 2);
  assert.ok(env.run("DB.some(p => p.slug === 'previous')"));
  assert.ok(!env.run("DB.some(p => p.slug === 'retired')"));
});

await check('reading in Portuguese preserves measurements and removes old highlight labels', () => {
  const env = runtime();
  env.run("currentLang='pt'; var testStory = {highlights_pt:['Em foco: Às 12:30, o sinal durou 3,5 ms.', 'Leitura editorial: veja a fonte.']}");
  assert.deepEqual(JSON.parse(env.run("JSON.stringify(listFor(testStory, 'highlights'))")), ['Às 12:30, o sinal durou 3,5 ms.']);
  assert.equal(env.run("textFor({title_pt:'A massa é de 1,5 kg'}, 'title')"), 'A massa é de 1,5 kg');
});

await check('feed text cannot become markup in headline cards', () => {
  const env = runtime();
  const card = env.run("cardMarkup({slug:'safe',title:'<img src=x onerror=alert(1)>',cat:'Astronomia',source:'Source'})");
  assert.match(card, /&lt;img/);
  assert.doesNotMatch(card, /<h3[^>]*><img/);
});

await check('book script does not attach a second menu handler on portal pages', () => {
  const env = runtime();
  env.document.body.dataset.cwPage = 'home';
  const before = env.listeners.get('DOMContentLoaded')?.length || 0;
  vm.runInContext(bookSource, env.context);
  const callbacks = env.listeners.get('DOMContentLoaded').slice(before);
  callbacks.forEach(fn => fn());
  assert.equal(env.nodes.get('mobileNavToggle')?.listeners.get('click')?.length || 0, 0);
});

await check('compact archive preserves every field in both languages', async () => {
  const env = runtime();
  const original = JSON.parse(await readFile(new URL('../assets/data/archive-index.json', import.meta.url), 'utf8'));
  const packed = JSON.parse(await readFile(new URL('../assets/data/archive-compact.json', import.meta.url), 'utf8'));
  env.context.packed = packed;
  assert.deepEqual(JSON.parse(env.run('JSON.stringify(decodeArchiveFeed(packed))')), original);
  env.context.fetch = async () => ({ ok: true, json: async () => packed });
  await env.run('ensureFullArchiveLoaded()');
  assert.equal(env.run('fullArchiveLoaded'), true);
  assert.ok(env.run('DB.length') > 0);
});

await check('malformed compact archives fail visibly and remain retryable', async () => {
  const env = runtime();
  for (const payload of [
    { version: 2, columns: [], dictionary: [], rows: [] },
    { version: 1, columns: ['slug'], dictionary: ['star'], rows: [[8]] },
    { version: 1, columns: ['slug'], dictionary: ['star'], rows: [[]] },
    { version: 1, columns: ['slug', '__proto__'], dictionary: [], rows: [] },
  ]) {
    env.context.fetch = async () => ({ ok: true, json: async () => payload });
    await env.run('ensureFullArchiveLoaded()');
    assert.equal(env.run('archiveLoadFailed'), true);
    assert.equal(env.run('fullArchiveLoaded'), false);
  }
});

await check('lead story rotates every 3 hours across coverage areas', () => {
  const env = runtime();
  const areas = ['Astrofísica', 'Física', 'Astronomia', 'Química', 'Biologia', 'Cosmologia', 'Exoplanetas', 'Ciências da Terra'];
  const posts = areas.flatMap((cat, areaIndex) => [0, 1].map(n => ({
    slug: `${areaIndex}-${n}`, cat,
    publishedIso: new Date(Date.UTC(2026, 11, 17 - n, 12)).toISOString(),
    score: 50,
  })));
  env.context.posts = posts;
  const picked = JSON.parse(env.run('JSON.stringify(Array.from({length: 16}, (_, w) => pickLeadPost(posts, w).slug))'));
  // One full cycle visits every area once, newest story of each area first.
  assert.deepEqual(picked.slice(0, 8), areas.map((_, i) => `${i}-0`));
  // The next cycle advances to the second story of each area.
  assert.deepEqual(picked.slice(8), areas.map((_, i) => `${i}-1`));
  // The window only changes on 3-hour boundaries.
  const start = Date.UTC(2026, 11, 17, 15, 0, 0);
  assert.equal(env.run(`leadRotationWindow(${start})`), env.run(`leadRotationWindow(${start + 3 * 3600000 - 1})`));
  assert.equal(env.run(`leadRotationWindow(${start + 3 * 3600000})`), env.run(`leadRotationWindow(${start})`) + 1);
});

await check('lead rotation skips areas without stories in the edition', () => {
  const env = runtime();
  env.context.posts = [
    { slug: 'bio', cat: 'Biologia', publishedIso: '2026-12-17T12:00:00Z', score: 50 },
    { slug: 'astro', cat: 'Astrofísica', publishedIso: '2026-12-17T12:00:00Z', score: 50 },
  ];
  // Window 1 targets Física, which is absent, so it falls forward to Biologia.
  assert.equal(env.run('pickLeadPost(posts, 1).slug'), 'bio');
  assert.equal(env.run('pickLeadPost([], 1)'), null);
});

console.log(`Application logic: ${passed} regression cases passed.`);
