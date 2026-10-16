import "../shared/logger.js";
import { ADAPTERS } from "../shared/adapters.js";
import { SETTINGS_KEY } from "../shared/settings.js";
import { META_KEY } from "../background/queue.js";

const form = document.getElementById("settings-form");
const controls = document.getElementById("adapter-controls");
const saveButton = document.getElementById("save");
const status = document.getElementById("status");


function setStatus(message, state = "") {
  status.textContent = message;
  status.dataset.state = state;
}


async function request(message) {
  const response = await chrome.runtime.sendMessage(message);
  if (!response?.ok) throw new Error(response?.error?.message ?? "The extension did not respond");
  return response;
}


function displaySettings(settings) {
  for (const adapter of ADAPTERS) {
    document.getElementById(`adapter-${adapter.id}`).checked = settings.adapters[adapter.id];
  }
  form.elements.backendUrl.value = settings.backendUrl;
  form.elements.debug.checked = settings.debug;
  globalThis.SecondBrainLogger.setDebug(settings.debug);
}


async function refreshQueue() {
  const { queue } = await request({ kind: "queue:status" });
  document.getElementById("queue-count").textContent =
    `${queue.count.toLocaleString()} / ${queue.maxEvents.toLocaleString()} events`;
  const usage = document.getElementById("queue-usage");
  usage.max = queue.maxBytes;
  usage.value = Math.min(queue.bytes, queue.maxBytes);
  document.getElementById("queue-size").textContent =
    `${(queue.bytes / 1024 / 1024).toFixed(2)} / ${(queue.maxBytes / 1024 / 1024).toFixed(0)} MiB used`;
}


for (const adapter of ADAPTERS) {
  const label = document.createElement("label");
  label.className = "toggle";
  const checkbox = document.createElement("input");
  checkbox.type = "checkbox";
  checkbox.id = `adapter-${adapter.id}`;
  label.append(checkbox, document.createTextNode(adapter.name));
  controls.append(label);
}


form.addEventListener("submit", async (event) => {
  event.preventDefault();
  saveButton.disabled = true;
  setStatus("Saving…");
  try {
    const settings = {
      adapters: Object.fromEntries(ADAPTERS.map(({ id }) =>
        [id, document.getElementById(`adapter-${id}`).checked])),
      backendUrl: form.elements.backendUrl.value,
      debug: form.elements.debug.checked,
    };
    const response = await request({ kind: "settings:update", settings });
    displaySettings(response.settings);
    setStatus("Settings saved.", "success");
  } catch (error) {
    setStatus(error.message, "error");
  } finally {
    saveButton.disabled = false;
  }
});


try {
  displaySettings((await request({ kind: "settings:get" })).settings);
  await refreshQueue();
  saveButton.disabled = false;

  chrome.storage.onChanged.addListener((changes, area) => {
    if (area !== "local") return;
    if (changes[SETTINGS_KEY]?.newValue) displaySettings(changes[SETTINGS_KEY].newValue);
    if (changes[META_KEY]) refreshQueue().catch((error) => setStatus(error.message, "error"));
  });
} catch (error) {
  setStatus(`Could not initialize settings: ${error.message}`, "error");
}
