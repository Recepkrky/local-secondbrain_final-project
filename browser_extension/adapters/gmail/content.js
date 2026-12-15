(() => {
  if (globalThis.SecondBrainGmail) return;

  const selectors = SecondBrainGmailSelectors;
  const clean = (text) => (text ?? "").replace(/\s+/g, " ").trim();
  const emails = (text) => text?.match(/[^\s<>,;"()]+@[^\s<>,;"()]+\.[^\s<>,;"()]+/g) ?? [];
  const viewed = new Set();
  let observed = new WeakSet();
  let route = location.hash.split("?")[0];
  let scanTimer = null;
  let scanning = false;
  let scanAgain = false;


  function address(element) {
    return {
      email: element.getAttribute("email") ?? element.getAttribute("data-email")
        ?? element.getAttribute("data-hovercard-id") ?? "",
      name: clean(element.getAttribute("name") ?? element.getAttribute("data-name") ?? element.textContent),
    };
  }


  function recipients(compose, kind) {
    const result = new Map();
    for (const field of compose.querySelectorAll(`[name="${kind}"]`)) {
      for (const chip of field.querySelectorAll(selectors.recipientChip)) {
        const entry = address(chip);
        if (emails(entry.email).includes(entry.email)) result.set(entry.email.toLowerCase(), entry);
      }
      const inputs = field.matches("input, textarea") ? [field] : field.querySelectorAll(selectors.recipientInput);
      for (const input of inputs) {
        for (const email of emails(input.value)) {
          if (!result.has(email.toLowerCase())) result.set(email.toLowerCase(), { email, name: "" });
        }
      }
    }
    return [...result.values()];
  }


  function readCompose(compose) {
    const body = compose.querySelector(selectors.composeBody);
    if (!body) return null;

    return {
      subject: compose.querySelector(selectors.composeSubject)?.value
        ?? document.querySelector(selectors.threadSubject)?.innerText?.trim() ?? "",
      body: body.innerText.trim(),
      to: recipients(compose, "to"),
      cc: recipients(compose, "cc"),
      bcc: recipients(compose, "bcc"),
    };
  }


  function readMessage(message) {
    const body = message.querySelector(selectors.messageBody);
    const sender = message.querySelector(selectors.sender);
    if (!body || !sender || !body.getClientRects().length) return null;

    const account = emails(document.querySelector(selectors.account)?.getAttribute("aria-label"))[0];
    const from = address(sender);
    if (account && from.email.toLowerCase() === account.toLowerCase()) return null;

    const recipients = new Map();
    for (const recipient of message.querySelectorAll(selectors.messageRecipient)) {
      const entry = address(recipient);
      recipients.set(entry.email.toLowerCase(), entry);
    }

    return {
      account: account?.toLowerCase() ?? null,
      messageId: message.getAttribute("data-legacy-message-id") ?? message.getAttribute("data-message-id"),
      subject: document.querySelector(selectors.threadSubject)?.innerText?.trim() ?? "",
      sender: from,
      recipients: [...recipients.values()],
      body: body.innerText.trim(),
    };
  }


  async function logSend(payload) {
    try {
      const record = SecondBrainEvents.createEvent({
        mainType: "event", adapter: "gmail", type: "email_send_clicked", data: payload,
      });
      const settings = await SecondBrainEvents.getSettings();
      if (settings.adapters.gmail) {
        console.log("[Second Brain][Gmail] Send clicked", record);
        await SecondBrainEvents.sendEvent(record);
      }
    } catch (error) {
      SecondBrainLogger.warn("[Gmail] Cannot read settings. Reload the extension and this tab.", error.message);
    }
  }


  function onClick(event) {
    if (!event.isTrusted) return;
    const target = event.target?.closest ? event.target : event.target?.parentElement;
    const button = target?.closest(selectors.send);
    if (!button || button.getAttribute("aria-disabled") === "true") return;
    const compose = button.closest(selectors.compose);
    const payload = compose && readCompose(compose);
    if (payload) void logSend(payload);
    else SecondBrainLogger.warn("[Gmail] Could not read the compose window for this Send button.");
  }


  function inViewport(element) {
    const rect = element.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0 && rect.bottom > 0 && rect.top < innerHeight
      && rect.right > 0 && rect.left < innerWidth;
  }


  function scheduleScan() {
    if (scanTimer !== null) return;
    scanTimer = setTimeout(() => { scanTimer = null; void scanMessages(); }, 150);
  }


  async function scanMessages() {
    if (scanning) { scanAgain = true; return; }
    scanning = true;
    try {
      const currentRoute = location.hash.split("?")[0];
      if (currentRoute !== route) {
        viewed.clear();
        intersection.disconnect();
        observed = new WeakSet();
        route = currentRoute;
      }
      if (document.hidden) return;
      const settings = await SecondBrainEvents.getSettings();
      if (!settings.adapters.gmail || document.hidden || location.hash.split("?")[0] !== currentRoute) return;

      for (const message of document.querySelectorAll(selectors.message)) {
        const body = message.querySelector(selectors.messageBody);
        if (body && !observed.has(body)) { observed.add(body); intersection.observe(body); }
        if (!body || !inViewport(body)) continue;
        const payload = readMessage(message);
        if (!payload || viewed.has(payload.messageId)) continue;
        if (!payload.account || !payload.messageId) {
          SecondBrainLogger.warn("[Gmail] Cannot identify the mailbox/message; item capture skipped.");
          continue;
        }
        const record = await SecondBrainEvents.createItem({
          adapter: "gmail", sourceId: JSON.stringify([payload.account, payload.messageId]),
          type: "email_viewed", data: payload,
        });
        if (document.hidden || location.hash.split("?")[0] !== currentRoute) return;
        console.log("[Second Brain][Gmail] Email viewed", record);
        await SecondBrainEvents.sendEvent(record);
        viewed.add(payload.messageId);
      }
    } catch (error) {
      SecondBrainLogger.warn("[Gmail] Cannot read viewed messages.", error.message);
    } finally {
      scanning = false;
      if (scanAgain) { scanAgain = false; scheduleScan(); }
    }
  }


  // Snapshot the draft before Gmail clears it; do not stop the native send.
  document.addEventListener("click", onClick, { capture: true, passive: true });
  const intersection = new IntersectionObserver(scheduleScan);
  const observer = new MutationObserver(scheduleScan);
  observer.observe(document.body, {
    subtree: true, childList: true, characterData: true,
    attributes: true, attributeFilter: ["class", "style", "aria-expanded"],
  });
  window.addEventListener("hashchange", scheduleScan);
  document.addEventListener("visibilitychange", scheduleScan);

  globalThis.SecondBrainGmail = Object.freeze({ readCompose, readMessage });
  console.info("[Second Brain][Gmail] Adapter loaded.");
  SecondBrainEvents.getSettings().then((settings) => {
    console.info(`[Second Brain][Gmail] Adapter ${settings.adapters.gmail ? "enabled" : "disabled"}.`);
  }).catch((error) => SecondBrainLogger.warn("[Gmail] Cannot connect to extension.", error.message));
  scheduleScan();
})();
