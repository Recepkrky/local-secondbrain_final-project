(() => {
  if (globalThis.SecondBrainGitHub) return;

  const selectors = SecondBrainGitHubSelectors;
  let route = null;
  let captured = false;
  let scanning = false;


  function repositoryContext() {
    const url = new URL(location.href);
    if (url.origin !== "https://github.com") return null;
    const match = url.pathname.match(/^\/([a-z0-9-]+)\/([a-z0-9_.-]+)\/?$/i);
    if (!match) return null;
    const fullName = `${match[1]}/${match[2]}`;
    return { owner: match[1], repository: match[2], fullName,
      key: fullName.toLowerCase(), url: `https://github.com/${fullName}` };
  }


  function readmeElement(context) {
    const fullName = document.querySelector(selectors.repositoryName)?.content;
    if (fullName?.toLowerCase() !== context.key) return null;
    const navigation = document.querySelector(selectors.navigation);
    if (navigation) {
      const selected = navigation.querySelector(selectors.selectedTab);
      const label = selected?.querySelector(selectors.tabText)?.textContent ?? selected?.textContent;
      if (label?.trim().toLowerCase() !== "readme") return null;
      return navigation.parentElement?.parentElement?.querySelector(selectors.rendered) ?? null;
    }
    return document.querySelector(selectors.legacyReadme);
  }


  function readReadme() {
    const context = repositoryContext();
    if (!context) return null;
    const repositoryId = document.querySelector(selectors.repositoryId)?.content;
    const article = readmeElement(context);
    if (!/^\d+$/.test(repositoryId ?? "") || !article?.getClientRects().length) return null;
    const content = article.innerText.trim();
    return content ? { repositoryId, owner: context.owner, repository: context.repository,
      repositoryUrl: context.url, content } : null;
  }


  async function scan() {
    const context = repositoryContext();
    if (route !== context?.key) { route = context?.key; captured = false; }
    if (!context || document.hidden || captured || scanning) return;
    scanning = true;
    try {
      const settings = await SecondBrainEvents.getSettings();
      if (!settings.adapters.github || document.hidden || repositoryContext()?.key !== context.key) return;
      const payload = readReadme();
      if (!payload) return;

      // The numeric repository ID survives owner/name changes.
      const record = await SecondBrainEvents.createItem({
        adapter: "github", sourceId: payload.repositoryId, type: "repository_readme_viewed", data: payload,
      });
      if (document.hidden || repositoryContext()?.key !== context.key || !readmeElement(context)) return;
      console.log("[Second Brain][GitHub] README viewed", record);
      await SecondBrainEvents.sendEvent(record);
      captured = true;
    } catch (error) {
      if (repositoryContext()?.key === context.key) captured = true;
      SecondBrainLogger.warn("[GitHub] Cannot capture README. Reload the extension and this tab.", error.message);
    } finally {
      scanning = false;
    }
  }


  setInterval(() => { void scan(); }, 1000);
  document.addEventListener("turbo:load", () => { void scan(); });
  document.addEventListener("turbo:render", () => { void scan(); });
  document.addEventListener("visibilitychange", () => { void scan(); });
  window.addEventListener("popstate", () => { void scan(); });
  globalThis.SecondBrainGitHub = Object.freeze({ repositoryContext, readReadme });

  console.info("[Second Brain][GitHub] Adapter loaded.");
  SecondBrainEvents.getSettings().then(settings => {
    console.info(`[Second Brain][GitHub] Adapter ${settings.adapters.github ? "enabled" : "disabled"}.`);
    void scan();
  }).catch(error => SecondBrainLogger.warn("[GitHub] Cannot connect to extension. Reload the extension and this tab.", error.message));
})();
