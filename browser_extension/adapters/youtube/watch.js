(() => {
  if (globalThis.SecondBrainYouTubeWatch) return;

  // Watched videos: one "video_watched" item per viewing, sent when the viewer leaves the
  // video (another video or page, closing the tab) or it ends, after at least
  // MIN_WATCHED_SECONDS of real playback. Watched time comes from the player itself:
  // seeking, skipped stretches and ads are not counted. Every viewing is its own record
  // (its sessionId), so watching a video again adds a record instead of replacing one;
  // records of the same video share its videoId.
  const selectors = SecondBrainYouTubeSelectors;
  const MIN_WATCHED_SECONDS = 30;
  // Longest normal step between two timeupdate events, in video seconds at 1x speed;
  // background tabs report less often. A longer jump is a seek.
  const MAX_STEP_SECONDS = 2.5;
  const clean = (text) => (text ?? "").replace(/\s+/g, " ").trim();
  let session = null;


  function currentVideoId() {
    if (location.pathname !== "/watch") return null;
    const id = new URLSearchParams(location.search).get("v");
    return id && /^[A-Za-z0-9_-]{6,20}$/.test(id) ? id : null;
  }


  function pageTitle() {
    // "(3) Video title - YouTube": drop the notification count and the site name.
    return clean(document.title).replace(/^\(\d+\)\s*/, "").replace(/\s*-\s*YouTube$/, "");
  }


  function readMetadata(target) {
    const title = clean(document.querySelector(selectors.watchTitle)?.textContent) || pageTitle();
    const channel = clean(document.querySelector(selectors.watchChannel)?.textContent);
    if (title) target.videoTitle = title;
    if (channel) target.channelName = channel;
  }


  function start(videoId) {
    session = {
      videoId, sessionId: crypto.randomUUID(), startedAt: new Date().toISOString(),
      watched: 0, lastTime: null, duration: null,
      videoTitle: null, channelName: null, completed: false, sentWatched: 0,
    };
  }


  async function send(snapshot) {
    try {
      const settings = await SecondBrainEvents.getSettings();
      if (!settings.adapters.youtube) return;
      // The page's own origin (www.youtube.com or youtube.com): the extension only accepts
      // records whose URL comes from the tab that sent them.
      const videoUrl = `${location.origin}/watch?v=${snapshot.videoId}`;
      const record = await SecondBrainEvents.createItem({
        // One item per viewing: a later send of the same viewing (e.g. after the tab was
        // hidden) updates it, a new viewing of the same video becomes a new item.
        adapter: "youtube", sourceId: `${snapshot.videoId}:${snapshot.sessionId}`,
        type: "video_watched", url: videoUrl,
        title: snapshot.videoTitle ?? (pageTitle() || "YouTube video"),
        data: {
          videoId: snapshot.videoId, sessionId: snapshot.sessionId,
          videoTitle: snapshot.videoTitle, channelName: snapshot.channelName,
          videoUrl, durationSeconds: snapshot.duration === null ? null : Math.round(snapshot.duration),
          watchedSeconds: Math.round(snapshot.watched), completed: snapshot.completed,
          startedAt: snapshot.startedAt,
        },
      });
      console.log("[Second Brain][YouTube] Video watched", record);
      await SecondBrainEvents.sendEvent(record);
    } catch (error) {
      SecondBrainLogger.warn("[YouTube] The watched video could not be saved. Reload the tab after reloading the extension.", error.message);
    }
  }


  // Sends what is new since the last send. A final flush ends the session.
  function flush(final) {
    const current = session;
    if (!current) return;
    if (final) session = null;
    if (current.watched < MIN_WATCHED_SECONDS || current.watched - current.sentWatched < 1) return;
    current.sentWatched = current.watched;
    void send({ ...current });
  }


  function isPlayerVideo(element) {
    return element?.tagName === "VIDEO" && Boolean(element.closest?.(selectors.player));
  }


  function onTimeUpdate(event) {
    const video = event.target;
    if (!isPlayerVideo(video)) return;
    const videoId = currentVideoId();
    if (!videoId) {
      flush(true);
      return;
    }
    // A new video without a navigation event (e.g. the URL changed first): close the old one.
    if (session && session.videoId !== videoId) flush(true);
    if (!session) start(videoId);

    if (video.closest(selectors.player)?.classList?.contains("ad-showing")) {
      session.lastTime = null;  // the ad's time is not the video's
      return;
    }
    const time = Number(video.currentTime);
    if (!video.seeking && session.lastTime !== null) {
      const step = time - session.lastTime;
      const speed = Math.max(1, Number(video.playbackRate) || 1);
      if (step > 0 && step <= MAX_STEP_SECONDS * speed) session.watched += step;
    }
    session.lastTime = time;
    if (Number.isFinite(video.duration) && video.duration > 0) session.duration = video.duration;
    // Read the title and channel once playback is under way, so they belong to this video
    // and not to the page being replaced.
    if (session.watched >= 5) readMetadata(session);
  }


  function onEnded(event) {
    if (!isPlayerVideo(event.target) || !session || session.videoId !== currentVideoId()) return;
    session.completed = true;
    flush(true);  // the viewing is over: a replay from here is a new viewing
  }


  // Media events do not bubble; listening in the capture phase still receives them, also
  // when YouTube replaces the video element.
  document.addEventListener("timeupdate", onTimeUpdate, { capture: true, passive: true });
  document.addEventListener("ended", onEnded, { capture: true, passive: true });
  document.addEventListener("yt-navigate-start", () => flush(true));
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") flush(false);
  });
  globalThis.addEventListener("pagehide", () => flush(true));

  globalThis.SecondBrainYouTubeWatch = Object.freeze({ MIN_WATCHED_SECONDS });
  console.info("[Second Brain][YouTube] Watch tracking loaded (videos watched for 30 s or more).");
})();
