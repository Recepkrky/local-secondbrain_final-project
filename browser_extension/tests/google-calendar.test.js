import { installEvents, assertRecord, settleEvents } from "./helpers.js";
import assert from "node:assert/strict";
import test from "node:test";
import vm from "node:vm";
import { readFile } from "node:fs/promises";

const sources = await Promise.all(["selectors.js", "content.js"].map((name) =>
  readFile(new URL(`../adapters/google_calendar/${name}`, import.meta.url), "utf8")));


function makeChip({ eventId, ariaLabel = "", attrs = {}, visible = true, text = "", inner = [] }) {
  // inner: descendants as { aria, text } (leaf nodes), in document order.
  const nodes = inner.map(({ aria = null, text: innerText = "" }) => ({
    children: [],
    textContent: innerText,
    getAttribute: (key) => key === "aria-label" ? aria : null,
  }));
  return {
    textContent: text,
    querySelectorAll: () => nodes,
    closest: (sel) => {
      if (sel === "[data-datekey]" && attrs.parentDateKey) {
        return { getAttribute: () => attrs.parentDateKey };
      }
      return null;
    },
    getAttribute: (key) => {
      if (key === "data-eventid") return eventId;
      if (key === "aria-label") return ariaLabel || null;
      return attrs[key] ?? null;
    },
    querySelector: (sel) => {
      if (sel === "[style*='line-through']" && attrs.lineThrough) return {};
      return null;
    },
    getBoundingClientRect: () => ({ width: visible ? 120 : 0, height: visible ? 30 : 0 }),
  };
}


function makeDetailDialog({
  eventId,
  title,
  timeText = "",
  attrs = {},
  location = "",
  description = "",
  organizer = "",
  calendarName = "",
  response = "accepted",
  hasVideoCall = false,
  visible = true,
}) {
  return {
    getAttribute: (key) => {
      if (key === "data-eventid") return eventId;
      return attrs[key] ?? null;
    },
    getBoundingClientRect: () => ({ width: visible ? 380 : 0, height: visible ? 420 : 0 }),
    querySelector: (sel) => {
      if (sel.includes("#rAECCd")) return { textContent: title };
      if (sel.includes("data-event-time")) {
        return {
          textContent: timeText,
          getAttribute: (k) => k === "aria-label" ? timeText : attrs[k] ?? null,
        };
      }
      if (sel.includes("#xDetDlgLoc")) return location ? { textContent: location, getAttribute: () => null } : null;
      if (sel.includes("#xDetDlgDesc")) return description ? { innerText: description, textContent: description } : null;
      if (sel.includes("#xDetDlgOrg")) return organizer ? { textContent: organizer, getAttribute: () => null } : null;
      if (sel.includes("#xDetDlgCal")) return calendarName ? { textContent: calendarName, getAttribute: () => null } : null;
      if (sel.includes("data-response-status")) return { getAttribute: () => response };
      if (sel.includes("meet.google.com")) return hasVideoCall ? { getAttribute: () => "https://meet.google.com/abc-defg-hij" } : null;
      return null;
    },
    querySelectorAll: () => [],
  };
}


