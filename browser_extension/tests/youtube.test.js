import { installEvents, assertRecord, settleEvents } from "./helpers.js";
import assert from "node:assert/strict";
import test from "node:test";
import vm from "node:vm";
import { readFile } from "node:fs/promises";

const sources = await Promise.all(["selectors.js", "content.js"].map((name) =>
  readFile(new URL(`../adapters/youtube/${name}`, import.meta.url), "utf8")));


function fixture() {
  const listeners = {};
  const logs = [];
  const timers = new Map();
  const notifications = [];
  let mutation;
  const settings = { adapters: { youtube: true } };
  const document = {
    body: {},
    addEventListener: (name, handler) => { listeners[name] = handler; },
    querySelectorAll: () => notifications,
  };
  const context = vm.createContext({
    document, URL, Map,
    location: { pathname: "/", origin: "https://www.youtube.com", href: "https://www.youtube.com/" },
    console: { log: (...args) => { assertRecord(args[1], "youtube", "event"); logs.push(args); }, info: () => {} },
    setTimeout: (fn) => { const id = timers.size + 1; timers.set(id, fn); return id; },
    clearTimeout: (id) => timers.delete(id),
    MutationObserver: class { constructor(fn) { mutation = fn; } observe() {} },
    SecondBrainEvents: { getSettings: async () => settings },
    SecondBrainLogger: { warn: () => {} },
  });
  installEvents(context, settings);
  sources.forEach((source) => vm.runInContext(source, context));
  const selectors = context.SecondBrainYouTubeSelectors;
  const card = {
    querySelector: (selector) => selector === selectors.title
      ? { textContent: "  Example video  ", getAttribute: () => "/watch?v=abcdefghijk&extra=1" }
      : { textContent: "Example channel" },
  };
  const target = (entries) => ({ closest: (selector) => entries[selector] ?? null });
  const click = (entries, isTrusted = true) => listeners.click({ target: target(entries), isTrusted });
  const menu = () => click({ [selectors.card]: card, [selectors.menuButton]: {} });
  const item = (text) => click({ [selectors.menuItem]: { textContent: text }, [selectors.popup]: {} });
  const row = (name, initiallySelected = false) => {
    let state = initiallySelected;
    const element = {
      querySelector: (selector) => selector === selectors.playlistTitle
        ? { textContent: name }
        : { getAttribute: (key) => key === "aria-pressed" ? String(state) : null, hasAttribute: () => false },
    };
    return { click: () => click({ [selectors.playlistRow]: element, [selectors.popup]: {} }), select: (value) => { state = value; mutation(); } };
  };
  const settle = () => settleEvents(context);
  return { context, logs, timers, notifications, settings, menu, item, row, mutation: () => mutation(), settle, listeners, card };
}


test("homepage extracts title/channel and prints one selected playlist addition", async () => {
  const f = fixture();
  f.menu();
  f.item("Save to playlist");
  const row = f.row("My playlist");
  row.click();
  assert.equal(f.logs.length, 0);
  row.select(true);
  f.mutation();
  await f.settle();
  assert.equal(f.logs.length, 1);
  const record = f.logs[0][1];
  const payload = record.data;
  assert.equal(payload.videoTitle, "Example video");
  assert.equal(payload.channelName, "Example channel");
  assert.equal(payload.videoUrl, "https://www.youtube.com/watch?v=abcdefghijk");
  assert.equal(payload.playlistName, "My playlist");
  assert.equal(record.type, "playlist_saved");
  assert.equal(f.timers.size, 0);
});


test("a removal is recorded; opening the picker and unconfirmed saves stay silent", async () => {
  const f = fixture();
  f.menu();
  f.item("Save to playlist");
  f.mutation();
  assert.equal(f.logs.length, 0);
  const row = f.row("Watch later", true);
  row.click();
  row.select(false);
  await f.settle();
  assert.deepEqual(f.logs.map(([message, record]) => [message, record.type, record.data.playlistName]),
    [["[Second Brain][YouTube] Video removed", "watch_later_removed", "Watch later"]]);
  f.item("Save to Watch later");
  [...f.timers.values()][0]();
  f.notifications.push({ textContent: "Added to Watch later", getClientRects: () => [{}] });
  f.mutation();
  await f.settle();
  assert.equal(f.logs.length, 1);
});


