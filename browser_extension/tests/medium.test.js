import { installEvents, assertRecord, settleEvents } from "./helpers.js";
import assert from "node:assert/strict";
import test from "node:test";
import vm from "node:vm";
import { readFile } from "node:fs/promises";

const sources = await Promise.all(["selectors.js", "content.js"].map(name =>
  readFile(new URL(`../adapters/medium/${name}`, import.meta.url), "utf8")));


function fixture() {
  let now = 0;
  let tick;
  let bodyReads = 0;
  const logs = [];
  const infos = [];
  const gates = [];
  const prompts = [];
  const settings = { adapters: { medium: true } };
  const blocks = ["Paragraph one", "Paragraph two", "const x = 1;"].map(text => ({
    get innerText() { bodyReads++; return text; },
    parentElement: { closest: () => null }, getClientRects: () => [{}],
  }));
  const section = { querySelectorAll: () => blocks };
  const heading = { textContent: "Article title", innerText: "Article title", closest: () => section };
  const context = vm.createContext({
    URL, Date: class extends Date { static now() { return now; } },
    location: { href: "https://medium.com/@author/article-123456789abc" },
    console: { log: (...args) => { assertRecord(args[1], "medium", "item"); logs.push(args); }, info: (...args) => infos.push(args) },
    document: {
      hidden: false,
      querySelector: selector => selector.includes("canonical") ? null : heading,
      querySelectorAll: selector => selector.includes("post_regwall") ? gates : prompts,
      addEventListener: () => {},
    },
    window: { addEventListener: () => {} },
    SecondBrainEvents: { getSettings: async () => settings },
    SecondBrainLogger: { warn: () => {} },
    setInterval: fn => { tick = fn; },
  });
  installEvents(context, settings);
  sources.forEach(source => vm.runInContext(source, context));
  const settle = () => settleEvents(context);
  const advance = async () => { now += 2500; tick(); await settle(); };
  const prompt = text => ({ textContent: text, closest: () => null, getClientRects: () => [{}] });
  return { context, settings, blocks, gates, prompts, prompt, logs, infos, settle, advance, bodyReads: () => bodyReads };
}


test("full article logs paragraph/code text once after settling", async () => {
  const f = fixture(); await f.settle();
  assert.equal(f.logs.length, 0);
  await f.advance();
  assert.equal(f.logs.length, 1);
  assert.equal(f.logs[0][1].data.content, "Paragraph one\n\nParagraph two\n\nconst x = 1;");
  assert.equal(f.logs[0][1].data.title, "Article title");
  await f.advance();
  assert.equal(f.logs.length, 1);
});


test("regwall outside article skips the story without reading even preview text", async () => {
  const f = fixture();
  f.gates.push({ getClientRects: () => [{}] });
  await f.settle(); await f.advance();
  assert.equal(f.logs.length, 0);
  assert.equal(f.bodyReads(), 0);
  assert.equal(f.context.SecondBrainMedium.readArticle(), null);
  assert.equal(f.bodyReads(), 0);
});


test("full-story account prompt blocks; ordinary subscriptions and membership labels do not", async () => {
  const f = fixture();
  f.prompts.push(f.prompt("Create an account to read\u00a0the\u00a0full\u00a0story."));
  await f.settle(); await f.advance();
  assert.equal(f.bodyReads(), 0);
  f.prompts.splice(0, 1, f.prompt("Subscribe"), f.prompt("Member-only story"));
  await f.advance(); await f.advance();
  assert.equal(f.logs.length, 1);
});


test("late gate during loading prevents capture", async () => {
  const f = fixture(); await f.settle();
  f.gates.push({ getClientRects: () => [{}] });
  await f.advance();
  assert.equal(f.logs.length, 0);
  assert.equal(f.bodyReads(), 0);
});


test("disabled adapter and hidden tab do not extract body text", async () => {
  const f = fixture();
  f.settings.adapters.medium = false;
  await f.settle(); await f.advance();
  assert.equal(f.bodyReads(), 0);
  f.settings.adapters.medium = true;
  f.context.document.hidden = true;
  await f.advance();
  assert.equal(f.bodyReads(), 0);
});


test("article route changes reset deduplication and feed pages are ignored", async () => {
  const f = fixture(); await f.settle(); await f.advance();
  f.context.location.href = "https://medium.com/";
  await f.advance();
  assert.equal(f.logs.length, 1);
  f.context.location.href = "https://medium.com/@author/another-abcdef123456";
  await f.advance(); await f.advance();
  assert.equal(f.logs.length, 2);
  assert.equal(f.logs[1][1].data.articleId, "abcdef123456");
  vm.runInContext(sources[1], f.context);
  await f.advance();
  assert.equal(f.logs.length, 2);
});
