import { installEvents, assertRecord, settleEvents } from "./helpers.js";
import assert from "node:assert/strict";
import test from "node:test";
import vm from "node:vm";
import { readFile } from "node:fs/promises";

const sources = await Promise.all(["selectors.js", "content.js"].map(name =>
  readFile(new URL(`../adapters/google_docs/${name}`, import.meta.url), "utf8")));


function fixture() {
  const logs = [];
  const warnings = [];
  const requests = [];
  const listeners = {};
  const settings = { adapters: { google_docs: true } };
  let tick;
  let responder = async () => ({ ok: true, headers: { get: () => "text/plain; charset=utf-8" }, text: async () => "First line\nSecond line" });
  const context = vm.createContext({
    URL, AbortController,
    location: { href: "https://docs.google.com/document/d/doc_123/edit?tab=t.0" },
    document: {
      hidden: false,
      querySelector: selector => selector === ".docs-title-input" ? { value: "Document title" } : {},
      addEventListener: (name, handler) => { listeners[name] = handler; },
    },
    window: { addEventListener: (name, handler) => { listeners[name] = handler; } },
    console: { log: (...args) => { assertRecord(args[1], "google_docs", "item"); logs.push(args); }, info: () => {} },
    SecondBrainEvents: { getSettings: async () => settings },
    SecondBrainLogger: { warn: (...args) => warnings.push(args) },
    setTimeout: () => 1, clearTimeout: () => {},
    setInterval: (handler) => { tick = handler; },
    fetch: async (url, options) => { requests.push({ url, options }); return responder(); },
  });
  installEvents(context, settings);
  sources.forEach(source => vm.runInContext(source, context));
  const settle = () => settleEvents(context);
  return { context, logs, warnings, requests, settings, listeners, settle, tick: () => tick(), respond: fn => { responder = fn; } };
}


test("exports selected tab once with same-origin credentials and prints saved content", async () => {
  const f = fixture();
  await f.settle();
  assert.equal(f.requests.length, 1);
  assert.equal(f.requests[0].url, "https://docs.google.com/document/d/doc_123/export?format=txt&tab=t.0");
  assert.equal(f.requests[0].options.credentials, "same-origin");
  assert.equal(f.logs[0][1].data.title, "Document title");
  assert.equal(f.logs[0][1].data.content, "First line\nSecond line");
  assert.equal(f.logs[0][1].data.source, "saved_text_export");
  f.tick(); await f.settle();
  assert.equal(f.requests.length, 1);
});


test("navigation during export discards stale content and captures the next document", async () => {
  const f = fixture();
  let resolve;
  f.respond(() => new Promise(done => { resolve = done; }));
  await f.settle();
  f.context.location.href = "https://docs.google.com/document/d/next_doc/edit";
  f.tick();
  assert.equal(f.requests[0].options.signal.aborted, true);
  resolve({ ok: true, headers: { get: () => "text/plain" }, text: async () => "Outdated" });
  await f.settle();
  assert.equal(f.logs.length, 0);
  f.respond(async () => ({ ok: true, headers: { get: () => "text/plain" }, text: async () => "Current" }));
  f.tick(); await f.settle();
  assert.equal(f.logs[0][1].data.content, "Current");
});


test("disabled adapter and hidden page make no export requests", async () => {
  const f = fixture();
  f.settings.adapters.google_docs = false;
  await f.settle();
  assert.equal(f.requests.length, 0);
  f.settings.adapters.google_docs = true;
  f.context.document.hidden = true;
  f.tick(); await f.settle();
  assert.equal(f.requests.length, 0);
  f.context.document.hidden = false;
  f.listeners.visibilitychange(); await f.settle();
  assert.equal(f.logs.length, 1);
});


test("HTML login/error responses are rejected and are not repeatedly fetched", async () => {
  const f = fixture();
  f.respond(async () => ({ ok: true, headers: { get: () => "text/html" }, text: async () => "Login" }));
  await f.settle();
  assert.equal(f.logs.length, 0);
  assert.equal(f.warnings.length, 1);
  f.tick(); await f.settle();
  assert.equal(f.requests.length, 1);
});


test("context excludes other sites and export pages, and preserves account and tab", async () => {
  const f = fixture();
  await f.settle();
  const api = f.context.SecondBrainGoogleDocs;
  f.context.location.href = "https://docs.google.com/document/u/2/d/abc-def/edit?tab=t.two";
  const context = api.documentContext();
  assert.equal(api.exportUrl(context), "https://docs.google.com/document/d/abc-def/export?format=txt&tab=t.two&authuser=2");
  for (const href of ["https://example.com/document/d/abc/edit", "https://docs.google.com/document/d/abc/export", "https://docs.google.com/spreadsheets/d/abc/edit"]) {
    f.context.location.href = href;
    assert.equal(api.documentContext(), null);
  }
  const count = f.requests.length;
  vm.runInContext(sources[1], f.context);
  await f.settle();
  assert.equal(f.requests.length, count);
});