test("direct Watch later waits for a new matching confirmation and ignores stale toast", async () => {
  const f = fixture();
  const toast = { textContent: "Added to Watch later", visible: true, getClientRects() { return this.visible ? [{}] : []; } };
  f.notifications.push(toast);
  f.menu();
  f.item("Save to Watch later");
  f.mutation();
  await f.settle();
  assert.equal(f.logs.length, 0);
  toast.visible = false;
  f.mutation();
  toast.visible = true;
  f.mutation();
  f.mutation();
  await f.settle();
  assert.equal(f.logs.length, 1);
  assert.equal(f.logs[0][1].type, "watch_later_saved");
});


test("disabled adapter and watch page produce no save logs", async () => {
  const f = fixture();
  f.menu();
  const row = f.row("Watch later");
  row.click();
  f.settings.adapters.youtube = false;
  row.select(true);
  await f.settle();
  assert.equal(f.logs.length, 0);
  f.settings.adapters.youtube = true;
  f.context.location.pathname = "/watch";
  f.menu();
  const other = f.row("Another playlist");
  other.click();
  other.select(true);
  await f.settle();
  assert.equal(f.logs.length, 0);
});


test("SPA navigation cancels old video context; repeated injection adds no listeners", async () => {
  const f = fixture();
  f.menu();
  const row = f.row("My playlist");
  row.click();
  f.listeners["yt-navigate-start"]();
  row.select(true);
  await f.settle();
  assert.equal(f.logs.length, 0);
  const handler = f.listeners.click;
  vm.runInContext(sources[1], f.context);
  assert.equal(f.listeners.click, handler);
});


test("the one-click save sheet is confirmed by its notification while the row stays unchanged", async () => {
  const f = fixture();
  f.menu();
  f.item("Save to playlist");
  f.row("daw").click();               // the sheet closes at once; aria-pressed stays "false"
  f.mutation();
  await f.settle();
  assert.equal(f.logs.length, 0);
  f.notifications.push({ textContent: "Saved to daw", getClientRects: () => [{}] });
  f.mutation();
  await f.settle();
  assert.equal(f.logs.length, 1);
  const record = f.logs[0][1];
  assert.equal(record.type, "playlist_saved");
  assert.equal(record.data.playlistName, "daw");
  assert.equal(f.timers.size, 0);
});


test("removal, other playlists' and stale notifications do not confirm a save", async () => {
  const f = fixture();
  const stale = { textContent: "Saved to daw", getClientRects: () => [{}] };
  f.notifications.push(stale);        // still showing from an earlier save
  f.menu();
  f.item("Save to playlist");
  f.row("daw").click();
  f.mutation();
  stale.textContent = "Removed from daw";
  f.mutation();
  stale.textContent = "Saved to dawn";      // a different playlist whose name starts the same way
  f.mutation();
  await f.settle();
  assert.equal(f.logs.length, 0);
  stale.textContent = "Saved to daw";       // a new notification for this save
  f.mutation();
  await f.settle();
  assert.equal(f.logs.length, 0);           // same text as before the click: could be the old one
});


test("playlist names with special characters and Turkish notifications confirm saves", async () => {
  const f = fixture();
  const toast = { textContent: "", getClientRects: () => [{}] };
  f.notifications.push(toast);
  f.menu();
  f.item("Save to playlist");
  f.row("C++ (notes)").click();
  toast.textContent = "Saved to C++ (notes)";
  f.mutation();
  await f.settle();
  f.menu();
  f.item("Save to playlist");
  f.row("Daha sonra izle").click();
  toast.textContent = "Daha sonra izle listesine kaydedildi";
  f.mutation();
  await f.settle();
  assert.deepEqual(f.logs.map(([, record]) => [record.type, record.data.playlistName]),
    [["playlist_saved", "C++ (notes)"], ["watch_later_saved", "Daha sonra izle"]]);
});


