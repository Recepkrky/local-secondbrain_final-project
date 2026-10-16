import { installEvents, assertRecord, settleEvents } from "./helpers.js";
import assert from "node:assert/strict";
import test from "node:test";
import vm from "node:vm";
import { readFile } from "node:fs/promises";

const sources = await Promise.all(["selectors.js", "content.js"].map(name =>
  readFile(new URL(`../adapters/arxiv/${name}`, import.meta.url), "utf8")));


function fixture() {
  const logs = [];
  const settings = { adapters: { arxiv: true } };
  const elements = new Map();
  let tick;
  const labeled = text => ({
    textContent: text,
    cloneNode() {
      let content = text;
      return { get textContent() { return content; }, querySelectorAll: () => [{ remove: () => { content = content.replace(/^(Title|Abstract):/, ""); } }] };
    },
  });
  elements.set('h1.title', labeled('Title: Example paper'));
  elements.set('blockquote.abstract', labeled('Abstract: First sentence.\nSecond sentence.'));
  elements.set('meta[name="citation_title"]', { content: 'Example paper' });
  elements.set('meta[name="citation_abstract"]', { content: 'An abstract with $x^2$.' });
  const context = vm.createContext({
    URL, location: { href: "https://arxiv.org/abs/1706.03762v7" },
    document: { hidden: false, querySelector: s => elements.get(s), addEventListener: () => {} },
    window: { addEventListener: () => {} },
    console: { log: (...args) => { assertRecord(args[1], "arxiv", "item"); logs.push(args); }, info: () => {} },
    SecondBrainEvents: { getSettings: async () => settings },
    SecondBrainLogger: { warn: () => {} },
    setInterval: fn => { tick = fn; },
  });
  installEvents(context, settings);
  sources.forEach(source => vm.runInContext(source, context));
  const settle = () => settleEvents(context);
  return { context, logs, settings, elements, settle, tick: () => tick() };
}


test("abstract page logs title and source abstract once", async () => {
  const f = fixture(); await f.settle();
  assert.equal(f.logs[0][1].data.title, 'Example paper');
  assert.equal(f.logs[0][1].data.abstract, 'An abstract with $x^2$.');
  assert.equal(f.logs[0][1].data.paperId, '1706.03762v7');
  f.tick(); await f.settle();
  assert.equal(f.logs.length, 1);
});


test("DOM fallback removes only descriptor labels without modifying the page", async () => {
  const f = fixture();
  f.elements.delete('meta[name="citation_title"]');
  f.elements.delete('meta[name="citation_abstract"]');
  await f.settle();
  assert.equal(f.logs[0][1].data.title, 'Example paper');
  assert.equal(f.logs[0][1].data.abstract, 'First sentence. Second sentence.');
  assert.equal(f.elements.get('h1.title').textContent, 'Title: Example paper');
});


test("old-style and versioned IDs work; PDFs, HTML papers, lists and other hosts do not", async () => {
  const f = fixture(); await f.settle();
  const api = f.context.SecondBrainArxiv;
  for (const id of ['hep-th/9901001v2', '2301.1234', '2610.13949']) {
    f.context.location.href = `https://arxiv.org/abs/${id}`;
    assert.equal(api.paperContext().paperId, id);
  }
  for (const href of ['https://arxiv.org/pdf/1706.03762', 'https://arxiv.org/html/1706.03762', 'https://arxiv.org/list/cs/new', 'https://example.com/abs/1706.03762', 'https://arxiv.org/abs/invalid']) {
    f.context.location.href = href;
    assert.equal(api.paperContext(), null);
  }
});


test("disabled and background pages do not log; missing abstracts wait until available", async () => {
  const f = fixture();
  f.settings.adapters.arxiv = false;
  await f.settle();
  assert.equal(f.logs.length, 0);
  f.settings.adapters.arxiv = true;
  f.context.document.hidden = true;
  f.tick(); await f.settle();
  assert.equal(f.logs.length, 0);
  f.context.document.hidden = false;
  const abstract = f.elements.get('blockquote.abstract');
  f.elements.delete('blockquote.abstract');
  f.tick(); await f.settle();
  assert.equal(f.logs.length, 0);
  f.elements.set('blockquote.abstract', abstract);
  f.tick(); await f.settle();
  assert.equal(f.logs.length, 1);
});


test("navigation resets capture and duplicate injection adds no logs", async () => {
  const f = fixture(); await f.settle();
  f.context.location.href = 'https://arxiv.org/abs/2610.13949';
  f.tick(); await f.settle();
  assert.equal(f.logs.length, 2);
  vm.runInContext(sources[1], f.context);
  await f.settle();
  assert.equal(f.logs.length, 2);
});


test("new arXiv revisions keep the same item identity", async () => {
  const f = fixture(); await f.settle();
  const first = f.logs[0][1];
  f.context.location.href = "https://arxiv.org/abs/1706.03762v8";
  f.tick(); await f.settle();
  const revision = f.logs[1][1];
  assert.equal(first.itemId, revision.itemId);
  assert.notEqual(first.id, revision.id);
});
