(() => {
  if (globalThis.SecondBrainYouTube) return;

  const selectors = SecondBrainYouTubeSelectors;
  const clean = (text) => (text ?? "").replace(/\s+/g, " ").trim();
  const watchLater = /^(watch later|daha sonra izle)$/i;
  let video = null;
  let pending = null;
  let timeout = null;


  function readVideo(card) {
    const link = card?.querySelector(selectors.title);
    const channelName = clean(card?.querySelector(selectors.channel)?.textContent);
    const videoTitle = clean(link?.textContent);
    const url = link && new URL(link.getAttribute("href"), location.origin);
    const videoId = url?.searchParams.get("v");

    return videoId && videoTitle && channelName
      ? { videoId, videoTitle, channelName, videoUrl: `${location.origin}/watch?v=${videoId}` }
      : null;
  }


  function selected(row) {
    const control = row.querySelector(selectors.selected);
    return control?.getAttribute("aria-pressed") === "true"
      || control?.getAttribute("aria-checked") === "true"
      || control?.hasAttribute("checked") === true;
  }


  function clearPending() {
    clearTimeout(timeout);
    timeout = null;
    pending = null;
  }


  function expectSave(action) {
    clearPending();
    pending = action;
    timeout = setTimeout(() => {
      SecondBrainLogger.warn("[YouTube] Save was clicked, but its UI confirmation was not detected.", {
        videoTitle: action.video.videoTitle, playlistName: action.playlistName,
      });
      clearPending();
    }, 10000);
  }


  async function printSave(action) {
    try {
      const url = location.href;
      const title = document.title ?? "";
      const itemId = await SecondBrainEvents.createItemId("youtube", action.video.videoId);
      const record = SecondBrainEvents.createEvent({
        mainType: "event", itemId, adapter: "youtube", url, title,
        type: watchLater.test(action.playlistName) ? "watch_later_saved" : "playlist_saved",
        data: { ...action.video, playlistName: action.playlistName },
      });
      const settings = await SecondBrainEvents.getSettings();
      if (!settings.adapters.youtube) return;

      console.log("[Second Brain][YouTube] Video saved", record);
      await SecondBrainEvents.sendEvent(record);
    } catch (error) {
      SecondBrainLogger.warn("YouTube settings could not be read. Reload the tab after reloading the extension.", error.message);
    }
  }


  function confirmSave() {
    const action = pending;
    if (!action || location.pathname !== "/") return;

    // Confirm a selection change or a newly updated save notification.
    const rowConfirmed = action.row && !action.wasSelected && selected(action.row);
    const toastConfirmed = !action.row && [...document.querySelectorAll(selectors.notification)].some((toast) => {
      const text = clean(toast.textContent);
      if (!toast.getClientRects().length) {
        action.previousNotifications.set(toast, null);
        return false;
      }
      return text !== action.previousNotifications.get(toast)
        && /(?:added to|saved to).*watch later|daha sonra izle.*(?:eklendi|kaydedildi)/i.test(text);
    });

    if (rowConfirmed || toastConfirmed) {
      clearPending();
      void printSave(action);
    }
  }


  function onClick(event) {
    if (!event.isTrusted || location.pathname !== "/") return;
    const target = event.target?.closest ? event.target : event.target?.parentElement;
    if (!target) return;

    const card = target.closest(selectors.card);
    if (card && target.closest(selectors.menuButton)) {
      clearPending();
      video = readVideo(card);
      if (!video) SecondBrainLogger.warn("[YouTube] Could not read this video's title or channel.");
      return;
    }

    const row = target.closest(selectors.playlistRow);
    if (row && target.closest(selectors.popup) && video) {
      clearPending();
      if (!selected(row)) {
        const playlistName = clean(row.querySelector(selectors.playlistTitle)?.textContent);
        if (playlistName) expectSave({ video: { ...video }, playlistName, row, wasSelected: false });
      }
      return;
    }

    const item = target.closest(selectors.menuItem);
    if (item && target.closest(selectors.popup) && video) {
      const label = clean(item.textContent);
      if (/^(save to watch later|daha sonra izle(?: listesine)? kaydet)$/i.test(label)) {
        expectSave({
          video: { ...video }, playlistName: "Watch later",
          previousNotifications: new Map([...document.querySelectorAll(selectors.notification)]
            .map((toast) => [toast, toast.getClientRects().length ? clean(toast.textContent) : null])),
        });
      } else {
        clearPending();
      }
      return;
    }

    if (!target.closest(selectors.popup)) {
      clearPending();
      video = null;
    }
  }


  // Delegation also covers video cards added by infinite scrolling.
  document.addEventListener("click", onClick, { capture: true, passive: true });
  const observer = new MutationObserver(confirmSave);
  observer.observe(document.body, {
    subtree: true, childList: true, characterData: true,
    attributes: true, attributeFilter: ["aria-pressed", "aria-checked", "checked", "opened", "hidden", "style"],
  });

  document.addEventListener("yt-navigate-start", () => {
    clearPending();
    video = null;
  });

  globalThis.SecondBrainYouTube = Object.freeze({ readVideo });

  console.info("[Second Brain][YouTube] Adapter loaded (homepage saves).");
  SecondBrainEvents.getSettings().then((settings) => {
    console.info(`[Second Brain][YouTube] Adapter ${settings.adapters.youtube ? "enabled" : "disabled"}.`);
  }).catch((error) => {
    SecondBrainLogger.warn("[YouTube] Cannot connect to extension. Reload the extension and this tab.", error.message);
  });
})();
