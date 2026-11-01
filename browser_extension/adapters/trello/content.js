(() => {
  if (globalThis.SecondBrainTrello) return;

  const selectors = SecondBrainTrelloSelectors;
  let route = null;
  let captured = false;
  let failed = false;
  let pending = null;


  function boardContext() {
    const url = new URL(location.href);
    if (url.origin !== "https://trello.com") return null;
    const match = url.pathname.match(/^\/b\/([a-z0-9]{8})(?:\/([^/]+))?\/?$/i);
    if (!match || match[2]?.endsWith(".json")) return null;
    const path = `/b/${match[1]}/${match[2] || "board"}`;
    return { shortLink: match[1], url: `${url.origin}${path}`, exportUrl: `${url.origin}${path}.json` };
  }


  function normalizeBoard(raw, shortLink) {
    if (!raw || typeof raw.id !== "string" || !/^[a-f0-9]{24}$/i.test(raw.id)
        || raw.shortLink !== shortLink || typeof raw.name !== "string"
        || !Array.isArray(raw.lists) || !Array.isArray(raw.cards) || !Array.isArray(raw.members)) {
      throw new Error("Board export is incomplete or belongs to a different board.");
    }
    const names = new Map(raw.members.map(member => [member.id, member.fullName || member.username || null]));
    const ordered = entries => [...entries].sort((a, b) => (a.pos ?? 0) - (b.pos ?? 0) || String(a.id).localeCompare(String(b.id)));
    const lists = ordered(raw.lists).map(list => {
      if (typeof list.id !== "string" || typeof list.name !== "string") throw new Error("Invalid list data in board export.");
      return { listId: list.id, name: list.name, closed: list.closed === true, cards: [] };
    });
    const byList = new Map(lists.map(list => [list.listId, list]));
    for (const card of ordered(raw.cards)) {
      const list = byList.get(card.idList);
      if (!list || card.idBoard !== raw.id || typeof card.id !== "string" || typeof card.name !== "string"
          || typeof card.desc !== "string" || !Array.isArray(card.labels) || !Array.isArray(card.idMembers)) {
        throw new Error("Invalid or incomplete card data in board export.");
      }
      list.cards.push({
        cardId: card.id, title: card.name, description: card.desc, closed: card.closed === true,
        labels: card.labels.map(label => ({ labelId: label.id, name: label.name ?? "", color: label.color ?? null })),
        dueAt: card.due ?? null, dueComplete: card.dueComplete === true,
        assignees: card.idMembers.map(memberId => ({ memberId, name: names.get(memberId) ?? null })),
      });
    }
    return { boardId: raw.id, shortLink: raw.shortLink, name: raw.name,
      boardUrl: `https://trello.com/b/${raw.shortLink}`, lists };
  }


  function stillViewing(context) {
    return !document.hidden && boardContext()?.shortLink === context.shortLink;
  }


  async function capture() {
    const context = boardContext();
    if (route !== context?.shortLink) {
      route = context?.shortLink;
      captured = false;
      failed = false;
      pending?.controller.abort();
    }
    if (!context || document.hidden) { pending?.controller.abort(); return; }
    if (pending || captured || failed || !document.querySelector(selectors.board)
        || !document.querySelector(selectors.title) || !document.querySelector(selectors.canvas)) return;

    const request = { controller: new AbortController() };
    pending = request;
    const timeout = setTimeout(() => request.controller.abort(), 20000);
    try {
      const settings = await SecondBrainEvents.getSettings();
      if (!settings.adapters.trello || !stillViewing(context) || request.controller.signal.aborted) return;

      // Read the board export; no card dialogs or account mutations are needed.
      const response = await fetch(context.exportUrl, {
        credentials: "same-origin", cache: "no-store", signal: request.controller.signal,
      });
      if (!response.ok) throw new Error(`Board export failed (HTTP ${response.status}).`);
      if (!/^application\/json(?:;|$)/i.test(response.headers.get("content-type") ?? "")) {
        throw new Error("Trello did not return JSON. Check board access and your signed-in session.");
      }
      const payload = normalizeBoard(await response.json(), context.shortLink);
      if (!stillViewing(context) || request.controller.signal.aborted) return;
      const record = await SecondBrainEvents.createItem({
        adapter: "trello", sourceId: payload.boardId, type: "board_viewed",
        url: context.url, title: document.title ?? payload.name, data: payload,
      });
      const currentSettings = await SecondBrainEvents.getSettings();
      if (!currentSettings.adapters.trello || !stillViewing(context) || request.controller.signal.aborted) return;
      console.log("[Second Brain][Trello] Board viewed", record);
      await SecondBrainEvents.sendEvent(record);
      captured = true;
    } catch (error) {
      if (stillViewing(context)) {
        failed = true;
        SecondBrainLogger.warn("[Trello] Cannot capture board JSON. Refresh the tab to retry.", error.message);
      }
    } finally {
      clearTimeout(timeout);
      pending = null;
    }
  }


  setInterval(() => { void capture(); }, 1000);
  window.addEventListener("popstate", () => { void capture(); });
  window.addEventListener("pagehide", () => pending?.controller.abort());
  document.addEventListener("visibilitychange", () => { void capture(); });
  globalThis.SecondBrainTrello = Object.freeze({ boardContext, normalizeBoard });
  console.info("[Second Brain][Trello] Adapter loaded (board JSON export).");
  SecondBrainEvents.getSettings().then(settings => {
    console.info(`[Second Brain][Trello] Adapter ${settings.adapters.trello ? "enabled" : "disabled"}.`);
    void capture();
  }).catch(error => SecondBrainLogger.warn("[Trello] Cannot connect to extension. Reload the extension and this tab.", error.message));
})();