test("a video by several channels takes the first channel's name", () => {
  const f = fixture();
  const selectors = f.context.SecondBrainYouTubeSelectors;
  const card = {
    querySelector: (selector) => ({
      [selectors.title]: { textContent: "Joint video", getAttribute: () => "/watch?v=abcdefghijk" },
      [selectors.channelText]: { textContent: " Anna Cramling " },
    })[selector] ?? null,
  };
  const video = f.context.SecondBrainYouTube.readVideo(card);
  assert.equal(video.channelName, "Anna Cramling");
  assert.equal(video.videoTitle, "Joint video");
});


test("a removal in the one-click sheet is confirmed by its notification, not by a save notification", async () => {
  const f = fixture();
  const toast = { textContent: "", getClientRects: () => [{}] };
  f.notifications.push(toast);
  f.menu();
  f.item("Save to playlist");
  f.row("Study notes", true).click();  // selected: this click removes the video
  toast.textContent = "Saved to Study notes";
  f.mutation();
  await f.settle();
  assert.equal(f.logs.length, 0);
  toast.textContent = "Removed from Study notes";
  f.mutation();
  await f.settle();
  assert.deepEqual(f.logs.map(([, record]) => [record.type, record.data.playlistName]),
    [["playlist_removed", "Study notes"]]);
});


test("Remove from Watch later in the card menu is recorded", async () => {
  const f = fixture();
  const toast = { textContent: "", getClientRects: () => [{}] };
  f.notifications.push(toast);
  f.menu();
  f.item("Remove from Watch later");
  toast.textContent = "Removed from Watch later";
  f.mutation();
  await f.settle();
  assert.deepEqual(f.logs.map(([, record]) => record.type), ["watch_later_removed"]);
});


test("saving to a new playlist takes the typed title and YouTube's \"Playlist created\"", async () => {
  const f = fixture();
  const selectors = f.context.SecondBrainYouTubeSelectors;
  const toast = { textContent: "", getClientRects: () => [{}] };
  f.notifications.push(toast);
  const click = (entries) => f.listeners.click({ target: { closest: (selector) => entries[selector] ?? null }, isTrusted: true });
  const dialog = { querySelectorAll: () => [
    { value: "", getClientRects: () => [] },                            // a hidden field
    { value: "  Ders notları 2026 ", getClientRects: () => [{}] },       // the title
  ] };
  f.menu();
  f.item("Save to playlist");
  click({ [selectors.button]: { textContent: " New playlist " }, [selectors.popup]: dialog });
  click({ [selectors.popup]: dialog });                                  // the title field
  click({ [selectors.button]: { textContent: "Create" }, [selectors.popup]: dialog });
  f.mutation();
  await f.settle();
  assert.equal(f.logs.length, 0);
  toast.textContent = "Playlist created";
  f.mutation();
  await f.settle();
  assert.deepEqual(f.logs.map(([, record]) => [record.type, record.data.playlistName]),
    [["playlist_saved", "Ders notları 2026"]]);
  assert.equal(f.timers.size, 0);
});


test("a new playlist confirmed by \"Saved to <name>\" takes the name from it", async () => {
  const f = fixture();
  const selectors = f.context.SecondBrainYouTubeSelectors;
  const toast = { textContent: "", getClientRects: () => [{}] };
  f.notifications.push(toast);
  const click = (entries) => f.listeners.click({ target: { closest: (selector) => entries[selector] ?? null }, isTrusted: true });
  f.menu();
  f.item("Save to playlist");
  click({ [selectors.button]: { textContent: "New playlist" }, [selectors.popup]: {} });
  toast.textContent = "Saved to Study notes";
  f.mutation();
  await f.settle();
  assert.deepEqual(f.logs.map(([, record]) => record.data.playlistName), ["Study notes"]);
});


test("a cancelled new playlist records nothing and gives up quietly", async () => {
  const f = fixture();
  const selectors = f.context.SecondBrainYouTubeSelectors;
  const click = (entries) => f.listeners.click({ target: { closest: (selector) => entries[selector] ?? null }, isTrusted: true });
  f.menu();
  f.item("Save to playlist");
  click({ [selectors.button]: { textContent: "New playlist" }, [selectors.popup]: {} });
  click({ [selectors.button]: { textContent: "Cancel" } });
  [...f.timers.values()][0]();       // 60 s later
  f.notifications.push({ textContent: "Saved to Something else", getClientRects: () => [{}] });
  f.mutation();
  await f.settle();
  assert.equal(f.logs.length, 0);
});
