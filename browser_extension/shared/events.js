(() => {
  const SCHEMA_VERSION = 1;
  const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
  const NAME = /^[a-z][a-z0-9_]{0,63}$/;
  const FIELDS = ["schemaVersion", "id", "itemId", "mainType", "adapter", "type", "occurredAt", "url", "title", "data"];


  function isObject(value) {
    return value !== null && !Array.isArray(value) &&
      (Object.getPrototypeOf(value) === Object.prototype || Object.getPrototypeOf(value) === null);
  }


  function checkJson(value, ancestors = new Set(), depth = 0) {
    if (depth > 20) throw new Error("Event data is nested too deeply");
    if (value === null || typeof value === "string" || typeof value === "boolean") return;
    if (typeof value === "number" && Number.isFinite(value)) return;
    if (!Array.isArray(value) && !isObject(value)) throw new Error("Event data must contain JSON values only");
    if (ancestors.has(value)) throw new Error("Event data cannot contain circular references");

    ancestors.add(value);
    for (const item of Object.values(value)) checkJson(item, ancestors, depth + 1);
    ancestors.delete(value);
  }


  function validateEvent(event) {
    if (!isObject(event) || Object.keys(event).length !== FIELDS.length ||
        FIELDS.some((field) => !Object.hasOwn(event, field))) {
      throw new Error("Event fields do not match the shared schema");
    }
    if (event.schemaVersion !== SCHEMA_VERSION) throw new Error("Unsupported event schema version");
    if (typeof event.id !== "string" || !UUID.test(event.id)) throw new Error("Event id must be a UUID v4");
    if (!["item", "event"].includes(event.mainType)) throw new Error("mainType must be item or event");
    if (event.itemId !== null && (typeof event.itemId !== "string" || !/^[a-f0-9]{64}$/.test(event.itemId))) {
      throw new Error("itemId must be a SHA-256 hex digest or null");
    }
    if (event.mainType === "item" && event.itemId === null) throw new Error("Items require a stable itemId");
    if (typeof event.adapter !== "string" || !NAME.test(event.adapter)) throw new Error("Invalid adapter name");
    if (typeof event.type !== "string" || !NAME.test(event.type)) throw new Error("Invalid event type");
    if (typeof event.occurredAt !== "string" || !Number.isFinite(Date.parse(event.occurredAt)) ||
        new Date(event.occurredAt).toISOString() !== event.occurredAt) {
      throw new Error("Event occurredAt must be an ISO timestamp");
    }
    if (typeof event.url !== "string" || event.url.length > 8192) throw new Error("Invalid event URL");
    if (!["https:", "http:"].includes(new URL(event.url).protocol)) throw new Error("Invalid event URL protocol");
    if (typeof event.title !== "string" || event.title.length > 4096) throw new Error("Invalid page title");
    if (!isObject(event.data)) throw new Error("Event data must be an object");

    checkJson(event.data);
    return JSON.parse(JSON.stringify(event));
  }


  function createEvent({ mainType, itemId = null, adapter, type, url = globalThis.location?.href,
    title = globalThis.document?.title ?? "", data = {} }) {
    return validateEvent({
      schemaVersion: SCHEMA_VERSION,
      id: crypto.randomUUID(),
      itemId,
      mainType,
      adapter,
      type,
      occurredAt: new Date().toISOString(),
      url,
      title,
      data,
    });
  }


  async function createItemId(adapter, sourceId) {
    if (typeof adapter !== "string" || !NAME.test(adapter)) throw new Error("Invalid adapter name");
    if (typeof sourceId !== "string" || !sourceId.trim() || sourceId.length > 8192) {
      throw new Error("A non-empty source identity is required");
    }
    const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(`${adapter}:${sourceId}`));
    return [...new Uint8Array(digest)].map(byte => byte.toString(16).padStart(2, "0")).join("");
  }


  async function createItem({ adapter, sourceId, type, url = globalThis.location?.href,
    title = globalThis.document?.title ?? "", data = {} }) {
    checkJson(data);
    const snapshot = JSON.parse(JSON.stringify(data));
    const itemId = await createItemId(adapter, sourceId);
    return createEvent({ mainType: "item", itemId, adapter, type, url, title, data: snapshot });
  }


  async function sendEvent(event) {
    const response = await chrome.runtime.sendMessage({ kind: "adapter:event", event: validateEvent(event) });
    if (!response?.ok) {
      const error = new Error(response?.error?.message ?? "The event could not be saved");
      error.code = response?.error?.code ?? "NO_RESPONSE";
      throw error;
    }
    return response;
  }


  async function getSettings() {
    const response = await chrome.runtime.sendMessage({ kind: "settings:get" });
    if (!response?.ok) throw new Error(response?.error?.message ?? "Settings unavailable");
    return response.settings;
  }


  // Classic content scripts and the module worker share this API via side-effect imports.
  globalThis.SecondBrainEvents = Object.freeze({ SCHEMA_VERSION, createEvent, createItem, createItemId, validateEvent, sendEvent, getSettings });
})();
