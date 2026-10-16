import { createHash } from "node:crypto";
import assert from "node:assert/strict";
import test from "node:test";
import vm from "node:vm";
import { readFile } from "node:fs/promises";
import "../shared/events.js";
import "../shared/logger.js";
import { makeEvent } from "./helpers.js";

const events = globalThis.SecondBrainEvents;


test("same action type has distinct occurrence IDs and JSON data is detached", () => {
  const data = { videoId: "first", nested: { count: 1 } };
  const first = events.createEvent({ mainType: "event", adapter: "youtube", type: "video_opened", url: "https://www.youtube.com/", data });
  const second = makeEvent();
  data.nested.count = 99;
  assert.equal(first.type, second.type);
  assert.notEqual(first.id, second.id);
  assert.equal(first.data.nested.count, 1);
  assert.equal(first.schemaVersion, 1);
  assert.equal(new Date(first.occurredAt).toISOString(), first.occurredAt);
});


test("reject malformed events and data that would be silently lost during serialization", () => {
  for (const overrides of [
    { id: "not-a-uuid" }, { schemaVersion: 2 }, { type: "Video Opened" },
    { occurredAt: "yesterday" }, { url: "javascript:alert(1)" }, { title: 42 },
    { data: [] }, { data: { value: undefined } }, { data: { value: Infinity } },
    { data: { callback() {} } }, { extra: "unexpected" },
  ]) assert.throws(() => events.validateEvent(makeEvent(overrides)));
  const circular = {};
  circular.self = circular;
  assert.throws(() => events.validateEvent(makeEvent({ data: circular })), /circular/);
});


test("helpers run as classic content scripts and send only the agreed message format", async () => {
  const source = await readFile(new URL("../shared/events.js", import.meta.url), "utf8");
  const context = vm.createContext({ crypto, URL, console });
  const sent = [];
  context.chrome = { runtime: { async sendMessage(message) { sent.push(message); return { ok: true, queued: 1 }; } } };
  vm.runInContext(source, context);
  const event = vm.runInContext("SecondBrainEvents.createEvent({mainType:'event',adapter:'youtube',type:'video_opened',url:'https://www.youtube.com/'})", context);
  await context.SecondBrainEvents.sendEvent(event);
  assert.equal(sent[0].kind, "adapter:event");
  assert.equal(sent[0].event.id, event.id);
  context.chrome.runtime.sendMessage = async () => ({ ok: false, error: { code: "QUEUE_FULL", message: "Full" } });
  await assert.rejects(context.SecondBrainEvents.sendEvent(event), { code: "QUEUE_FULL" });
});


test("debug toggle controls debug output", async () => {
  const source = await readFile(new URL("../shared/logger.js", import.meta.url), "utf8");
  const calls = [];
  const context = vm.createContext({ console: { debug: (...args) => calls.push(args), warn() {}, error() {} } });
  vm.runInContext(source, context);
  context.SecondBrainLogger.debug("hidden");
  assert.equal(calls.length, 0);
  context.SecondBrainLogger.setDebug(true);
  context.SecondBrainLogger.debug("visible");
  assert.equal(calls.length, 1);
});


test("mainType is required and accepts only item or event", () => {
  for (const mainType of ["item", "event"]) {
    const record = events.createEvent({ mainType, itemId: mainType === "item" ? "a".repeat(64) : null, adapter: "medium", type: "article_viewed", url: "https://medium.com/test" });
    assert.equal(record.mainType, mainType);
  }
  for (const mainType of [undefined, null, "", "Item", "replace", 1]) {
    assert.throws(() => events.createEvent({ mainType, itemId: mainType === "item" ? "a".repeat(64) : null, adapter: "medium", type: "article_viewed", url: "https://medium.com/test" }));
  }
  const missing = makeEvent();
  delete missing.mainType;
  assert.throws(() => events.validateEvent(missing));
});


test("item identity is stable across title/content/URL changes and differs between sources", async () => {
  const fields = { adapter: "medium", sourceId: "article-a", type: "article_viewed", url: "https://medium.com/a" };
  const first = await events.createItem({ ...fields, data: { content: "Original" } });
  const updated = await events.createItem({ ...fields, url: "https://medium.com/new-slug-a?source=feed", title: "Renamed", data: { content: "Edited" } });
  const other = await events.createItem({ ...fields, sourceId: "article-b" });
  assert.equal(first.itemId, createHash("sha256").update("medium:article-a").digest("hex"));
  assert.equal(first.itemId, updated.itemId);
  assert.notEqual(first.id, updated.id);
  assert.notEqual(first.itemId, other.itemId);
  assert.notEqual(first.itemId, await events.createItemId("arxiv", "article-a"));
});


test("events retain distinct occurrence IDs while referring to the same item", async () => {
  const itemId = await events.createItemId("youtube", "video-a");
  const fields = { mainType: "event", itemId, adapter: "youtube", type: "watch_later_saved", url: "https://www.youtube.com/" };
  const first = events.createEvent(fields);
  const second = events.createEvent(fields);
  assert.notEqual(first.id, second.id);
  assert.equal(first.itemId, second.itemId);
  assert.equal(makeEvent().itemId, null);
});


test("reject missing item identities and malformed hashes", async () => {
  assert.throws(() => events.createEvent({ mainType: "item", adapter: "medium", type: "article_viewed", url: "https://medium.com/a" }));
  for (const itemId of [undefined, "bad", 42, "A".repeat(64)]) assert.throws(() => events.validateEvent(makeEvent({ itemId })));
  for (const sourceId of [undefined, null, "", "  ", 42]) await assert.rejects(events.createItemId("medium", sourceId));
});


test("item data is snapshotted before asynchronous hashing finishes", async () => {
  const data = { content: "Before" };
  const pending = events.createItem({ adapter: "medium", sourceId: "article-a", type: "article_viewed", url: "https://medium.com/a", data });
  data.content = "After";
  const record = await pending;
  assert.equal(record.data.content, "Before");
});
