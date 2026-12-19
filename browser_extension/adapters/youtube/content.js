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
    const channelName = clean(card?.querySelector(selectors.channel)?.textContent)
      || clean(card?.querySelector(selectors.channelText)?.textContent);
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


  // Notifications shown right now, so that only a new one confirms a save.
  function visibleNotifications() {
    return new Map([...document.querySelectorAll(selectors.notification)]
      .map((toast) => [toast, toast.getClientRects().length ? clean(toast.textContent) : null]));
  }


  // The playlist's name as a pattern that must end there: "Saved to My lists" is not "My list".
  function namePattern(playlistName) {
    const name = watchLater.test(playlistName)
      ? "(?:watch later|daha sonra izle)"
      : playlistName.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    return `${name}(?![\\p{L}\\p{N}])`;
  }


  // "Saved to My list", "Added to Watch later" (or Turkish "... kaydedildi"); never "Removed from ...".
  function confirmsSave(text, playlistName) {
    const name = namePattern(playlistName);
    return new RegExp(`(?:added to|saved to)\\s+${name}|${name}.*(?:eklendi|kaydedildi)`, "iu").test(text);
  }


  // "Removed from My list" (or Turkish "... kaldırıldı").
  function confirmsRemoval(text, playlistName) {
    const name = namePattern(playlistName);
    return new RegExp(`removed from\\s+${name}|${name}.*(?:kaldırıldı|çıkarıldı)`, "iu").test(text);
  }


  // A playlist created from the save sheet: YouTube only says "Playlist created" (the video is
  // in it); some versions say "Saved to <name>". The name is taken from the title field.
  function confirmsCreation(text) {
    return /^(?:playlist created|oynatma listesi oluşturuldu)/i.test(text)
      || /^(?:saved to|added to)\s+\S|\s+listesine\s+(?:kaydedildi|eklendi)/i.test(text);
  }


  // The title typed in the "New playlist" dialog: its first visible, filled-in text field.
  function typedTitle(dialog) {
    const field = [...(dialog?.querySelectorAll("textarea, input:not([type]), input[type='text']") ?? [])]
      .find((element) => element.getClientRects().length && clean(element.value));
    return field ? clean(field.value) : null;
  }


  // A save or removal waits for YouTube to confirm it. Creating a playlist waits longer, as
  // its name is typed first; giving up there is no error (the dialog may have been cancelled).
  function expect(action) {
    clearPending();
    pending = { previousNotifications: visibleNotifications(), ...action };
    timeout = setTimeout(() => {
      if (!action.newPlaylist) {
        SecondBrainLogger.warn(`[YouTube] ${action.kind === "remove" ? "Removal" : "Save"} was clicked, but its UI confirmation was not detected.`, {
          videoTitle: action.video.videoTitle, playlistName: action.playlistName,
        });
      }
      clearPending();
    }, action.newPlaylist ? 60000 : 10000);
  }


  async function printRecord(action) {
    try {
      const url = location.href;
      const title = document.title ?? "";
      const itemId = await SecondBrainEvents.createItemId("youtube", action.video.videoId);
      const record = SecondBrainEvents.createEvent({
        mainType: "event", itemId, adapter: "youtube", url, title,
        type: `${watchLater.test(action.playlistName) ? "watch_later" : "playlist"}_${action.kind === "remove" ? "removed" : "saved"}`,
        data: { ...action.video, playlistName: action.playlistName },
      });
      const settings = await SecondBrainEvents.getSettings();
      if (!settings.adapters.youtube) return;

      console.log(`[Second Brain][YouTube] Video ${action.kind === "remove" ? "removed" : "saved"}`, record);
      await SecondBrainEvents.sendEvent(record);
    } catch (error) {
      SecondBrainLogger.warn("YouTube settings could not be read. Reload the tab after reloading the extension.", error.message);
    }
  }


  function confirmSave() {
    const action = pending;
    if (!action || location.pathname !== "/") return;

    // Confirm a changed selection or a new notification for this playlist. YouTube's
    // one-click "Save to..." sheet closes at once and leaves its row unchanged, so there the
    // notification ("Saved to My list", "Removed from My list") is the only confirmation.
    const rowConfirmed = Boolean(action.row) && selected(action.row) !== action.wasSelected;
    let createdName = null;
    const toastConfirmed = [...document.querySelectorAll(selectors.notification)].some((toast) => {
      const text = clean(toast.textContent);
      if (!toast.getClientRects().length) {
        action.previousNotifications.set(toast, null);
        return false;
      }
      if (text === action.previousNotifications.get(toast)) return false;
      if (action.kind === "remove") return confirmsRemoval(text, action.playlistName);
      if (action.newPlaylist) {
        if (!confirmsCreation(text)) return false;
        createdName = /^(?:saved to|added to)\s+(.+)$/i.exec(text)?.[1] ?? null;
        return true;
      }
      return confirmsSave(text, action.playlistName);
    });

    if (rowConfirmed || toastConfirmed) {
      clearPending();
      void printRecord({ ...action, playlistName: action.playlistName ?? createdName ?? "New playlist" });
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
      const playlistName = clean(row.querySelector(selectors.playlistTitle)?.textContent);
      const wasSelected = selected(row);
      // A selected playlist's row removes the video; any other row saves it.
      if (playlistName) expect({ kind: wasSelected ? "remove" : "save", video: { ...video }, playlistName, row, wasSelected });
      return;
    }

    // Creating a playlist: its name is typed in a dialog; "Create" fixes it.
    if (pending?.newPlaylist) {
      const create = target.closest(selectors.button);
      if (create && /^(create|oluştur)$/i.test(clean(create.textContent))) {
        pending.playlistName = typedTitle(target.closest(selectors.popup)) ?? pending.playlistName;
      }
      return;
    }
    const button = target.closest(selectors.button);
    if (button && target.closest(selectors.popup) && video
        && /^\+?\s*(new playlist|yeni oynatma listesi)$/i.test(clean(button.textContent))) {
      expect({ kind: "save", video: { ...video }, playlistName: null, newPlaylist: true });
      return;
    }

    const item = target.closest(selectors.menuItem);
    if (item && target.closest(selectors.popup) && video) {
      const label = clean(item.textContent);
      if (/^(save to watch later|daha sonra izle(?: listesine)? kaydet)$/i.test(label)) {
        expect({ kind: "save", video: { ...video }, playlistName: "Watch later" });
      } else if (/^(remove from watch later|daha sonra izle(?: listesinden)? kaldır)$/i.test(label)) {
        expect({ kind: "remove", video: { ...video }, playlistName: "Watch later" });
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

  console.info("[Second Brain][YouTube] Adapter loaded (homepage saves and removals).");
  SecondBrainEvents.getSettings().then((settings) => {
    console.info(`[Second Brain][YouTube] Adapter ${settings.adapters.youtube ? "enabled" : "disabled"}.`);
  }).catch((error) => {
    SecondBrainLogger.warn("[YouTube] Cannot connect to extension. Reload the extension and this tab.", error.message);
  });
})();
