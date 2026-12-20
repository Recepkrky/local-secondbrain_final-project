import { ADAPTERS } from "./adapters.js";

export const SETTINGS_KEY = "collector.settings";
// Core's local receiver. A fresh install (or a remove and load again, which clears the
// extension's storage) delivers to it straight away; an empty value saved in the options
// still pauses delivery.
export const DEFAULT_BACKEND_URL = "http://127.0.0.1:8000/events";


export function defaultSettings() {
  return {
    adapters: Object.fromEntries(ADAPTERS.map((adapter) => [adapter.id, true])),
    backendUrl: DEFAULT_BACKEND_URL,
    debug: false,
  };
}


export function normalizeSettings(stored = {}) {
  const defaults = defaultSettings();
  return {
    adapters: Object.fromEntries(ADAPTERS.map(({ id }) =>
      [id, typeof stored?.adapters?.[id] === "boolean" ? stored.adapters[id] : defaults.adapters[id]])),
    backendUrl: typeof stored?.backendUrl === "string" ? stored.backendUrl : defaults.backendUrl,
    debug: stored?.debug === true,
  };
}


export function validateSettings(settings) {
  const ids = ADAPTERS.map(({ id }) => id);
  if (!settings || Object.keys(settings).length !== 3 ||
      ["adapters", "backendUrl", "debug"].some((key) => !Object.hasOwn(settings, key)) ||
      typeof settings.debug !== "boolean" || typeof settings.backendUrl !== "string" ||
      settings.backendUrl.length > 2048 ||
      !settings.adapters || Object.keys(settings.adapters).length !== ids.length ||
      ids.some((id) => !Object.hasOwn(settings.adapters, id) || typeof settings.adapters[id] !== "boolean")) {
    throw new Error("Invalid extension settings");
  }

  const backendUrl = settings.backendUrl.trim();
  if (backendUrl) {
    const url = new URL(backendUrl);
    if (!["http:", "https:"].includes(url.protocol) ||
        !["localhost", "127.0.0.1", "[::1]"].includes(url.hostname) ||
        url.username || url.password || url.search || url.hash) {
      throw new Error("Use a local HTTP(S) URL without credentials, query, or fragment");
    }
  }
  return { adapters: { ...settings.adapters }, backendUrl, debug: settings.debug };
}
