(() => {
  if (globalThis.SecondBrainOutlook) return;

  const selectors = SecondBrainOutlookSelectors;
  const MAX_SUBJECT = 500;
  const MAX_BODY = 50000;
  // Outlook pads names and addresses with zero-width spaces and draws chip icons (the remove "x")
  // with private-use font characters; neither is text.
  const INVISIBLE = /[\u200b-\u200d\ufeff\ue000-\uf8ff]/g;
  const clean = (text) => (text ?? "").replace(INVISIBLE, "").replace(/\s+/g, " ").trim();
  const clip = (text, max) => (text ?? "").trim().slice(0, max);
  const emails = (text) => text?.match(
    /[^\s<>,;"()\u200b-\u200d\ufeff\ue000-\uf8ff]+@[^\s<>,;"()\u200b-\u200d\ufeff\ue000-\uf8ff]+\.[^\s<>,;"()\u200b-\u200d\ufeff\ue000-\uf8ff]+/g,
  ) ?? [];

  const viewed = new Set();
  let observed = new WeakSet();
  let route = currentRouteKey();
  let scanTimer = null;
  let scanning = false;
  let scanAgain = false;


  function isMailPath() {
    return /^\/mail(\/|$)/i.test(location.pathname);
  }


  function isSentFolder() {
    return /^\/mail\/(?:\d+\/)?sentitems(\/|$)/i.test(location.pathname);
  }


  function currentRouteKey() {
    return `${location.pathname}${location.hash.split("?")[0]}`;
  }


  function messageIdFromUrl() {
    const match = location.pathname.match(/\/id\/([^/?#]+)/i) ?? location.hash.match(/\/id\/([^/?#]+)/i);
    if (!match) return null;
    try {
      return decodeURIComponent(match[1]).trim() || null;
    } catch {
      return match[1].trim() || null;
    }
  }


  function detectAccount() {
    const node = document.querySelector(selectors.account);
    if (!node) return null;
    const raw = node.getAttribute("data-account-email")
      ?? node.getAttribute("aria-label")
      ?? node.getAttribute("title")
      ?? node.textContent
      ?? "";
    const found = emails(raw)[0];
    return found ? found.toLowerCase() : null;
  }


  function address(element) {
    const explicit = element.getAttribute("data-email")
      ?? element.getAttribute("email")
      ?? element.getAttribute("data-recipient-email")
      ?? element.getAttribute("data-persona-email")
      ?? element.getAttribute("data-sender-email")
      ?? "";
    const emailCandidate = emails(explicit)[0]
      ?? emails(element.getAttribute("title"))[0]
      ?? emails(element.getAttribute("aria-label"))[0]
      ?? emails(element.textContent)[0]
      ?? "";
    const rawName = element.getAttribute("data-name")
      ?? element.getAttribute("name")
      ?? element.textContent
      ?? "";
    let name = clean(rawName);
    if (emailCandidate && name.toLowerCase() === emailCandidate.toLowerCase()) {
      name = "";
    } else if (emailCandidate) {
      name = clean(name.replace(new RegExp(`<?${emailCandidate.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}>?`, "ig"), ""));
    }
    return { email: emailCandidate, name };
  }


  function composeRecipients(compose, kind) {
    const selector = selectors.recipientFields[kind];
    if (!selector) return [];
    const result = new Map();
    for (const field of compose.querySelectorAll(selector)) {
      for (const chip of field.querySelectorAll(selectors.recipientChip)) {
        const entry = address(chip);
        if (entry.email) result.set(entry.email.toLowerCase(), entry);
      }
      const inputs = field.matches("input, textarea") ? [field] : field.querySelectorAll(selectors.recipientInput);
      for (const input of inputs) {
        if (input.type === "password" || input.type === "file") continue;
        for (const email of emails(input.value)) {
          if (!result.has(email.toLowerCase())) result.set(email.toLowerCase(), { email, name: "" });
        }
      }
      // Current Outlook web: the To/Cc field is itself contenteditable; an address typed but not
      // turned into a chip yet is only its text.
      if (field.getAttribute?.("contenteditable") === "true") {
        for (const email of emails(field.textContent)) {
          if (!result.has(email.toLowerCase())) result.set(email.toLowerCase(), { email, name: "" });
        }
      }
    }
    return [...result.values()];
  }


  function readCompose(compose) {
    const body = compose.querySelector(selectors.composeBody);
    if (!body) return null;
    const subjectInput = compose.querySelector(selectors.composeSubject);
    const subject = subjectInput && subjectInput.type !== "password"
      ? subjectInput.value
      : document.querySelector(selectors.threadSubject)?.innerText ?? "";
    return {
      subject: clip(subject, MAX_SUBJECT),
      body: clip(body.innerText ?? body.textContent ?? "", MAX_BODY),
      to: composeRecipients(compose, "to"),
      cc: composeRecipients(compose, "cc"),
      bcc: composeRecipients(compose, "bcc"),
    };
  }


  function isCollapsed(message) {
    if (message.getAttribute("aria-expanded") === "false") return true;
    const toggle = message.querySelector("[aria-expanded]");
    if (toggle && toggle.getAttribute("aria-expanded") === "false"
        && !message.querySelector(selectors.messageBody)) {
      return true;
    }
    return false;
  }


  function readMessage(message) {
    if (isSentFolder() || isCollapsed(message)) return null;
    if (message.getAttribute("data-is-own") === "true") return null;

    const body = message.querySelector(selectors.messageBody);
    const senderNode = message.querySelector(selectors.sender);
    if (!body || !senderNode || !body.getClientRects().length) return null;

    const account = detectAccount();
    const from = address(senderNode);
    // Current Outlook web shows colleagues by name only ("From: Jane Doe"); the address is in a
    // hover card. The name is enough for reminders, so keep the message without the address.
    if (!from.email) {
      from.name = clean((senderNode.getAttribute("aria-label") ?? "")
        .replace(/^(?:from|sender|kimden|gönderen)\s*:\s*/i, "")) || from.name;
    }
    if (!from.email && !from.name) return null;
    if (account && from.email && from.email.toLowerCase() === account) return null;

    const messageId = (
      message.getAttribute("data-message-id")
      ?? message.getAttribute("data-itemid")
      ?? message.getAttribute("data-convid")
      ?? message.closest("[data-itempart-id]")?.getAttribute("data-itempart-id")
      ?? messageIdFromUrl()
      ?? ""
    ).trim();
    if (!messageId) return null;

    const recipientMap = new Map();
    for (const container of message.querySelectorAll(selectors.recipientContainer)) {
      const nodes = container.querySelectorAll(selectors.addressNode);
      for (const node of nodes) {
        const entry = address(node);
        if (entry.email && entry.email.toLowerCase() !== from.email.toLowerCase()) {
          recipientMap.set(entry.email.toLowerCase(), entry);
        }
      }
      if (!nodes.length) {
        for (const email of emails(container.textContent)) {
          if (email.toLowerCase() !== from.email.toLowerCase()) {
            recipientMap.set(email.toLowerCase(), { email, name: "" });
          }
        }
      }
      if (!nodes.length && !emails(container.textContent).length) {
        // Name-only recipients (current Outlook web): one button per person.
        for (const person of container.querySelectorAll("[role='button']")) {
          const name = clean(person.getAttribute("aria-label") || person.textContent);
          if (name) recipientMap.set(`name:${name.toLowerCase()}`, { email: "", name });
        }
      }
    }

    const subjectNode = message.querySelector(selectors.threadSubject)
      ?? document.querySelector(selectors.readingPane)?.querySelector(selectors.threadSubject)
      ?? document.querySelector(selectors.threadSubject);

    return {
      account,
      messageId,
      subject: clip(subjectNode?.innerText ?? subjectNode?.textContent ?? "", MAX_SUBJECT),
      sender: from,
      recipients: [...recipientMap.values()],
      body: clip(body.innerText ?? body.textContent ?? "", MAX_BODY),
    };
  }


  async function logSend(payload) {
    try {
      if (document.hidden) return;
      const record = SecondBrainEvents.createEvent({
        mainType: "event",
        adapter: "outlook",
        type: "email_send_clicked",
        data: payload,
      });
      const settings = await SecondBrainEvents.getSettings();
      if (settings.adapters.outlook && !document.hidden) {
        console.log("[Second Brain][Outlook] Send clicked", record);
        await SecondBrainEvents.sendEvent(record);
      }
    } catch (error) {
      SecondBrainLogger.warn("[Outlook] Cannot read settings. Reload the extension and this tab.", error.message);
    }
  }


  // Current Outlook web marks the compose form with no label or data attribute: it is the nearest
  // ancestor of the Send button that holds a message body editor.
  function composeAround(button) {
    for (let node = button.parentElement; node && node !== document.body; node = node.parentElement) {
      if (node.querySelector(selectors.composeBody)) return node;
    }
    return null;
  }


  function onClick(event) {
    if (!event.isTrusted || !isMailPath() || document.hidden) return;
    const target = event.target?.closest ? event.target : event.target?.parentElement;
    const button = target?.closest(selectors.send);
    if (!button || button.disabled || button.getAttribute("aria-disabled") === "true") return;
    const compose = button.closest(selectors.compose) ?? composeAround(button);
    const payload = compose && readCompose(compose);
    if (payload) void logSend(payload);
    else SecondBrainLogger.warn("[Outlook] Could not read the compose form for this Send button.");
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
      const nextRoute = currentRouteKey();
      if (nextRoute !== route) {
        viewed.clear();
        intersection.disconnect();
        observed = new WeakSet();
        route = nextRoute;
      }
      if (!isMailPath() || document.hidden) return;
      const settings = await SecondBrainEvents.getSettings();
      if (!settings.adapters.outlook || document.hidden || currentRouteKey() !== nextRoute) return;

      const root = document.querySelector(selectors.readingPane) ?? document;
      const nodes = root.querySelectorAll(selectors.message);
      for (const message of nodes) {
        if (message.closest(selectors.compose)) continue;
        const body = message.querySelector(selectors.messageBody);
        if (body && !observed.has(body)) {
          observed.add(body);
          intersection.observe(body);
        }
        if (!body || !inViewport(body)) continue;
        const payload = readMessage(message);
        if (!payload || viewed.has(payload.messageId)) continue;
        const record = await SecondBrainEvents.createItem({
          adapter: "outlook",
          sourceId: JSON.stringify([payload.account, payload.messageId]),
          type: "email_viewed",
          data: payload,
        });
        if (document.hidden || currentRouteKey() !== nextRoute) return;
        console.log("[Second Brain][Outlook] Email viewed", record);
        await SecondBrainEvents.sendEvent(record);
        viewed.add(payload.messageId);
      }
    } catch (error) {
      SecondBrainLogger.warn("[Outlook] Cannot read viewed messages.", error.message);
    } finally {
      scanning = false;
      if (scanAgain) { scanAgain = false; scheduleScan(); }
    }
  }


  document.addEventListener("click", onClick, { capture: true, passive: true });
  const intersection = new IntersectionObserver(scheduleScan);
  const observer = new MutationObserver(scheduleScan);
  observer.observe(document.body, {
    subtree: true,
    childList: true,
    characterData: true,
    attributes: true,
    attributeFilter: ["class", "style", "aria-expanded", "data-message-id", "data-itemid"],
  });
  window.addEventListener("hashchange", scheduleScan);
  window.addEventListener("popstate", scheduleScan);
  document.addEventListener("visibilitychange", scheduleScan);

  globalThis.SecondBrainOutlook = Object.freeze({ readCompose, readMessage, detectAccount });
  console.info("[Second Brain][Outlook] Adapter loaded.");
  SecondBrainEvents.getSettings().then((settings) => {
    console.info(`[Second Brain][Outlook] Adapter ${settings.adapters.outlook ? "enabled" : "disabled"}.`);
  }).catch((error) => SecondBrainLogger.warn("[Outlook] Cannot connect to extension.", error.message));
  scheduleScan();
})();
