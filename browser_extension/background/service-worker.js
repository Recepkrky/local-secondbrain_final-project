import "../shared/events.js";
import "../shared/logger.js";
import { ADAPTERS, adapterMatchesUrl, getAdapter } from "../shared/adapters.js";
import { SETTINGS_KEY, normalizeSettings, validateSettings } from "../shared/settings.js";
import { createQueue } from "./queue.js";
import { createTransport, DELIVERY_ALARM } from "./transport.js";

const log = globalThis.SecondBrainLogger;


function fail(message, code = "INVALID_MESSAGE") {
  const error = new Error(message);
  error.code = code;
  throw error;
}


export function createController(api, queue = createQueue(api.storage.local), fetchRequest = globalThis.fetch) {
  let ready;
  let settings;
  let settingsWork = Promise.resolve();
  const transport = createTransport(queue, () => settings?.backendUrl ?? "", fetchRequest);

  function kickDelivery() {
    void transport.kick().catch((error) => log.error("Delivery failed", error.message));
  }


  function isOptions(sender) {
    if (sender.id !== api.runtime.id || !sender.url) return false;
    const url = new URL(sender.url);
    const expected = new URL(api.runtime.getURL("options/options.html"));
    return url.protocol === expected.protocol && url.host === expected.host && url.pathname === expected.pathname;
  }


  function isContent(sender) {
    return sender.id === api.runtime.id && Number.isInteger(sender.tab?.id) &&
      sender.frameId === 0 && ADAPTERS.some((adapter) => adapterMatchesUrl(adapter, sender.url));
  }


  async function syncScripts(nextSettings) {
    const existing = await api.scripting.getRegisteredContentScripts();
    const desired = ADAPTERS.filter(({ id }) => nextSettings.adapters[id]).map((adapter) => ({
      id: `secondbrain-${adapter.id}`,
      matches: adapter.matches,
      js: ["shared/events.js", "shared/logger.js", ...adapter.scripts],
      runAt: "document_idle",
      allFrames: false,
      persistAcrossSessions: true,
      world: "ISOLATED",
    }));
    const removed = existing.filter((script) => script.id.startsWith("secondbrain-") &&
      !desired.some((wanted) => wanted.id === script.id)).map(({ id }) => id);
    if (removed.length) await api.scripting.unregisterContentScripts({ ids: removed });
    const updated = desired.filter(({ id }) => existing.some((script) => script.id === id));
    const added = desired.filter(({ id }) => !existing.some((script) => script.id === id));
    if (updated.length) await api.scripting.updateContentScripts(updated);
    if (added.length) await api.scripting.registerContentScripts(added);
  }


  function initialize() {
    ready ??= (async () => {
      await api.storage.local.setAccessLevel({ accessLevel: "TRUSTED_CONTEXTS" });
      settings = normalizeSettings((await api.storage.local.get(SETTINGS_KEY))[SETTINGS_KEY]);
      await api.storage.local.set({ [SETTINGS_KEY]: settings });
      log.setDebug(settings.debug);
      await queue.initialize();
      await syncScripts(settings);
      if (api.alarms) await api.alarms.create(DELIVERY_ALARM, { periodInMinutes: 1 });
      kickDelivery();
    })();
    return ready;
  }


  async function updateSettings(candidate) {
    const next = validateSettings(candidate);
    const operation = settingsWork.then(async () => {
      try {
        await syncScripts(next);
        await api.storage.local.set({ [SETTINGS_KEY]: next });
      } catch (error) {
        await syncScripts(settings).catch((rollback) => log.error("Could not restore adapter registration", rollback.message));
        throw error;
      }
      settings = next;
      log.setDebug(settings.debug);
      kickDelivery();
      return { ok: true, settings: structuredClone(settings) };
    });
    settingsWork = operation.catch(() => {});
    return operation;
  }


  async function handleMessage(message, sender) {
    try {
      if (sender?.id !== api.runtime.id) fail("Unknown message sender", "UNAUTHORIZED");
      await initialize();
      if (!message || typeof message.kind !== "string") fail("Missing message kind");

      if (message.kind === "settings:get") {
        if (!isOptions(sender) && !isContent(sender)) fail("Settings are unavailable to this sender", "UNAUTHORIZED");
        return { ok: true, settings: structuredClone(settings) };
      }
      if (message.kind === "settings:update") {
        if (!isOptions(sender)) fail("Only the options page can change settings", "UNAUTHORIZED");
        return await updateSettings(message.settings);
      }
      if (message.kind === "queue:status") {
        if (!isOptions(sender)) fail("Only the options page can inspect the queue", "UNAUTHORIZED");
        return { ok: true, queue: { ...await queue.getStatus(), transportEnabled: Boolean(settings.backendUrl) } };
      }
      if (message.kind !== "adapter:event") fail("Unknown message kind");
      if (!isContent(sender)) fail("Events must come from a registered website", "UNAUTHORIZED");

      const event = globalThis.SecondBrainEvents.validateEvent(message.event);
      const adapter = getAdapter(event.adapter);
      if (!adapter || !adapterMatchesUrl(adapter, sender.url) ||
          !adapterMatchesUrl(adapter, event.url) || new URL(sender.url).origin !== new URL(event.url).origin) {
        fail("Event adapter and page do not match the sender", "UNAUTHORIZED");
      }
      await settingsWork;
      if (!settings.adapters[event.adapter]) fail("This adapter is disabled", "ADAPTER_DISABLED");

      const result = await queue.enqueue(event);
      log.debug("Event saved", { id: event.id, adapter: event.adapter, type: event.type, count: result.status.count });
      kickDelivery();
      return { ok: true, id: event.id, duplicate: result.duplicate, queued: result.status.count };
    } catch (error) {
      log.warn("Message rejected", { code: error.code ?? "INVALID_MESSAGE", message: error.message });
      return { ok: false, error: { code: error.code ?? "INVALID_MESSAGE", message: error.message } };
    }
  }


  async function handleAlarm(alarm) {
    if (alarm.name !== DELIVERY_ALARM) return;
    await initialize();
    await transport.kick();
  }

  return { initialize, handleMessage, handleAlarm };
}


if (globalThis.chrome?.runtime?.id) {
  const controller = createController(chrome);

  // Register listeners synchronously; async responses keep their message channel open.
  chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
    controller.handleMessage(message, sender).then(sendResponse);
    return true;
  });
  chrome.runtime.onInstalled.addListener(() => controller.initialize().catch((error) => log.error("Startup failed", error.message)));
  chrome.runtime.onStartup.addListener(() => controller.initialize().catch((error) => log.error("Startup failed", error.message)));
  chrome.action.onClicked.addListener(() => chrome.runtime.openOptionsPage());
  chrome.alarms.onAlarm.addListener((alarm) => controller.handleAlarm(alarm)
    .catch((error) => log.error("Delivery alarm failed", error.message)));

  controller.initialize().catch((error) => log.error("Startup failed", error.message));
}
