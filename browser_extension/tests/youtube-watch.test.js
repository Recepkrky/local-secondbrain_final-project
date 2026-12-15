import { installEvents, assertRecord, settleEvents } from "./helpers.js";
import assert from "node:assert/strict";
import test from "node:test";
import vm from "node:vm";
import { readFile } from "node:fs/promises";

const sources = await Promise.all(["selectors.js", "watch.js"].map((name) =>
  readFile(new URL(`../adapters/youtube/${name}`, import.meta.url), "utf8")));


function fixture() {
  const listeners = {};
  const windowListeners = {};
  const logs = [];
  const warnings = [];
  const settings = { adapters: { youtube: true } };
  const state = { adShowing: false };
  const document = {
    title: "(2) Example video - YouTube",
    visibilityState: "visible",
    addEventListener: (name, handler) => { listeners[name] = handler; },
    querySelector: () => null,
  };
  const context = vm.createContext({
    document, URLSearchParams,
    location: { pathname: "/watch", search: "?v=abcdefghijk", origin: "https://www.youtube.com" },
    addEventListener: (name, handler) => { windowListeners[name] = handler; },
    console: { log: (...args) => { assertRecord(args[1], "youtube", "item"); logs.push(args); }, info: () => {} },
    SecondBrainLogger: { warn: (...args) => warnings.push(args) },
  });
  installEvents(context, settings);
  sources.forEach((source) => vm.runInContext(source, context));
  const selectors = context.SecondBrainYouTubeSelectors;
  document.querySelector = (selector) => ({
    [selectors.watchTitle]: { textContent: "  Example video " },
    [selectors.watchChannel]: { textContent: "Example channel" },
  })[selector] ?? null;

  const player = { classList: { contains: (name) => name === "ad-showing" && state.adShowing } };
  const video = {
    tagName: "VIDEO", currentTime: 0, duration: 600, seeking: false, playbackRate: 1,
    closest: (selector) => selector === selectors.player ? player : null,
  };
  const tick = () => listeners.timeupdate({ target: video });
  // Plays `seconds` of video in steps, as the player reports it.
  const play = (seconds, step = 0.5) => {
    tick();
    for (let played = 0; played < seconds; played += step) {
      video.currentTime += step;
      tick();
    }
  };
  const delivered = () => context.deliveredEvents ?? [];
  const settle = () => settleEvents(context);
  return { context, listeners, windowListeners, logs, warnings, settings, state, video, play, tick, delivered, settle, document };
}


test("a video watched for 30 s or more is sent once, when the viewer leaves it", async () => {
  const f = fixture();
  f.play(40);
  await f.settle();
  assert.equal(f.delivered().length, 0);

  f.listeners["yt-navigate-start"]();
  await f.settle();
  assert.equal(f.delivered().length, 1);
  const record = f.delivered()[0];
  assert.equal(record.type, "video_watched");
  assert.equal(record.title, "Example video");
  assert.equal(record.url, "https://www.youtube.com/watch?v=abcdefghijk");
  const { startedAt, sessionId, ...data } = record.data;
  assert.ok(!Number.isNaN(Date.parse(startedAt)));
  assert.match(sessionId, /^[0-9a-f-]{36}$/);
  assert.deepEqual(data, {
    videoId: "abcdefghijk", videoTitle: "Example video", channelName: "Example channel",
    videoUrl: "https://www.youtube.com/watch?v=abcdefghijk", durationSeconds: 600,
    watchedSeconds: 40, completed: false,
  });

  f.listeners["yt-navigate-start"]();  // the session is over: nothing more to send
  await f.settle();
  assert.equal(f.delivered().length, 1);
});


test("short views, seeks and ads are not counted", async () => {
  const f = fixture();
  f.play(20);
  f.video.currentTime += 200;  // a seek forward
  f.tick();
  f.video.seeking = true;      // time moving while the viewer drags
  f.play(10);
  f.video.seeking = false;
  f.state.adShowing = true;    // an ad plays in the same element
  f.play(60);
  f.state.adShowing = false;
  f.play(5);
  f.listeners["yt-navigate-start"]();
  await f.settle();
  assert.equal(f.delivered().length, 0);  // 25 s of the video itself: below 30 s
});


