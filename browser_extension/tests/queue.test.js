import assert from "node:assert/strict";
import test from "node:test";
import { createQueue, ENTRY_PREFIX, META_KEY, MAX_EVENTS, MAX_BYTES } from "../background/queue.js";
import { makeEvent, memoryStorage } from "./helpers.js";


test("default capacity is 10,000 events with an 8 MiB total queue budget", () => {
  assert.equal(MAX_EVENTS, 10_000);
  assert.equal(MAX_BYTES, 8 * 1024 * 1024);
});


test("concurrent writes are serialized in FIFO order", async () => {
  const queue = createQueue(memoryStorage());
  const events = Array.from({ length: 50 }, () => makeEvent());
  await Promise.all(events.map((event) => queue.enqueue(event)));
  assert.equal((await queue.getStatus()).count, 50);
  for (const event of events) {
    assert.equal((await queue.peek()).event.id, event.id);
    await queue.acknowledge(event.id);
  }
  assert.equal(await queue.peek(), null);
});


test("events survive new queue instances and duplicate retry IDs do not grow the queue", async () => {
  const storage = memoryStorage();
  const event = makeEvent();
  const first = createQueue(storage);
  await first.enqueue(event);
  const restarted = createQueue(storage);
  assert.equal((await restarted.peek()).event.id, event.id);
  assert.equal((await restarted.enqueue(event)).duplicate, true);
  assert.equal((await restarted.getStatus()).count, 1);
  await assert.rejects(restarted.enqueue({ ...event, title: "Different occurrence" }), { code: "EVENT_ID_CONFLICT" });
});


test("capacity rejection preserves every existing event", async () => {
  const storage = memoryStorage();
  const queue = createQueue(storage, { maxEvents: 2 });
  const events = [makeEvent(), makeEvent()];
  for (const event of events) await queue.enqueue(event);
  const before = structuredClone(storage.data);
  await assert.rejects(queue.enqueue(makeEvent()), { code: "QUEUE_FULL" });
  assert.deepEqual(storage.data, before);
  assert.equal((await queue.getStatus()).full, true);
});


test("byte limit counts Unicode payloads and rejects a large event without dropping old ones", async () => {
  const storage = memoryStorage();
  const queue = createQueue(storage, { maxBytes: 1500 });
  await queue.enqueue(makeEvent());
  const before = structuredClone(storage.data);
  await assert.rejects(queue.enqueue(makeEvent({ data: { text: "İstanbul 🌍".repeat(1000) } })), { code: "QUEUE_FULL" });
  assert.deepEqual(storage.data, before);
});


test("storage failure rejects the write and allows the same event to be retried", async () => {
  const storage = memoryStorage();
  const queue = createQueue(storage);
  await queue.initialize();
  const event = makeEvent();
  storage.failNextSet = true;
  await assert.rejects(queue.enqueue(event), /storage failure/);
  assert.equal((await queue.getStatus()).count, 0);
  await queue.enqueue(event);
  assert.equal((await queue.getStatus()).count, 1);
});


test("restart reconstructs ordering from records if metadata is missing or stale", async () => {
  const storage = memoryStorage();
  const queue = createQueue(storage);
  const first = makeEvent();
  const second = makeEvent();
  await queue.enqueue(first);
  await queue.enqueue(second);
  delete storage.data[META_KEY];
  const restarted = createQueue(storage);
  assert.equal((await restarted.getStatus()).count, 2);
  assert.equal((await restarted.peek()).event.id, first.id);
  assert.deepEqual(storage.data[META_KEY].order, [first.id, second.id]);
  assert.ok(storage.data[ENTRY_PREFIX + second.id]);
});


test("retry metadata persists, retains the ID, and prevents delivery before its due time", async () => {
  const storage = memoryStorage();
  const queue = createQueue(storage);
  const event = makeEvent();
  await queue.enqueue(event);
  const failed = await queue.markFailure(event.id, "Backend unavailable", 1000);
  assert.equal(failed.attempts, 1);
  assert.equal(failed.nextAttemptAt, 31_000);
  const restarted = createQueue(storage);
  assert.equal(await restarted.peek(30_000), null);
  assert.equal((await restarted.peek(31_000)).event.id, event.id);
  assert.equal((await restarted.peek(31_000)).lastError, "Backend unavailable");
});


test("only the FIFO head may be acknowledged; invalid records are preserved", async () => {
  const storage = memoryStorage();
  const queue = createQueue(storage);
  const first = makeEvent();
  const second = makeEvent();
  await queue.enqueue(first);
  await queue.enqueue(second);
  await assert.rejects(queue.acknowledge(second.id), /first queued/);
  storage.data[ENTRY_PREFIX + first.id].sequence = "corrupt";
  const before = structuredClone(storage.data);
  await assert.rejects(createQueue(storage).initialize(), /preserved/);
  assert.deepEqual(storage.data, before);
});
