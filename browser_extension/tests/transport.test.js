import assert from "node:assert/strict";
import test from "node:test";
import { createTransport } from "../background/transport.js";
import { createQueue } from "../background/queue.js";
import { makeEvent, memoryStorage } from "./helpers.js";


test("delivery posts unchanged records, verifies receipt IDs, and drains FIFO", async () => {
  const queue = createQueue(memoryStorage());
  const events = [makeEvent(), makeEvent()];
  for (const event of events) await queue.enqueue(event);
  const received = [];
  const transport = createTransport(queue, () => "http://127.0.0.1:8000/events", async (url, options) => {
    assert.equal(url, "http://127.0.0.1:8000/events");
    assert.equal(options.method, "POST");
    const event = JSON.parse(options.body);
    received.push(event);
    return { ok: true, json: async () => ({ ok: true, id: event.id }) };
  });
  await Promise.all([transport.kick(), transport.kick()]);
  assert.deepEqual(received, events);
  assert.equal((await queue.getStatus()).count, 0);
});


test("failed delivery persists the original ID and retries after the backoff", async () => {
  const storage = memoryStorage();
  let queue = createQueue(storage);
  const event = makeEvent();
  await queue.enqueue(event);
  await createTransport(queue, () => "http://localhost/events", async () => { throw new Error("offline"); }).kick();
  const entry = await queue.peek(Infinity);
  assert.equal(entry.event.id, event.id);
  assert.equal(entry.attempts, 1);
  assert.equal(await queue.peek(), null);
  queue = createQueue(storage);
  const realNow = Date.now;
  Date.now = () => entry.nextAttemptAt + 1;
  try {
    await createTransport(queue, () => "http://localhost/events", async () => ({
      ok: true, json: async () => ({ ok: true, id: event.id, duplicate: true }),
    })).kick();
    assert.equal((await queue.getStatus()).count, 0);
  } finally {
    Date.now = realNow;
  }
});


test("HTTP errors, invalid acknowledgements, and disabled delivery preserve queued content", async () => {
  for (const response of [{ ok: false, status: 500 }, { ok: false, status: 403 },
                          { ok: true, json: async () => ({ ok: true, id: "wrong" }) }]) {
    const queue = createQueue(memoryStorage());
    await queue.enqueue(makeEvent());
    await createTransport(queue, () => "http://localhost/events", async () => response).kick();
    assert.equal((await queue.getStatus()).count, 1);
    assert.equal((await queue.peek(Infinity)).attempts, 1);
  }
  const queue = createQueue(memoryStorage());
  await queue.enqueue(makeEvent());
  await createTransport(queue, () => "", async () => assert.fail("Delivery should be paused")).kick();
  assert.equal((await queue.peek()).attempts, 0);
});


test("a record the backend refuses for good is set aside and the queue moves on", async () => {
  const storage = memoryStorage();
  const queue = createQueue(storage);
  const [refused, next] = [makeEvent(), makeEvent()];
  await queue.enqueue(refused);
  await queue.enqueue(next);
  const received = [];
  await createTransport(queue, () => "http://localhost/events", async (url, options) => {
    const event = JSON.parse(options.body);
    received.push(event.id);
    if (event.id === refused.id) return { ok: false, status: 422, text: async () => "unknown host" };
    return { ok: true, json: async () => ({ ok: true, id: event.id }) };
  }).kick();
  assert.deepEqual(received, [refused.id, next.id]);
  assert.equal((await queue.getStatus()).count, 0);
  const log = (await storage.get("collector.queue.rejected"))["collector.queue.rejected"];
  assert.equal(log.length, 1);
  assert.equal(log[0].id, refused.id);
  assert.match(log[0].reason, /HTTP 422 unknown host/);
});
