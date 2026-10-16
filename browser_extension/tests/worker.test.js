import assert from "node:assert/strict";
import test from "node:test";
import { readFile } from "node:fs/promises";
import { createController } from "../background/service-worker.js";
import { createQueue } from "../background/queue.js";
import { ADAPTERS } from "../shared/adapters.js";
import { defaultSettings, SETTINGS_KEY } from "../shared/settings.js";
import { fakeChrome, memoryStorage, makeEvent, siteSender, optionsSender } from "./helpers.js";


test("startup registers enabled adapters and keeps queue storage out of content scripts", async () => {
  const api = fakeChrome();
  const worker = createController(api);
  await worker.initialize();
  assert.equal(api.storage.local.accessLevel, "TRUSTED_CONTEXTS");
  assert.deepEqual([...api.registered.keys()], ADAPTERS.map(({ id }) => `secondbrain-${id}`));
  assert.deepEqual(api.storage.local.data[SETTINGS_KEY], defaultSettings());
  assert.deepEqual(api.registered.get("secondbrain-youtube").js,
    ["shared/events.js", "shared/logger.js", "adapters/youtube/selectors.js", "adapters/youtube/content.js"]);
});


test("valid events are persisted; repeated IDs are acknowledged without duplication", async () => {
  const api = fakeChrome();
  const worker = createController(api);
  const event = makeEvent();
  const first = await worker.handleMessage({ kind: "adapter:event", event }, siteSender);
  assert.equal(first.ok, true);
  assert.equal(first.queued, 1);
  const second = await worker.handleMessage({ kind: "adapter:event", event }, siteSender);
  assert.equal(second.duplicate, true);
  assert.equal(second.queued, 1);
});


test("spoofed extension, host, adapter, page origin, iframe, and malformed events are rejected", async () => {
  const worker = createController(fakeChrome());
  const event = makeEvent();
  const cases = [
    [event, { ...siteSender, id: "other-extension" }],
    [event, { ...siteSender, url: "https://example.com/" }],
    [{ ...event, adapter: "gmail" }, siteSender],
    [{ ...event, url: "https://youtube.com/" }, siteSender],
    [event, { ...siteSender, frameId: 1 }],
    [{ ...event, id: "bad" }, siteSender],
  ];
  for (const [candidate, sender] of cases) {
    assert.equal((await worker.handleMessage({ kind: "adapter:event", event: candidate }, sender)).ok, false);
  }
  const status = await worker.handleMessage({ kind: "queue:status" }, optionsSender);
  assert.equal(status.queue.count, 0);
});


test("disabled adapters reject messages already injected into an open tab", async () => {
  const api = fakeChrome();
  const worker = createController(api);
  const settings = defaultSettings();
  settings.adapters.youtube = false;
  const saved = await worker.handleMessage({ kind: "settings:update", settings }, optionsSender);
  assert.equal(saved.ok, true);
  assert.ok(!api.registered.has("secondbrain-youtube"));
  const rejected = await worker.handleMessage({ kind: "adapter:event", event: makeEvent() }, siteSender);
  assert.equal(rejected.error.code, "ADAPTER_DISABLED");
  const restarted = createController(api);
  await restarted.initialize();
  assert.ok(!api.registered.has("secondbrain-youtube"));
});


test("only the options page can update settings or inspect the queue", async () => {
  const worker = createController(fakeChrome());
  for (const message of [{ kind: "settings:update", settings: defaultSettings() }, { kind: "queue:status" }]) {
    assert.equal((await worker.handleMessage(message, siteSender)).error.code, "UNAUTHORIZED");
  }
  assert.equal((await worker.handleMessage({ kind: "settings:get" }, siteSender)).ok, true);
});


test("local connection settings are validated and adapter registration rolls back on failed persistence", async () => {
  const api = fakeChrome();
  const worker = createController(api);
  await worker.initialize();
  for (const backendUrl of ["https://example.com/events", "http://user:password@localhost/events", "file:///tmp/events"]) {
    const response = await worker.handleMessage({ kind: "settings:update", settings: { ...defaultSettings(), backendUrl } }, optionsSender);
    assert.equal(response.ok, false);
  }
  const changed = defaultSettings();
  changed.adapters.gmail = false;
  changed.backendUrl = "http://127.0.0.1:8000/events";
  api.storage.local.failNextSet = true;
  const rejected = await worker.handleMessage({ kind: "settings:update", settings: changed }, optionsSender);
  assert.equal(rejected.ok, false);
  assert.ok(api.registered.has("secondbrain-gmail"));
  assert.deepEqual(api.storage.local.data[SETTINGS_KEY], defaultSettings());
});


test("queue capacity errors reach adapters without acknowledging the new event", async () => {
  const storage = memoryStorage();
  const worker = createController(fakeChrome(storage), createQueue(storage, { maxEvents: 1 }));
  assert.equal((await worker.handleMessage({ kind: "adapter:event", event: makeEvent() }, siteSender)).ok, true);
  const rejected = await worker.handleMessage({ kind: "adapter:event", event: makeEvent() }, siteSender);
  assert.equal(rejected.error.code, "QUEUE_FULL");
});


test("manifest hosts and adapter files agree; adapter scripts exist and transport stays empty", async () => {
  const root = new URL("../", import.meta.url);
  const manifest = JSON.parse(await readFile(new URL("manifest.json", root), "utf8"));
  assert.equal(manifest.manifest_version, 3);
  assert.equal(manifest.background.type, "module");
  for (const adapter of ADAPTERS) {
    for (const match of adapter.matches) assert.ok(manifest.host_permissions.includes(match));
    for (const script of adapter.scripts) {
      const size = (await readFile(new URL(script, root))).length;
      assert.ok(size > 0);
    }
  }
  assert.equal((await readFile(new URL("background/transport.js", root))).length, 0);
});
