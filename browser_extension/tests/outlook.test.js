import { installEvents, assertRecord, settleEvents } from "./helpers.js";
import assert from "node:assert/strict";
import test from "node:test";
import vm from "node:vm";
import { readFile } from "node:fs/promises";

const sources = await Promise.all(["selectors.js", "content.js"].map((name) =>
  readFile(new URL(`../adapters/outlook/${name}`, import.meta.url), "utf8")));


function fixture(initialUrl = "https://outlook.office.com/mail/inbox/id/AAQk123") {
  const listeners = {};
  const logs = [];
  const timers = [];
  const settings = { adapters: { outlook: true } };
  const messages = [];
  let mutation;

  const parsedUrl = new URL(initialUrl);
  const locationObj = {
    href: parsedUrl.href,
    pathname: parsedUrl.pathname,
    search: parsedUrl.search,
    hash: parsedUrl.hash,
  };

  const readingPane = {
    querySelectorAll: () => messages,
    querySelector: () => null,
  };

  const context = vm.createContext({
    Map, Set, WeakSet, innerHeight: 1000, innerWidth: 1000,
    location: locationObj,
    document: {
      hidden: false,
      body: {},
      title: "Mail - Outlook",
      addEventListener: (name, fn) => { listeners[name] = fn; },
      querySelector: (selector) => {
        if (selector.includes("MainLink_Me")) {
          return { getAttribute: (k) => k === "aria-label" ? "Account manager for Me (me@yildiz.edu.tr)" : null, textContent: "" };
        }
        if (selector.includes("ReadingPane")) return readingPane;
        if (selector.includes("ConversationSubject")) return { innerText: "Project deadline", textContent: "Project deadline" };
        return null;
      },
      querySelectorAll: () => messages,
    },
    window: { addEventListener: (name, fn) => { listeners[name] = fn; } },
    console: {
      log: (...args) => {
        assertRecord(args[1], "outlook", args[1].type === "email_send_clicked" ? "event" : "item");
        logs.push(args);
      },
      info: () => {},
    },
    SecondBrainEvents: { getSettings: async () => settings },
    SecondBrainLogger: { warn: () => {} },
    setTimeout: (fn) => { timers.push(fn); return timers.length; },
    MutationObserver: class { constructor(fn) { mutation = fn; } observe() {} },
    IntersectionObserver: class { observe() {} disconnect() {} },
  });

  installEvents(context, settings);
  sources.forEach((source) => vm.runInContext(source, context));
  const selectors = context.SecondBrainOutlookSelectors;

  const addressNode = (email, name) => ({
    textContent: name,
    getAttribute: (key) => ({ "data-email": email, "data-name": name })[key] ?? null,
  });

  const compose = (subject, text, recipients) => ({
    querySelector: (selector) => {
      if (selector === selectors.composeBody) return { innerText: text };
      if (selector === selectors.composeSubject) return { value: subject, type: "text" };
      return null;
    },
    querySelectorAll: (selector) => {
      const kind = selector === selectors.recipientFields.to ? "to"
        : selector === selectors.recipientFields.cc ? "cc" : "bcc";
      return [{
        matches: () => false,
        querySelectorAll: (q) => q === selectors.recipientChip
          ? (recipients[kind] ?? []).map((email) => addressNode(email, "Person"))
          : [
              { type: "text", value: kind === "to" ? "typed@example.com" : "" },
              { type: "password", value: "secret@ignored.com" },
              { type: "file", value: "attachment.pdf" },
            ],
      }];
    },
  });

  const message = (id, sender = "prof@yildiz.edu.tr", opts = {}) => {
    const body = {
      innerText: opts.body ?? "Please submit by Friday at 17:00.\nThanks.",
      visible: opts.visible ?? true,
      top: opts.top ?? 20,
      getClientRects() { return this.visible ? [{}] : []; },
      getBoundingClientRect() {
        return { width: 400, height: this.visible ? 120 : 0, top: this.top, bottom: this.top + 120, left: 0, right: 400 };
      },
    };
    return {
      body,
      closest: () => null,
      getAttribute: (key) => {
        if (key === "data-message-id") return id;
        if (key === "aria-expanded") return opts.collapsed ? "false" : "true";
        if (key === "data-is-own") return opts.isOwn ? "true" : null;
        return null;
      },
      querySelector: (selector) => {
        if (selector === selectors.messageBody) return body;
        if (selector === selectors.sender) return addressNode(sender, "Prof");
        if (selector === selectors.threadSubject) return { innerText: opts.subject ?? "Project deadline" };
        return null;
      },
      querySelectorAll: (selector) => {
        if (selector === selectors.recipientContainer) {
          return [{ querySelectorAll: () => [addressNode("me@yildiz.edu.tr", "Me")], textContent: "" }];
        }
        return [];
      },
    };
  };

  const settle = () => settleEvents(context);
  const flush = async () => { const queue = timers.splice(0); queue.forEach((fn) => fn()); await settle(); };
  return { context, selectors, logs, settings, messages, listeners, compose, message, flush, settle, mutation: () => mutation() };
}


