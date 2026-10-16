import { installEvents, assertRecord, settleEvents } from "./helpers.js";
import assert from "node:assert/strict";
import test from "node:test";
import vm from "node:vm";
import { readFile } from "node:fs/promises";

const sources = await Promise.all(["selectors.js", "content.js"].map(name =>
  readFile(new URL(`../adapters/gmail/${name}`, import.meta.url), "utf8")));


function fixture() {
  const listeners = {};
  const logs = [];
  const timers = [];
  const settings = { adapters: { gmail: true } };
  const messages = [];
  let mutation;
  const context = vm.createContext({
    Map, Set, WeakSet, innerHeight: 1000, innerWidth: 1000,
    location: { hash: "#inbox/thread1", href: "https://mail.google.com/mail/u/0/#inbox/thread1" },
    document: {
      hidden: false, body: {},
      addEventListener: (name, fn) => { listeners[name] = fn; },
      querySelector: (selector) => selector.includes("Google Account")
        ? { getAttribute: () => "Google Account: Me (me@example.com)" }
        : { innerText: "Thread subject" },
      querySelectorAll: () => messages,
    },
    window: { addEventListener: (name, fn) => { listeners[name] = fn; } },
    console: { log: (...args) => { assertRecord(args[1], "gmail", args[1].type === "email_send_clicked" ? "event" : "item"); logs.push(args); }, info: () => {} },
    SecondBrainEvents: { getSettings: async () => settings },
    SecondBrainLogger: { warn: () => {} },
    setTimeout: (fn) => { timers.push(fn); return timers.length; },
    MutationObserver: class { constructor(fn) { mutation = fn; } observe() {} },
    IntersectionObserver: class { observe() {} disconnect() {} },
  });
  installEvents(context, settings);
  sources.forEach(source => vm.runInContext(source, context));
  const selectors = context.SecondBrainGmailSelectors;
  const address = (email, name) => ({ textContent: name, getAttribute: key => ({ email, name })[key] ?? null });
  const compose = (subject, text, recipients) => ({
    querySelector: selector => selector === selectors.composeBody ? { innerText: text } : { value: subject },
    querySelectorAll: selector => {
      const kind = selector.match(/name="(\w+)"/)[1];
      return [{ matches: () => false, querySelectorAll: query => query === selectors.recipientChip
        ? (recipients[kind] ?? []).map(email => address(email, "Person"))
        : [{ value: kind === "to" ? "not-yet-chipped@example.com" : "" }] }];
    },
  });
  const message = (id, sender = "sender@example.com") => {
    const body = {
      innerText: "Line one\nLine two", visible: true, top: 10,
      getClientRects() { return this.visible ? [{}] : []; },
      getBoundingClientRect() { return { width: 300, height: this.visible ? 100 : 0, top: this.top, bottom: this.top + 100, left: 0, right: 300 }; },
    };
    return {
      body,
      getAttribute: key => key === "data-legacy-message-id" ? id : null,
      querySelector: selector => selector === selectors.messageBody ? body : address(sender, "Sender"),
      querySelectorAll: () => [address("me@example.com", "Me")],
    };
  };
  const settle = () => settleEvents(context);
  const flush = async () => { const queue = timers.splice(0); queue.forEach(fn => fn()); await settle(); };
  return { context, selectors, logs, settings, messages, listeners, compose, message, flush, settle, mutation: () => mutation() };
}


test("Send snapshots its own draft with To/Cc/Bcc and retains line breaks", async () => {
  const f = fixture();
  const draft = f.compose("Draft subject", "Hello\nWorld", { to: ["to@example.com"], cc: ["cc@example.com"], bcc: ["bcc@example.com"] });
  const button = { getAttribute: () => null, closest: () => draft };
  f.listeners.click({ isTrusted: true, target: { closest: () => button } });
  await f.settle();
  assert.equal(f.logs.length, 1);
  const record = f.logs[0][1];
  const payload = record.data;
  assert.equal(record.type, "email_send_clicked");
  assert.equal(payload.subject, "Draft subject");
  assert.equal(payload.body, "Hello\nWorld");
  assert.equal(payload.to.length, 2);
  assert.equal(payload.cc[0].email, "cc@example.com");
  assert.equal(payload.bcc[0].email, "bcc@example.com");
});


test("received expanded messages log once; collapsed, offscreen, and own messages do not", async () => {
  const f = fixture();
  const first = f.message("1");
  const collapsed = f.message("2"); collapsed.body.visible = false;
  const offscreen = f.message("3"); offscreen.body.top = 1200;
  f.messages.push(first, collapsed, offscreen, f.message("4", "me@example.com"));
  await f.flush();
  assert.equal(f.logs.length, 1);
  assert.equal(f.logs[0][1].data.body, "Line one\nLine two");
  f.mutation(); await f.flush();
  assert.equal(f.logs.length, 1);
  collapsed.body.visible = true;
  offscreen.body.top = 20;
  f.mutation(); await f.flush();
  assert.equal(f.logs.length, 3);
});


test("new thread visit resets deduplication but compose query changes do not", async () => {
  const f = fixture();
  f.messages.push(f.message("1"));
  await f.flush();
  f.context.location.hash += "?compose=draft";
  f.listeners.hashchange(); await f.flush();
  assert.equal(f.logs.length, 1);
  f.context.location.hash = "#inbox";
  f.messages.length = 0;
  f.listeners.hashchange(); await f.flush();
  f.context.location.hash = "#inbox/thread1";
  f.messages.push(f.message("1"));
  f.listeners.hashchange(); await f.flush();
  assert.equal(f.logs.length, 2);
});


test("disabled Gmail and hidden tab never log viewed emails", async () => {
  const f = fixture();
  f.messages.push(f.message("1"));
  f.settings.adapters.gmail = false;
  await f.flush();
  assert.equal(f.logs.length, 0);
  f.settings.adapters.gmail = true;
  f.context.document.hidden = true;
  f.mutation(); await f.flush();
  assert.equal(f.logs.length, 0);
  f.context.document.hidden = false;
  f.listeners.visibilitychange(); await f.flush();
  assert.equal(f.logs.length, 1);
});


test("disabled Send and untrusted synthetic clicks are ignored; injection is idempotent", async () => {
  const f = fixture();
  const draft = f.compose("Subject", "Body", {});
  const button = { getAttribute: () => "true", closest: () => draft };
  f.listeners.click({ isTrusted: true, target: { closest: () => button } });
  button.getAttribute = () => null;
  f.listeners.click({ isTrusted: false, target: { closest: () => button } });
  f.settings.adapters.gmail = false;
  f.listeners.click({ isTrusted: true, target: { closest: () => button } });
  await f.settle();
  assert.equal(f.logs.length, 0);
  const handler = f.listeners.click;
  vm.runInContext(sources[1], f.context);
  assert.equal(f.listeners.click, handler);
});