function fixture(initialUrl = "https://calendar.google.com/calendar/u/0/r/week") {
  const listeners = {};
  const logs = [];
  let pendingTimer = null;
  let nextTimerId = 1;
  const settings = { adapters: { google_calendar: true } };
  const state = {
    chips: [],
    dialog: null,
    rangeHeading: "December 2026",
  };
  let mutation;

  const parsedUrl = new URL(initialUrl);
  const locationObj = {
    href: parsedUrl.href,
    pathname: parsedUrl.pathname,
    search: parsedUrl.search,
    hash: parsedUrl.hash,
  };

  const context = vm.createContext({
    Map, Set, WeakSet,
    location: locationObj,
    document: {
      hidden: false,
      body: {},
      title: "Google Calendar",
      addEventListener: (name, fn) => { listeners[name] = fn; },
      querySelector: (sel) => {
        if (sel.includes("#xDetDlg")) return state.dialog;
        if (sel.includes("data-view-heading")) return { textContent: state.rangeHeading };
        return null;
      },
      querySelectorAll: (sel) => {
        if (sel.includes("data-eventid")) return state.chips;
        return [];
      },
    },
    window: { addEventListener: (name, fn) => { listeners[name] = fn; } },
    console: {
      log: (...args) => {
        assertRecord(args[1], "google_calendar", args[1].type === "event_viewed" ? "item" : "event");
        logs.push(args);
      },
      info: () => {},
    },
    SecondBrainEvents: { getSettings: async () => settings },
    SecondBrainLogger: { warn: () => {} },
    setTimeout: (fn) => { const id = nextTimerId++; pendingTimer = { id, fn }; return id; },
    clearTimeout: (id) => { if (pendingTimer?.id === id) pendingTimer = null; },
    MutationObserver: class { constructor(fn) { mutation = fn; } observe() {} },
  });

  installEvents(context, settings);
  sources.forEach((source) => vm.runInContext(source, context));
  const settle = () => settleEvents(context);
  const flush = async () => {
    const task = pendingTimer;
    pendingTimer = null;
    if (task) task.fn();
    await settle();
  };
  return { context, state, logs, settings, listeners, flush, settle, mutation: () => mutation() };
}


test("Google Calendar captures timed and all-day events, skips declined, and formats ISO with offset", async () => {
  const f = fixture();
  f.state.chips = [
    makeChip({
      eventId: "ev-timed",
      ariaLabel: "10am to 11:30am, Team Standup, Work, Location: Room 4, Accepted, December 22, 2026",
    }),
    makeChip({
      eventId: "ev-allday",
      ariaLabel: "All day, Thesis Demo, University, December 24, 2026",
    }),
    makeChip({
      eventId: "ev-tr",
      ariaLabel: "14:00 - 15:00, Proje Toplantısı, Konum: B-204, 25 Şubat 2027",
    }),
    makeChip({
      eventId: "ev-declined-aria",
      ariaLabel: "2pm to 3pm, Optional Sync, Work, Declined, December 22, 2026",
    }),
    makeChip({
      eventId: "ev-declined-attr",
      ariaLabel: "3pm to 4pm, Another Sync, Work, December 22, 2026",
      attrs: { "data-declined": "true" },
    }),
    makeChip({
      eventId: "ev-declined-strike",
      ariaLabel: "4pm to 5pm, Struck Event, Work, December 22, 2026",
      attrs: { lineThrough: true },
    }),
  ];

  await f.flush();
  assert.equal(f.logs.length, 1);
  const record = f.logs[0][1];
  assert.equal(record.type, "events_viewed");
  assert.equal(record.data.view, "week");
  const events = record.data.events;
  assert.equal(events.length, 3);

  const timed = events.find((e) => e.eventId === "ev-timed");
  assert.equal(timed.title, "Team Standup");
  assert.equal(timed.allDay, false);
  assert.equal(timed.location, "Room 4");
  assert.equal(timed.calendarName, "Work");
  assert.match(timed.start, /^2026-12-22T10:00:00[+-]\d{2}:\d{2}$/);
  assert.match(timed.end, /^2026-12-22T11:30:00[+-]\d{2}:\d{2}$/);

  const allDay = events.find((e) => e.eventId === "ev-allday");
  assert.equal(allDay.title, "Thesis Demo");
  assert.equal(allDay.allDay, true);
  assert.match(allDay.start, /^2026-12-24T00:00:00[+-]\d{2}:\d{2}$/);
  assert.match(allDay.end, /^2026-12-25T00:00:00[+-]\d{2}:\d{2}$/);

  const tr = events.find((e) => e.eventId === "ev-tr");
  assert.equal(tr.title, "Proje Toplantısı");
  assert.equal(tr.location, "B-204");
  assert.match(tr.start, /^2027-02-25T14:00:00[+-]\d{2}:\d{2}$/);
});


