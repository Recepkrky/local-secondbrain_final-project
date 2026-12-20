import { createHash } from "node:crypto";
import assert from "node:assert/strict";
import vm from "node:vm";
import { readFile } from "node:fs/promises";
import "../shared/events.js";

// The extension delivers to Core's local receiver by default, so a test that leaves the
// transport's fetch at its default would post fixture records into the real Core database.
// No test may use the network: every one passes its own fetch stub.
globalThis.fetch = async (url) => {
  throw new Error(`Tests must not use the network (${url})`);
};


export function makeEvent(overrides = {}) {
  return {
    ...globalThis.SecondBrainEvents.createEvent({
      mainType: "event", adapter: "youtube", type: "video_opened", url: "https://www.youtube.com/watch?v=test",
      title: "Test video", data: { videoId: "test" },
    }),
    ...overrides,
  };
}


export function memoryStorage(initial = {}) {
  const data = structuredClone(initial);
  return {
    data,
    failNextSet: false,
    accessLevel: null,
    async get(keys) {
      if (keys === null) return structuredClone(data);
      return Object.fromEntries((Array.isArray(keys) ? keys : [keys])
        .filter((key) => Object.hasOwn(data, key)).map((key) => [key, structuredClone(data[key])]));
    },
    async set(items) {
      if (this.failNextSet) {
        this.failNextSet = false;
        throw new Error("Simulated storage failure");
      }
      Object.assign(data, structuredClone(items));
    },
    async remove(keys) {
      for (const key of Array.isArray(keys) ? keys : [keys]) delete data[key];
    },
    async setAccessLevel({ accessLevel }) { this.accessLevel = accessLevel; },
  };
}


export function fakeChrome(storage = memoryStorage()) {
  const registered = new Map();
  const alarms = new Map();
  return {
    registered,
    alarms: { scheduled: alarms, async create(name, options) { alarms.set(name, options); } },
    runtime: { id: "test-extension", getURL: (path) => `chrome-extension://test-extension/${path}` },
    storage: { local: storage },
    scripting: {
      async getRegisteredContentScripts() { return [...registered.values()].map((item) => structuredClone(item)); },
      async registerContentScripts(scripts) {
        for (const script of scripts) {
          if (registered.has(script.id)) throw new Error("Duplicate script registration");
          registered.set(script.id, structuredClone(script));
        }
      },
      async updateContentScripts(scripts) {
        for (const script of scripts) {
          if (!registered.has(script.id)) throw new Error("Unknown script registration");
          registered.set(script.id, structuredClone(script));
        }
      },
      async unregisterContentScripts({ ids }) { ids.forEach((id) => registered.delete(id)); },
    },
  };
}


export const siteSender = {
  id: "test-extension", url: "https://www.youtube.com/watch?v=test", tab: { id: 1 }, frameId: 0,
};
export const optionsSender = {
  id: "test-extension", url: "chrome-extension://test-extension/options/options.html",
};


const eventsSource = await readFile(new URL("../shared/events.js", import.meta.url), "utf8");


const pendingHashes = new WeakMap();


export function installEvents(context, settings) {
  const tasks = new Set();
  pendingHashes.set(context, tasks);
  context.crypto = {
    randomUUID: () => crypto.randomUUID(),
    subtle: { digest(...args) {
      const task = crypto.subtle.digest(...args);
      tasks.add(task);
      task.then(() => tasks.delete(task), () => tasks.delete(task));
      return task;
    } },
  };
  context.URL = URL;
  context.TextEncoder = TextEncoder;
  context.chrome = { runtime: { async sendMessage(message) {
    if (message.kind === "adapter:event") {
      globalThis.SecondBrainEvents.validateEvent(JSON.parse(JSON.stringify(message.event)));
      context.deliveredEvents ??= [];
      context.deliveredEvents.push(message.event);
      return { ok: true, id: message.event.id, queued: context.deliveredEvents.length };
    }
    assert.equal(message.kind, "settings:get");
    return { ok: true, settings };
  } } };
  vm.runInContext(eventsSource, context);
}


export function assertRecord(record, adapter, mainType) {
  const snapshot = JSON.parse(JSON.stringify(record));
  globalThis.SecondBrainEvents.validateEvent(snapshot);
  assert.equal(record.adapter, adapter);
  assert.equal(record.mainType, mainType);
  const data = record.data;
  const sourceId = {
    gmail: mainType === "item" ? JSON.stringify([data.account, data.messageId]) : null,
    outlook: mainType === "item" ? JSON.stringify([data.account, data.messageId]) : null,
    google_calendar: mainType === "item" ? data.eventId : null,
    moodle: mainType === "item" ? data.cmid : null,
    google_docs: JSON.stringify([data.documentId, data.tabId]),
    medium: data.articleId?.toLowerCase(),
    arxiv: data.paperId?.replace(/v\d+$/i, "").toLowerCase(),
    // A watched video is one item per viewing; saves use the video alone.
    youtube: data.sessionId ? `${data.videoId}:${data.sessionId}` : data.videoId,
    trello: data.boardId,
    github: data.repositoryId,
  }[adapter];
  if (sourceId) assert.equal(record.itemId, createHash("sha256").update(`${adapter}:${sourceId}`).digest("hex"));
  else assert.equal(record.itemId, null);
}


export async function settleEvents(context) {
  while (true) {
    await new Promise(resolve => setImmediate(resolve));
    const tasks = pendingHashes.get(context);
    if (!tasks?.size) return;
    await Promise.allSettled([...tasks]);
  }
}