test("Outlook Send snapshots draft with To/Cc/Bcc, keeps line breaks, and ignores password/file inputs", async () => {
  const f = fixture("https://outlook.live.com/mail/0/inbox");
  const draft = f.compose("Meeting follow-up", "I will send the report tomorrow.\nBest,", {
    to: ["alice@example.com"],
    cc: ["bob@example.com"],
    bcc: ["carol@example.com"],
  });
  const button = { disabled: false, getAttribute: () => null, closest: () => draft };
  f.listeners.click({ isTrusted: true, target: { closest: () => button } });
  await f.settle();

  assert.equal(f.logs.length, 1);
  const record = f.logs[0][1];
  assert.equal(record.type, "email_send_clicked");
  assert.equal(record.data.subject, "Meeting follow-up");
  assert.equal(record.data.body, "I will send the report tomorrow.\nBest,");
  assert.deepEqual([...record.data.to].map((r) => r.email), ["alice@example.com", "typed@example.com"]);
  assert.deepEqual([...record.data.cc].map((r) => r.email), ["bob@example.com"]);
  assert.deepEqual([...record.data.bcc].map((r) => r.email), ["carol@example.com"]);
});


test("Outlook captures expanded incoming messages once; skips collapsed, offscreen, own replies, and Sent Items", async () => {
  const f = fixture();
  const incoming = f.message("msg-1");
  const collapsed = f.message("msg-2", "prof@yildiz.edu.tr", { collapsed: true });
  const offscreen = f.message("msg-3", "prof@yildiz.edu.tr", { top: 1500 });
  const ownReply = f.message("msg-4", "me@yildiz.edu.tr");
  f.messages.push(incoming, collapsed, offscreen, ownReply);

  await f.flush();
  assert.equal(f.logs.length, 1);
  assert.equal(f.logs[0][1].data.messageId, "msg-1");
  assert.equal(f.logs[0][1].data.account, "me@yildiz.edu.tr");
  assert.equal(f.logs[0][1].data.subject, "Project deadline");

  // Re-render does not duplicate.
  f.mutation();
  await f.flush();
  assert.equal(f.logs.length, 1);

  // Expanding collapsed & scrolling offscreen into view captures them once.
  collapsed.getAttribute = (k) => k === "data-message-id" ? "msg-2" : (k === "aria-expanded" ? "true" : null);
  offscreen.body.top = 40;
  f.mutation();
  await f.flush();
  assert.equal(f.logs.length, 3);

  // Sent Items folder never captures email_viewed.
  f.context.location.pathname = "/mail/sentitems/id/msg-5";
  f.context.location.href = "https://outlook.office.com/mail/sentitems/id/msg-5";
  f.messages.length = 0;
  f.messages.push(f.message("msg-5", "someone@example.com"));
  f.listeners.popstate();
  await f.flush();
  assert.equal(f.logs.length, 3);
});


test("Outlook falls back to URL messageId and resets deduplication on route change", async () => {
  const f = fixture("https://outlook.office365.com/mail/inbox/id/URL-ID-42");
  f.messages.push(f.message(null));
  await f.flush();
  assert.equal(f.logs.length, 1);
  assert.equal(f.logs[0][1].data.messageId, "URL-ID-42");

  // Navigating away and back resets per-route deduplication.
  f.context.location.pathname = "/mail/inbox";
  f.context.location.href = "https://outlook.office365.com/mail/inbox";
  f.messages.length = 0;
  f.listeners.popstate();
  await f.flush();

  f.context.location.pathname = "/mail/inbox/id/URL-ID-42";
  f.context.location.href = "https://outlook.office365.com/mail/inbox/id/URL-ID-42";
  f.messages.push(f.message(null));
  f.listeners.popstate();
  await f.flush();
  assert.equal(f.logs.length, 2);
  assert.equal(f.logs[0][1].itemId, f.logs[1][1].itemId);
});


test("Outlook respects disabled adapter, hidden tab, untrusted clicks, and idempotent injection", async () => {
  const f = fixture();
  f.messages.push(f.message("msg-9"));
  f.settings.adapters.outlook = false;
  await f.flush();
  assert.equal(f.logs.length, 0);

  f.settings.adapters.outlook = true;
  f.context.document.hidden = true;
  f.mutation();
  await f.flush();
  assert.equal(f.logs.length, 0);

  const draft = f.compose("Subj", "Body", {});
  const button = { disabled: false, getAttribute: () => null, closest: () => draft };
  f.listeners.click({ isTrusted: true, target: { closest: () => button } }); // hidden tab
  f.context.document.hidden = false;
  f.listeners.click({ isTrusted: false, target: { closest: () => button } }); // untrusted
  button.disabled = true;
  f.listeners.click({ isTrusted: true, target: { closest: () => button } }); // disabled
  await f.settle();
  assert.equal(f.logs.length, 0);

  f.listeners.visibilitychange();
  await f.flush();
  assert.equal(f.logs.length, 1);

  const handler = f.listeners.click;
  vm.runInContext(sources[1], f.context);
  assert.equal(f.listeners.click, handler);
});


