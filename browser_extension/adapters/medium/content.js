(() => {
  if (globalThis.SecondBrainMedium) return;

  const selectors = SecondBrainMediumSelectors;
  const clean = text => (text ?? "").replace(/\s+/g, " ").trim();
  let route = null;
  let captured = false;
  let skipReported = false;
  let candidate = null;
  let scanning = false;


  function articleContext() {
    const url = new URL(location.href);
    if (!["https://medium.com", "https://www.medium.com"].includes(url.origin)) return null;
    const articleId = url.pathname.match(/-([a-f0-9]{12})\/?$/i)?.[1];
    return articleId ? { articleId, url: `${url.origin}${url.pathname}`, key: `${url.origin}${url.pathname}` } : null;
  }


  function isBlocked() {
    if ([...document.querySelectorAll(selectors.gate)].some(node => node.getClientRects().length)) return true;

    // Gate prompts can be outside <article>; ordinary Subscribe buttons are not gates.
    return [...document.querySelectorAll(selectors.gateText)].some(node => {
      if (node.closest(selectors.paragraphs) || !node.getClientRects().length) return false;
      const text = clean(node.textContent);
      return /^(?:create an account to read the full story\.?|(?:become a member|join medium|subscribe|upgrade)(?: to medium)? to (?:read|continue reading|access|unlock)(?: the)? (?:full )?(?:story|article).?|get unlimited access to this story\.?)$/i.test(text);
    });
  }


  function articleRoot(context) {
    const canonical = document.querySelector(selectors.canonical)?.href;
    if (canonical && new URL(canonical, location.href).pathname.replace(/\/$/, "")
        !== new URL(context.url).pathname.replace(/\/$/, "")) return null;
    const heading = document.querySelector(selectors.title);
    const section = heading?.closest("section");
    return heading && section ? { heading, section } : null;
  }


  function readArticle() {
    // Reject restricted pages before reading any article body text.
    if (isBlocked()) return null;
    const context = articleContext();
    const root = context && articleRoot(context);
    if (!root) return null;
    const parts = [...root.section.querySelectorAll(selectors.paragraphs)]
      .filter(node => node !== root.heading && !node.parentElement?.closest(selectors.paragraphs)
        && node.getClientRects().length)
      .map(node => node.innerText.trim()).filter(Boolean);
    const title = clean(root.heading.innerText);
    return title && parts.length ? { articleId: context.articleId, title, content: parts.join("\n\n"), url: context.url } : null;
  }


  async function scan() {
    const context = articleContext();
    if (route !== context?.key) {
      route = context?.key;
      captured = false;
      skipReported = false;
      candidate = null;
    }
    if (!context || document.hidden || captured || scanning) return;
    if (isBlocked()) {
      candidate = null;
      if (!skipReported) {
        console.info("[Second Brain][Medium] Restricted article skipped.");
        skipReported = true;
      }
      return;
    }
    const root = articleRoot(context);
    if (!root) { candidate = null; return; }
    const count = root.section.querySelectorAll(selectors.paragraphs).length;
    const signature = `${clean(root.heading.textContent)}:${count}`;
    if (!candidate || candidate.signature !== signature) {
      candidate = { signature, since: Date.now() };
      return;
    }
    if (Date.now() - candidate.since < 2000) return;

    scanning = true;
    try {
      const settings = await SecondBrainEvents.getSettings();
      if (!settings.adapters.medium || document.hidden || articleContext()?.key !== context.key || isBlocked()) return;
      const payload = readArticle();
      if (!payload) return;
      const record = await SecondBrainEvents.createItem({
        adapter: "medium", sourceId: payload.articleId.toLowerCase(), type: "article_viewed", data: payload,
      });
      if (document.hidden || articleContext()?.key !== context.key || isBlocked()) return;
      console.log("[Second Brain][Medium] Article viewed", record);
      await SecondBrainEvents.sendEvent(record);
      captured = true;
    } catch (error) {
      captured = true;
      SecondBrainLogger.warn("[Medium] Cannot capture article. Reload the extension and this tab.", error.message);
    } finally {
      scanning = false;
    }
  }


  setInterval(() => { void scan(); }, 500);
  window.addEventListener("popstate", () => { void scan(); });
  document.addEventListener("visibilitychange", () => {
    candidate = null;
    void scan();
  });
  globalThis.SecondBrainMedium = Object.freeze({ articleContext, isBlocked, readArticle });
  console.info("[Second Brain][Medium] Adapter loaded.");
  SecondBrainEvents.getSettings().then(settings => {
    console.info(`[Second Brain][Medium] Adapter ${settings.adapters.medium ? "enabled" : "disabled"}.`);
    void scan();
  }).catch(error => SecondBrainLogger.warn("[Medium] Cannot connect to extension.", error.message));
})();