test("Google Calendar debounces re-renders, skips unchanged range, and caps at 200 events", async () => {
  const f = fixture();
  f.state.chips = Array.from({ length: 225 }, (_, i) => makeChip({
    eventId: `ev-${i}`,
    ariaLabel: `9am to 10am, Event ${i}, Work, December 22, 2026`,
  }));

  // Multiple rapid mutations coalesce into one capture.
  f.mutation();
  f.mutation();
  f.mutation();
  await f.flush();
  assert.equal(f.logs.length, 1);
  assert.equal(f.logs[0][1].data.events.length, 200);

  // Unchanged range re-render produces nothing.
  f.mutation();
  await f.flush();
  assert.equal(f.logs.length, 1);

  // Changing the shown range emits a fresh events_viewed capture.
  f.state.rangeHeading = "January 2027";
  f.state.chips = [makeChip({ eventId: "ev-jan", ariaLabel: "All day, New Year, Personal, January 1, 2027" })];
  f.mutation();
  await f.flush();
  assert.equal(f.logs.length, 2);
  assert.equal(f.logs[1][1].data.events[0].eventId, "ev-jan");
});


test("Google Calendar event_viewed captures details, trims description to 4000 chars, and hides video URL", async () => {
  const f = fixture();
  const longDesc = "Agenda details ".repeat(400);
  f.state.dialog = makeDetailDialog({
    eventId: "det-101",
    title: "Thesis Advisory",
    timeText: "December 23, 2026, 2:00pm to 3:00pm",
    location: "Engineering Hall 301",
    description: longDesc,
    organizer: "advisor@yildiz.edu.tr",
    calendarName: "Academic",
    response: "tentative",
    hasVideoCall: true,
  });

  await f.flush();
  assert.equal(f.logs.length, 1);
  const record = f.logs[0][1];
  assert.equal(record.type, "event_viewed");
  assert.equal(record.mainType, "item");
  assert.equal(record.data.eventId, "det-101");
  assert.equal(record.data.title, "Thesis Advisory");
  assert.equal(record.data.allDay, false);
  assert.equal(record.data.location, "Engineering Hall 301");
  assert.equal(record.data.organizer, "advisor@yildiz.edu.tr");
  assert.equal(record.data.response, "tentative");
  assert.equal(record.data.hasVideoCall, true);
  assert.equal(record.data.description.length, 4000);
  assert.ok(!JSON.stringify(record).includes("meet.google.com"));

  // Re-rendering while dialog stays open does not duplicate.
  f.mutation();
  await f.flush();
  assert.equal(f.logs.length, 1);

  // Closing and reopening produces a new event id with the same itemId.
  f.state.dialog = null;
  f.mutation();
  await f.flush();
  f.state.dialog = makeDetailDialog({
    eventId: "det-101",
    title: "Thesis Advisory",
    timeText: "December 23, 2026, 2:00pm to 3:00pm",
    response: "accepted",
  });
  f.mutation();
  await f.flush();
  assert.equal(f.logs.length, 2);
  assert.equal(f.logs[0][1].itemId, f.logs[1][1].itemId);
  assert.notEqual(f.logs[0][1].id, f.logs[1][1].id);
});


test("Google Calendar skips disabled adapter, hidden tab, and supports idempotent injection", async () => {
  const f = fixture();
  f.state.chips = [makeChip({ eventId: "ev-1", ariaLabel: "All day, Demo, Work, December 24, 2026" })];
  f.settings.adapters.google_calendar = false;
  await f.flush();
  assert.equal(f.logs.length, 0);

  f.settings.adapters.google_calendar = true;
  f.context.document.hidden = true;
  f.mutation();
  await f.flush();
  assert.equal(f.logs.length, 0);

  f.context.document.hidden = false;
  f.listeners.visibilitychange();
  await f.flush();
  assert.equal(f.logs.length, 1);

  const api = f.context.SecondBrainGoogleCalendar;
  vm.runInContext(sources[1], f.context);
  assert.equal(f.context.SecondBrainGoogleCalendar, api);
});


