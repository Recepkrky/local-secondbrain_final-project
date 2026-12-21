import "../shared/events.js";

export const MAX_EVENTS = 10_000;
export const MAX_BYTES = 8 * 1024 * 1024;
export const META_KEY = "collector.queue.meta";
export const ENTRY_PREFIX = "collector.queue.event.";
// Records the backend refused for good (dead letters): a short summary of the last ones, kept
// for diagnosis; the queue itself moves on to the next record.
export const REJECTED_KEY = "collector.queue.rejected";
export const MAX_REJECTED = 50;

const encoder = new TextEncoder();


function storageBytes(key, value) {
  return encoder.encode(key).byteLength + encoder.encode(JSON.stringify(value)).byteLength;
}


export function createQueue(storage, { maxEvents = MAX_EVENTS, maxBytes = MAX_BYTES } = {}) {
  let meta;
  let initialized = false;
  let pending = Promise.resolve();


  function totalBytes(value) {
    return value.entryBytes + storageBytes(META_KEY, value);
  }


  function status() {
    return {
      count: meta.order.length,
      bytes: totalBytes(meta),
      maxEvents,
      maxBytes,
      full: meta.order.length >= maxEvents || totalBytes(meta) >= maxBytes,
      transportEnabled: false,
    };
  }


  async function recover() {
    if (initialized) return;
    const stored = await storage.get(null);
    const entries = Object.entries(stored).filter(([key]) => key.startsWith(ENTRY_PREFIX));
    for (const [key, entry] of entries) {
      if (!entry?.event || key !== ENTRY_PREFIX + entry.event.id ||
          !Number.isSafeInteger(entry.sequence) || entry.sequence < 0 ||
          !Number.isSafeInteger(entry.attempts) || entry.attempts < 0 ||
          !Number.isFinite(entry.nextAttemptAt) || typeof entry.enqueuedAt !== "string") {
        throw new Error("Queue storage is invalid; existing records have been preserved");
      }
      globalThis.SecondBrainEvents.validateEvent(entry.event);
    }
    entries.sort((a, b) => a[1].sequence - b[1].sequence || a[0].localeCompare(b[0]));
    const previousNext = stored[META_KEY]?.nextSequence;
    const nextSequence = Math.max(
      Number.isSafeInteger(previousNext) && previousNext >= 0 ? previousNext : 0,
      ...entries.map(([, entry]) => entry.sequence + 1),
    );
    meta = {
      schemaVersion: 1,
      order: entries.map(([, entry]) => entry.event.id),
      nextSequence,
      entryBytes: entries.reduce((sum, [key, entry]) => sum + storageBytes(key, entry), 0),
    };
    // Rebuild ordering after a worker restart without deleting orphaned records.
    await storage.set({ [META_KEY]: meta });
    initialized = true;
  }


  function serial(operation) {
    const result = pending.then(async () => {
      await recover();
      return operation();
    });
    pending = result.catch(() => {});
    return result;
  }


  function capacityError() {
    const error = new Error("Queue is full; existing events were preserved");
    error.code = "QUEUE_FULL";
    return error;
  }


  return Object.freeze({
    initialize: () => serial(() => status()),
    getStatus: () => serial(() => status()),

    enqueue(event) {
      // Snapshot before awaiting storage, so callers cannot mutate a pending write.
      const snapshot = globalThis.SecondBrainEvents.validateEvent(event);
      return serial(async () => {
        const key = ENTRY_PREFIX + snapshot.id;
        const existing = (await storage.get(key))[key];
        if (existing) {
          if (JSON.stringify(existing.event) !== JSON.stringify(snapshot)) {
            const error = new Error("An event with this id already has different data");
            error.code = "EVENT_ID_CONFLICT";
            throw error;
          }
          return { duplicate: true, status: status() };
        }

        const entry = {
          event: snapshot,
          sequence: meta.nextSequence,
          enqueuedAt: new Date().toISOString(),
          attempts: 0,
          nextAttemptAt: 0,
          lastError: null,
        };
        const next = {
          ...meta,
          order: [...meta.order, snapshot.id],
          nextSequence: meta.nextSequence + 1,
          entryBytes: meta.entryBytes + storageBytes(key, entry),
        };
        if (next.order.length > maxEvents || totalBytes(next) > maxBytes) throw capacityError();

        await storage.set({ [key]: entry, [META_KEY]: next });
        meta = next;
        return { duplicate: false, status: status() };
      });
    },

    peek(now = Date.now()) {
      return serial(async () => {
        if (!meta.order.length) return null;
        const key = ENTRY_PREFIX + meta.order[0];
        const entry = (await storage.get(key))[key];
        if (!entry) throw new Error("Queue record is missing; restart the extension to recover");
        return entry.nextAttemptAt <= now ? entry : null;
      });
    },

    acknowledge(id) {
      return serial(async () => {
        if (meta.order[0] !== id) throw new Error("Only the first queued event can be acknowledged");
        const key = ENTRY_PREFIX + id;
        const entry = (await storage.get(key))[key];
        if (!entry) throw new Error("Queue record is missing");
        const next = { ...meta, order: meta.order.slice(1), entryBytes: meta.entryBytes - storageBytes(key, entry) };
        // A crash here can redeliver the same ID; the future backend must deduplicate.
        await storage.set({ [META_KEY]: next });
        await storage.remove(key);
        meta = next;
        return status();
      });
    },

    reject(id, reason, now = Date.now()) {
      return serial(async () => {
        if (meta.order[0] !== id) throw new Error("Only the first queued event can be rejected");
        const key = ENTRY_PREFIX + id;
        const entry = (await storage.get(key))[key];
        if (!entry) throw new Error("Queue record is missing");
        const log = (await storage.get(REJECTED_KEY))[REJECTED_KEY];
        const rejected = [...(Array.isArray(log) ? log : []), {
          id, adapter: entry.event.adapter, type: entry.event.type, url: entry.event.url,
          reason: String(reason).slice(0, 500), at: new Date(now).toISOString(),
        }].slice(-MAX_REJECTED);
        const next = { ...meta, order: meta.order.slice(1), entryBytes: meta.entryBytes - storageBytes(key, entry) };
        await storage.set({ [META_KEY]: next, [REJECTED_KEY]: rejected });
        await storage.remove(key);
        meta = next;
        return status();
      });
    },

    markFailure(id, reason, now = Date.now()) {
      return serial(async () => {
        if (meta.order[0] !== id) throw new Error("Only the first queued event can be retried");
        const key = ENTRY_PREFIX + id;
        const entry = (await storage.get(key))[key];
        if (!entry) throw new Error("Queue record is missing");
        const updated = {
          ...entry,
          attempts: entry.attempts + 1,
          nextAttemptAt: now + Math.min(30_000 * 2 ** Math.min(entry.attempts, 10), 15 * 60_000),
          lastError: String(reason).slice(0, 500),
        };
        const next = { ...meta, entryBytes: meta.entryBytes - storageBytes(key, entry) + storageBytes(key, updated) };
        if (totalBytes(next) > maxBytes) throw capacityError();
        await storage.set({ [key]: updated, [META_KEY]: next });
        meta = next;
        return updated;
      });
    },
  });
}