test("an ended video is sent as completed, and a replay is a new record", async () => {
  const f = fixture();
  f.play(35);
  f.listeners.ended({ target: f.video });
  await f.settle();
  assert.equal(f.delivered().length, 1);
  assert.equal(f.delivered()[0].data.completed, true);
  assert.equal(f.delivered()[0].data.watchedSeconds, 35);

  f.video.currentTime = 0;     // replay from the start
  f.play(40);
  f.windowListeners.pagehide();
  await f.settle();
  assert.equal(f.delivered().length, 2);
  const [first, replay] = f.delivered();
  assert.deepEqual([replay.data.watchedSeconds, replay.data.completed], [40, false]);
  assert.equal(replay.data.videoId, first.data.videoId);
  assert.notEqual(replay.data.sessionId, first.data.sessionId);
  assert.notEqual(replay.itemId, first.itemId);
});


test("watching the same video again later adds a record and keeps the earlier one", async () => {
  const f = fixture();
  f.play(40);
  f.listeners["yt-navigate-start"]();      // off to another page
  f.context.location.pathname = "/results";
  f.tick();
  f.context.location.pathname = "/watch";  // back to the same video
  f.video.currentTime = 0;
  f.play(31);
  f.listeners["yt-navigate-start"]();
  await f.settle();
  assert.equal(f.delivered().length, 2);
  const [first, again] = f.delivered();
  assert.deepEqual([first.data.watchedSeconds, again.data.watchedSeconds], [40, 31]);
  assert.equal(again.data.videoId, first.data.videoId);
  assert.notEqual(again.itemId, first.itemId);
});


test("a hidden tab sends what was watched so far and the session goes on, also at 2x speed", async () => {
  const f = fixture();
  f.play(40);
  f.document.visibilityState = "hidden";
  f.listeners.visibilitychange();
  await f.settle();
  assert.equal(f.delivered().length, 1);
  assert.equal(f.delivered()[0].data.watchedSeconds, 40);

  f.document.visibilityState = "visible";
  f.video.playbackRate = 2;
  f.play(20, 1);               // 2x speed: bigger steps still count
  f.windowListeners.pagehide();
  await f.settle();
  assert.equal(f.delivered().length, 2);
  assert.equal(f.delivered()[1].data.watchedSeconds, 60);
  // The same viewing: the second send updates the first record.
  assert.equal(f.delivered()[1].itemId, f.delivered()[0].itemId);
  assert.equal(f.delivered()[1].data.sessionId, f.delivered()[0].data.sessionId);
});


test("a new video ID without a navigation event closes the previous video", async () => {
  const f = fixture();
  f.play(40);
  f.context.location.search = "?v=bbbbbbbbbbb";
  f.video.currentTime = 0;
  f.play(10);
  await f.settle();
  assert.equal(f.delivered().length, 1);
  assert.equal(f.delivered()[0].data.videoId, "abcdefghijk");
});


test("disabled adapter, other pages and other video elements send nothing", async () => {
  const f = fixture();
  f.settings.adapters.youtube = false;
  f.play(40);
  f.listeners["yt-navigate-start"]();
  await f.settle();
  assert.equal(f.delivered().length, 0);

  f.settings.adapters.youtube = true;
  f.context.location.pathname = "/";   // a preview on the home page
  f.play(40);
  f.windowListeners.pagehide();
  f.context.location.pathname = "/watch";
  const preview = { ...f.video, closest: () => null };  // not the main player
  for (let i = 0; i < 100; i += 1) {
    preview.currentTime += 0.5;
    f.listeners.timeupdate({ target: preview });
  }
  f.windowListeners.pagehide();
  await f.settle();
  assert.equal(f.delivered().length, 0);
});


test("the record's URL uses the page's own origin", async () => {
  const f = fixture();
  f.context.location.origin = "https://youtube.com";
  f.play(40);
  f.windowListeners.pagehide();
  await f.settle();
  assert.equal(f.delivered()[0].url, "https://youtube.com/watch?v=abcdefghijk");
  assert.equal(f.delivered()[0].data.videoUrl, "https://youtube.com/watch?v=abcdefghijk");
});


test("repeated injection adds no listeners", () => {
  const f = fixture();
  const handler = f.listeners.timeupdate;
  vm.runInContext(sources[1], f.context);
  assert.equal(f.listeners.timeupdate, handler);
});