test("Google Calendar reads the Turkish UI: agenda buttons, week-view hidden text, tasks", async () => {
  const f = fixture("https://calendar.google.com/calendar/u/0/r/agenda");
  f.state.chips = [
    makeChip({ eventId: "tasks_rollover_view", inner: [{ aria: "2 beklemedeki görev" }] }),
    makeChip({ eventId: "agenda-1", text: "18:30 - 19:30Core deneme", inner: [
      { aria: "18:30 ile 19:30 arası, Core deneme , Recep Karakaya, Yer bilgisi yok, Renk: Grafit, 20 Aralık 2026" },
    ] }),
    makeChip({ eventId: "week-1", inner: [
      { text: "10:30 ile 12:30 arası, Bilgiye erişim final, Recep Karakaya, Yer bilgisi yok, 28 Aralık 2026" },
      { text: "Bilgiye erişim final" },
      { text: "10:30 - 12:30" },
    ] }),
    makeChip({ eventId: "holiday-1", inner: [
      { text: "Yılbaşı gecesi" },
      { text: "Tüm gün, Yılbaşı gecesi, Takvim: Türkiye'deki Tatiller, 31 Aralık 2026" },
    ] }),
    makeChip({ eventId: "tasks_open", inner: [
      { aria: "Tamamlandı olarak işaretle" },
      { aria: "görev: Haftalık Kulak Bakımı, Tamamlanmadı, 27 Aralık 2026, 22:00" },
    ] }),
    makeChip({ eventId: "tasks_done", inner: [
      { aria: "Tamamlanmadı olarak işaretle" },
      { aria: "görev: Hepsiburada iade, Tamamlandı, 18 Mayıs 2026, 09:30" },
    ] }),
  ];
  f.mutation();
  await f.flush();
  assert.equal(f.logs.length, 1);
  const byId = Object.fromEntries(f.logs[0][1].data.events.map((e) => [e.eventId, e]));
  assert.deepEqual(Object.keys(byId).sort(), ["agenda-1", "holiday-1", "tasks_open", "week-1"]);
  assert.equal(byId["agenda-1"].title, "Core deneme");
  assert.equal(byId["agenda-1"].allDay, false);
  assert.match(byId["agenda-1"].start, /^2026-12-20T18:30:00/);
  assert.match(byId["agenda-1"].end, /^2026-12-20T19:30:00/);
  assert.equal(byId["week-1"].title, "Bilgiye erişim final");
  assert.match(byId["week-1"].start, /^2026-12-28T10:30:00/);
  assert.equal(byId["holiday-1"].title, "Yılbaşı gecesi");
  assert.equal(byId["holiday-1"].allDay, true);
  assert.equal(byId["holiday-1"].calendarName, "Türkiye'deki Tatiller");
  assert.equal(byId.tasks_open.title, "Haftalık Kulak Bakımı");
  assert.match(byId.tasks_open.start, /^2026-12-27T22:00:00/);
});


test("Google Calendar details popup without a year takes the times from the event's chip", async () => {
  const f = fixture();
  const chip = makeChip({ eventId: "fizik", inner: [
    { text: "13:00 ile 15:00 arası, Fizik Final, Recep Karakaya, Yer bilgisi yok, 30 Aralık 2026" },
  ] });
  chip.closest = () => null;
  f.state.chips = [chip];
  f.state.dialog = makeDetailDialog({ eventId: "fizik", title: "Fizik Final", timeText: "Çarşamba, 30 Aralık⋅13:00 - 15:00" });
  f.mutation();
  await f.flush();
  const detail = f.logs.find((log) => log[1].type === "event_viewed")[1].data;
  assert.equal(detail.title, "Fizik Final");
  assert.equal(detail.allDay, false);
  assert.match(detail.start, /^2026-12-30T13:00:00/);
  assert.match(detail.end, /^2026-12-30T15:00:00/);
});