test("Outlook on outlook.cloud.microsoft: nothing at the site root, captures once on a mail route", async () => {
  const f = fixture("https://outlook.cloud.microsoft/");
  f.messages.push(f.message("cloud-1"));
  await f.flush();
  assert.equal(f.logs.length, 0);

  f.context.location.pathname = "/mail/inbox/id/cloud-1";
  f.context.location.href = "https://outlook.cloud.microsoft/mail/inbox/id/cloud-1";
  f.listeners.popstate();
  await f.flush();
  assert.equal(f.logs.length, 1);
  assert.equal(f.logs[0][1].adapter, "outlook");
  assert.equal(f.logs[0][1].type, "email_viewed");
});


test("Outlook (current web UI) captures a message whose sender and recipients are shown by name only", async () => {
  const f = fixture("https://outlook.cloud.microsoft/mail/inbox/id/AAQk%2Fnew%3D");
  const body = {
    innerText: "Final exam moved to 5 January at 10:00.",
    getClientRects: () => [{}],
    getBoundingClientRect: () => ({ width: 400, height: 120, top: 20, bottom: 140, left: 0, right: 400 }),
  };
  const sender = { textContent: "Jane Doe", getAttribute: (k) => k === "aria-label" ? "Gönderen: Jane Doe" : null };
  const person = { textContent: "Me", getAttribute: (k) => k === "aria-label" ? "Recep" : null };
  f.messages.push({
    closest: (sel) => sel === "[data-itempart-id]" ? { getAttribute: () => "ITEMPART-1" } : null,
    getAttribute: (k) => k === "aria-label" ? "E-posta iletisi" : null,
    querySelector: (sel) => {
      if (sel === f.selectors.messageBody) return body;
      if (sel === f.selectors.sender) return sender;
      if (sel === f.selectors.threadSubject) return { innerText: "Exam date" };
      return null;
    },
    querySelectorAll: (sel) => sel === f.selectors.recipientContainer
      ? [{ textContent: "Kime: Recep", querySelectorAll: (q) => q === "[role='button']" ? [person] : [] }]
      : [],
  });
  await f.flush();
  assert.equal(f.logs.length, 1);
  const data = f.logs[0][1].data;
  assert.equal(data.messageId, "ITEMPART-1");
  assert.deepEqual({ ...data.sender }, { email: "", name: "Jane Doe" });
  assert.equal(JSON.stringify(data.recipients), JSON.stringify([{ email: "", name: "Recep" }]));
  assert.equal(data.subject, "Exam date");
  assert.match(f.selectors.message, /E-posta iletisi/);
  assert.doesNotMatch(f.selectors.threadSubject, /aria-level='2'/);
});


test("Outlook (current web UI) Send: unlabelled form found from the button, address chips and typed text", async () => {
  const f = fixture("https://outlook.cloud.microsoft/mail/");
  // As on the live page: zero-width spaces around the address, the chip's remove icon (U+E6D3).
  const chip = { textContent: "\u200bme@gmail.com\ue6d3", getAttribute: (k) => k === "aria-label" ? "me@gmail.com" : null };
  const toField = {
    textContent: "\u200b\u200bme@gmail.com\ue6d3\u200b typed@example.com",
    matches: () => false,
    getAttribute: (k) => k === "contenteditable" ? "true" : (k === "aria-label" ? "Kime" : null),
    querySelectorAll: (q) => q === f.selectors.recipientChip ? [chip] : [],
  };
  const form = {
    querySelector: (sel) => {
      if (sel === f.selectors.composeBody) return { innerText: "Core test" };
      if (sel === f.selectors.composeSubject) return { value: "Core test", type: "text" };
      return null;
    },
    querySelectorAll: (sel) => sel === f.selectors.recipientFields.to ? [toField] : [],
  };
  const wrapper = { parentElement: form, querySelector: () => null };
  const button = { disabled: false, getAttribute: () => null, closest: () => null, parentElement: wrapper };
  f.listeners.click({ isTrusted: true, target: { closest: (sel) => sel === f.selectors.send ? button : null } });
  await f.settle();

  assert.equal(f.logs.length, 1);
  const data = f.logs[0][1].data;
  assert.equal(data.subject, "Core test");
  assert.equal(data.body, "Core test");
  assert.equal(JSON.stringify(data.to), JSON.stringify([{ email: "me@gmail.com", name: "" }, { email: "typed@example.com", name: "" }]));
  assert.match(f.selectors.composeSubject, /aria-label='Konu'/);
});
