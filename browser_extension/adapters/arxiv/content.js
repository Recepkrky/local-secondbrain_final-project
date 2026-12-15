(() => {
  if (globalThis.SecondBrainArxiv) return;

  const selectors = SecondBrainArxivSelectors;
  const clean = text => (text ?? "").replace(/\s+/g, " ").trim();
  let route = null;
  let captured = false;
  let scanning = false;


  function paperContext() {
    const url = new URL(location.href);
    if (!["https://arxiv.org", "https://www.arxiv.org"].includes(url.origin)) return null;
    const match = url.pathname.match(/^\/abs\/(\d{4}\.\d{4,5}(?:v\d+)?|[a-z][a-z0-9.-]*\/\d{7}(?:v\d+)?)\/?$/i);
    return match ? { paperId: match[1], url: `${url.origin}/abs/${match[1]}` } : null;
  }


  function withoutLabel(element) {
    const copy = element.cloneNode(true);
    copy.querySelectorAll(selectors.descriptor).forEach(label => label.remove());
    return clean(copy.textContent);
  }


  function readPaper() {
    const context = paperContext();
    const titleElement = document.querySelector(selectors.title);
    const abstractElement = document.querySelector(selectors.abstract);
    if (!context || !titleElement || !abstractElement) return null;

    // Citation metadata preserves the source text when MathJax renders formulas.
    const title = clean(document.querySelector(selectors.titleMetadata)?.content) || withoutLabel(titleElement);
    const abstract = clean(document.querySelector(selectors.abstractMetadata)?.content) || withoutLabel(abstractElement);
    return title && abstract ? { ...context, title, abstract } : null;
  }


  async function scan() {
    const context = paperContext();
    if (route !== context?.url) { route = context?.url; captured = false; }
    if (!context || document.hidden || captured || scanning) return;
    scanning = true;
    try {
      const settings = await SecondBrainEvents.getSettings();
      if (!settings.adapters.arxiv || document.hidden || paperContext()?.url !== context.url) return;
      const payload = readPaper();
      if (!payload) return;
      const record = await SecondBrainEvents.createItem({
        adapter: "arxiv", sourceId: payload.paperId.replace(/v\d+$/i, "").toLowerCase(),
        type: "paper_viewed", data: payload,
      });
      if (document.hidden || paperContext()?.url !== context.url) return;
      console.log("[Second Brain][arXiv] Paper viewed", record);
      await SecondBrainEvents.sendEvent(record);
      captured = true;
    } catch (error) {
      if (paperContext()?.url === context.url) captured = true;
      SecondBrainLogger.warn("[arXiv] Cannot capture paper. Reload the extension and this tab.", error.message);
    } finally {
      scanning = false;
    }
  }


  setInterval(() => { void scan(); }, 1000);
  window.addEventListener("popstate", () => { void scan(); });
  document.addEventListener("visibilitychange", () => { void scan(); });
  globalThis.SecondBrainArxiv = Object.freeze({ paperContext, readPaper });

  console.info("[Second Brain][arXiv] Adapter loaded.");
  SecondBrainEvents.getSettings().then(settings => {
    console.info(`[Second Brain][arXiv] Adapter ${settings.adapters.arxiv ? "enabled" : "disabled"}.`);
    void scan();
  }).catch(error => SecondBrainLogger.warn("[arXiv] Cannot connect to extension.", error.message));
})();
