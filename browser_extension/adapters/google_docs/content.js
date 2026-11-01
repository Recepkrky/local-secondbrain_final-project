(() => {
  if (globalThis.SecondBrainGoogleDocs) return;

  const selectors = SecondBrainGoogleDocsSelectors;
  let capturedKey = null;
  let routeKey = null;
  let failedKey = null;
  let pending = null;


  function documentContext() {
    const url = new URL(location.href);
    const match = url.pathname.match(/^\/document\/(?:u\/(\d+)\/)?d\/([\w-]+)(?:\/(?:edit|view|preview))?\/?$/);
    if (url.origin !== "https://docs.google.com" || !match) return null;
    const documentId = match[2];
    const tabId = url.searchParams.get("tab") ?? "";
    const account = url.searchParams.get("authuser") ?? match[1] ?? "";
    return { documentId, tabId, account, key: JSON.stringify([documentId, tabId, account]) };
  }


  function exportUrl(context) {
    const url = new URL(`/document/d/${context.documentId}/export`, "https://docs.google.com");
    url.searchParams.set("format", "txt");
    if (context.tabId) url.searchParams.set("tab", context.tabId);
    if (context.account) url.searchParams.set("authuser", context.account);
    return url.href;
  }


  function title() {
    return document.querySelector(selectors.title)?.value?.trim() ?? "";
  }


  function stillViewing(context) {
    return !document.hidden && documentContext()?.key === context.key;
  }


  async function capture() {
    const context = documentContext();
    if (routeKey !== (context?.key ?? null)) {
      routeKey = context?.key ?? null;
      capturedKey = null;
      failedKey = null;
    }
    if (!context || document.hidden) { pending?.controller.abort(); return; }
    if (pending) {
      if (pending.key !== context.key) pending.controller.abort();
      return;
    }
    if (capturedKey === context.key || failedKey === context.key || !title()
        || !document.querySelector(selectors.editor)) return;

    const request = { key: context.key, controller: new AbortController() };
    pending = request;
    const timeout = setTimeout(() => request.controller.abort(), 20000);
    try {
      const settings = await SecondBrainEvents.getSettings();
      if (!settings.adapters.google_docs || !stillViewing(context) || request.controller.signal.aborted) return;

      // Authenticate at Docs; the signed download redirect needs no cookies.
      const response = await fetch(exportUrl(context), {
        credentials: "same-origin", cache: "no-store", signal: request.controller.signal,
      });
      if (!response.ok) throw new Error(`Text export failed (HTTP ${response.status}).`);
      if (!/^text\/plain(?:;|$)/i.test(response.headers.get("content-type") ?? "")) {
        throw new Error("Google Docs did not return plain text. Check document access and export permissions.");
      }
      const content = await response.text();
      if (!stillViewing(context) || request.controller.signal.aborted) return;
      const currentSettings = await SecondBrainEvents.getSettings();
      if (!currentSettings.adapters.google_docs || !stillViewing(context) || request.controller.signal.aborted) return;

      const record = await SecondBrainEvents.createItem({
        adapter: "google_docs", sourceId: JSON.stringify([context.documentId, context.tabId || null]),
        type: "document_viewed",
        data: {
          documentId: context.documentId, tabId: context.tabId || null,
          title: title(), content, source: "saved_text_export",
          documentUrl: `https://docs.google.com/document/d/${context.documentId}/edit`,
        },
      });
      if (!stillViewing(context) || request.controller.signal.aborted) return;
      console.log("[Second Brain][Google Docs] Document viewed", record);
      await SecondBrainEvents.sendEvent(record);
      capturedKey = context.key;
      failedKey = null;
    } catch (error) {
      if (stillViewing(context)) {
        failedKey = context.key;
        SecondBrainLogger.warn("[Google Docs] Could not capture saved text. Refresh the tab to retry.", error.message);
      }
    } finally {
      clearTimeout(timeout);
      pending = null;
    }
  }


  // A route check catches tab switches made with history.pushState too.
  setInterval(() => { void capture(); }, 1000);
  window.addEventListener("popstate", () => { void capture(); });
  window.addEventListener("hashchange", () => { void capture(); });
  window.addEventListener("pagehide", () => pending?.controller.abort());
  document.addEventListener("visibilitychange", () => { void capture(); });
  globalThis.SecondBrainGoogleDocs = Object.freeze({ documentContext, exportUrl });

  console.info("[Second Brain][Google Docs] Adapter loaded (saved-text export).");
  SecondBrainEvents.getSettings().then((settings) => {
    console.info(`[Second Brain][Google Docs] Adapter ${settings.adapters.google_docs ? "enabled" : "disabled"}.`);
    void capture();
  }).catch((error) => SecondBrainLogger.warn("[Google Docs] Cannot connect to extension. Reload the extension and this tab.", error.message));
})();
