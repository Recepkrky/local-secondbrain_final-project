import { installEvents, assertRecord, settleEvents } from "./helpers.js";
import assert from "node:assert/strict";
import test from "node:test";
import vm from "node:vm";
import { readFile } from "node:fs/promises";

const sources = await Promise.all(["selectors.js", "content.js"].map((name) =>
  readFile(new URL(`../adapters/moodle/${name}`, import.meta.url), "utf8")));


function makeElement(opts = {}) {
  const attrs = opts.attrs ?? {};
  const el = {
    textContent: opts.text ?? "",
    className: opts.className ?? "",
    classList: { contains: (cls) => (opts.className ?? "").split(/\s+/).includes(cls) },
    previousElementSibling: opts.previousElementSibling ?? null,
    hasAttribute: (k) => Object.hasOwn(attrs, k),
    getAttribute: (k) => attrs[k] ?? null,
    matches: (sel) => opts.matches ? opts.matches(sel) : false,
    closest: (sel) => opts.closest ? opts.closest(sel) : null,
    querySelector: (sel) => opts.querySelector ? opts.querySelector(sel) : null,
    querySelectorAll: (sel) => opts.querySelectorAll ? opts.querySelectorAll(sel) : [],
  };
  return el;
}


function fixture(initialUrl, dom) {
  const listeners = {};
  const logs = [];
  let pendingTimer = null;
  let nextTimerId = 1;
  const settings = { adapters: { moodle: true } };
  let mutation;

  const parsedUrl = new URL(initialUrl);
  const locationObj = {
    href: parsedUrl.href,
    pathname: parsedUrl.pathname,
    search: parsedUrl.search,
    hash: parsedUrl.hash,
  };

  const context = vm.createContext({
    Map, Set, WeakSet, URLSearchParams,
    location: locationObj,
    document: {
      hidden: false,
      body: {},
      title: dom.title ?? "YTU OBS",
      addEventListener: (name, fn) => { listeners[name] = fn; },
      querySelector: (sel) => dom.querySelector?.(sel) ?? null,
      querySelectorAll: (sel) => dom.querySelectorAll?.(sel) ?? [],
    },
    window: { addEventListener: (name, fn) => { listeners[name] = fn; } },
    console: {
      log: (...args) => {
        assertRecord(args[1], "moodle", args[1].type === "activity_viewed" ? "item" : "event");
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
  return { context, logs, settings, listeners, flush, settle, mutation: () => mutation() };
}


test("Moodle upcoming events captures assignment, quiz, and other deadlines with machine timestamps and dedupes", async () => {
  const card1 = makeElement({
    attrs: { "data-event-id": "901", "data-event-component": "mod_assign" },
    querySelector: (sel) => {
      if (sel.includes("a[href*='/mod/']")) return makeElement({ attrs: { href: "/mod/assign/view.php?id=4567" } });
      if (sel.includes("h3.name")) return makeElement({ text: "Homework 2 is due" });
      if (sel.includes("/course/view.php")) return makeElement({ text: "BLM3021 Operating Systems" });
      if (sel === "time[datetime]") return makeElement({ attrs: { datetime: "2026-12-25T23:59:00+03:00" } });
      return null;
    },
  });
  const card2 = makeElement({
    attrs: { "data-event-id": "902", "data-event-component": "mod_quiz" },
    querySelector: (sel) => {
      if (sel.includes("a[href*='/mod/']")) return makeElement({ attrs: { href: "/mod/quiz/view.php?id=8901" } });
      if (sel.includes("h3.name")) return makeElement({ text: "Midterm Quiz closes" });
      if (sel.includes("/course/view.php")) return makeElement({ text: "BLM3041 Compilers" });
      if (sel === "[data-timestamp]") return makeElement({ attrs: { "data-timestamp": "1798405200" }, text: "27 Aralık 2026, 23:00" });
      return null;
    },
  });
  const card3 = makeElement({
    attrs: { "data-event-id": "903", "data-event-component": "mod_forum" },
    text: "28 Aralık 2026, 12:00",
    querySelector: (sel) => {
      if (sel.includes("a[href*='/mod/']")) return makeElement({ attrs: { href: "/mod/forum/view.php?id=77" } });
      if (sel.includes("h3.name")) return makeElement({ text: "Course Announcement" });
      if (sel.includes("/course/view.php")) return makeElement({ text: "BLM3041 Compilers" });
      return null;
    },
  });

  const f = fixture("https://obs.yildiz.edu.tr/calendar/view.php?view=upcoming", {
    querySelectorAll: (sel) => sel.includes("eventlist") ? [card1, card2, card3] : [],
  });

  await f.flush();
  assert.equal(f.logs.length, 1);
  const record = f.logs[0][1];
  assert.equal(record.type, "deadlines_viewed");
  assert.equal(record.data.source, "upcoming");
  assert.equal(record.data.items.length, 3);
  assert.equal(record.data.items[0].eventId, "901");
  assert.equal(record.data.items[0].title, "Homework 2");
  assert.equal(record.data.items[0].course, "BLM3021 Operating Systems");
  assert.equal(record.data.items[0].type, "assignment");
  assert.equal(record.data.items[0].url, "https://obs.yildiz.edu.tr/mod/assign/view.php?id=4567");
  assert.match(record.data.items[0].due, /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$/);
  assert.equal(record.data.items[1].type, "quiz");
  assert.equal(record.data.items[1].title, "Midterm Quiz");
  assert.equal(record.data.items[2].type, "other");

  // Unchanged re-render does not emit a duplicate.
  f.mutation();
  await f.flush();
  assert.equal(f.logs.length, 1);
});


test("Moodle dashboard Timeline block extracts items using day-group timestamp and clock time", async () => {
  const dayHeader = makeElement({
    attrs: { "data-timestamp": String(Math.floor(new Date(2026, 11, 26, 0, 0, 0).getTime() / 1000)) },
    matches: (sel) => sel.includes("data-timestamp"),
  });
  const groupContent = { previousElementSibling: dayHeader };
  const row = makeElement({
    attrs: { "data-event-id": "tl-55" },
    text: "23:55 Lab 4",
    closest: (sel) => sel === "[data-region='event-list-group-content']" ? groupContent : null,
    querySelector: (sel) => {
      if (sel.includes("a[href*='/mod/']")) return makeElement({ attrs: { href: "/mod/assign/view.php?id=555" }, text: "Lab 4" });
      if (sel.includes("event-name-container a")) return makeElement({ text: "Lab 4" });
      if (sel.includes("text-muted")) return makeElement({ text: "Assignment is due · BLM2012 Algorithms" });
      return null;
    },
  });
  const timeline = makeElement({
    querySelectorAll: (sel) => sel.includes("event-list-item") ? [row] : [],
  });

  const f = fixture("https://obs.yildiz.edu.tr/my/", {
    querySelector: (sel) => sel.includes("timeline") ? timeline : null,
  });

  await f.flush();
  assert.equal(f.logs.length, 1);
  const item = f.logs[0][1].data.items[0];
  assert.equal(f.logs[0][1].data.source, "timeline");
  assert.equal(item.eventId, "tl-55");
  assert.equal(item.title, "Lab 4");
  assert.equal(item.course, "BLM2012 Algorithms");
  assert.equal(item.type, "assignment");
  assert.match(item.due, /^2026-12-26T23:55:00[+-]\d{2}:\d{2}$/);
});


test("Moodle assignment page works in English and Turkish, skips submission contents, and updates on submit", async () => {
  let submissionStatus = "No attempt";
  const makeDateRow = (label, value, datetime = null) => makeElement({
    text: `${label} ${value}`,
    querySelector: (sel) => {
      if (sel.includes("strong")) return makeElement({ text: label });
      if (sel === "time[datetime]" && datetime) return makeElement({ attrs: { datetime } });
      return null;
    },
  });
  const makeTableRow = (label, value, hasInput = false) => makeElement({
    querySelectorAll: (sel) => sel === "th, td" ? [
      makeElement({ text: label }),
      makeElement({
        text: value,
        querySelector: (s) => hasInput && s.includes("textarea") ? {} : null,
      }),
    ] : [],
  });

  const datesBlock = makeElement({
    querySelectorAll: () => [
      makeDateRow("Opened:", "Monday, 1 December 2026, 09:00", "2026-12-01T09:00:00+03:00"),
      makeDateRow("Due:", "Friday, 25 December 2026, 11:59 PM"),
      makeDateRow("Cut-off date:", "Sunday, 27 December 2026, 11:59 PM"),
    ],
  });
  const statusTable = makeElement({
    querySelectorAll: (sel) => sel === "tr" ? [
      makeTableRow("Submission status", submissionStatus),
      makeTableRow("Grading status", "Not graded"),
      makeTableRow("Online text", "My private essay text", true),
    ] : [],
  });
  const statusRoot = makeElement({ querySelectorAll: (sel) => sel === "table" ? [statusTable] : [] });

  const f = fixture("https://obs.yildiz.edu.tr/mod/assign/view.php?id=4567", {
    querySelector: (sel) => {
      if (sel.includes("page-header-headings")) return makeElement({ text: "Final Project Report" });
      if (sel.includes("activity-dates")) return datesBlock;
      if (sel === ".submissionstatustable") return statusRoot;
      return null;
    },
    querySelectorAll: (sel) => sel.includes("breadcrumb") ? [makeElement({ text: "BLM4001 Senior Design" })] : [],
  });

  await f.flush();
  assert.equal(f.logs.length, 1);
  const first = f.logs[0][1];
  assert.equal(first.type, "activity_viewed");
  assert.equal(first.mainType, "item");
  assert.equal(first.data.cmid, "4567");
  assert.equal(first.data.title, "Final Project Report");
  assert.equal(first.data.course, "BLM4001 Senior Design");
  assert.match(first.data.opened, /^2026-12-01T/);
  assert.match(first.data.due, /^2026-12-25T23:59:00[+-]\d{2}:\d{2}$/);
  assert.match(first.data.cutoff, /^2026-12-27T23:59:00[+-]\d{2}:\d{2}$/);
  assert.equal(first.data.submissionStatus, "No attempt");
  assert.equal(first.data.gradingStatus, "Not graded");
  assert.ok(!JSON.stringify(first).includes("private essay"));

  // After submitting, status changes -> emits updated item with same itemId.
  submissionStatus = "Submitted for grading";
  f.mutation();
  await f.flush();
  assert.equal(f.logs.length, 2);
  assert.equal(f.logs[1][1].itemId, first.itemId);
  assert.equal(f.logs[1][1].data.submissionStatus, "Submitted for grading");

  // Turkish Moodle interface labels
  const trDates = makeElement({
    querySelectorAll: () => [
      makeDateRow("Açılış:", "10 Şubat 2027, Çarşamba, 08:00"),
      makeDateRow("Son teslim tarihi:", "20 Şubat 2027, Cumartesi, 23:59"),
      makeDateRow("Kesin teslim tarihi:", "22 Şubat 2027, Pazartesi, 23:59"),
    ],
  });
  const trTable = makeElement({
    querySelectorAll: (sel) => sel === "tr" ? [
      makeTableRow("Gönderim durumu", "Notlandırma için gönderildi"),
      makeTableRow("Notlandırma durumu", "Notlandırılmadı"),
    ] : [],
  });
  const fTr = fixture("https://obs.yildiz.edu.tr/mod/assign/view.php?id=4568", {
    querySelector: (sel) => {
      if (sel.includes("page-header-headings")) return makeElement({ text: "Ödev 3" });
      if (sel.includes("activity-dates")) return trDates;
      if (sel === ".submissionstatustable") return makeElement({ querySelectorAll: () => [trTable] });
      return null;
    },
    querySelectorAll: (sel) => sel.includes("breadcrumb") ? [makeElement({ text: "BLM3011 Veri Yapıları" })] : [],
  });
  await fTr.flush();
  assert.equal(fTr.logs.length, 1);
  const trData = fTr.logs[0][1].data;
  assert.equal(trData.cmid, "4568");
  assert.match(trData.opened, /^2027-02-10T08:00:00[+-]\d{2}:\d{2}$/);
  assert.match(trData.due, /^2027-02-20T23:59:00[+-]\d{2}:\d{2}$/);
  assert.match(trData.cutoff, /^2027-02-22T23:59:00[+-]\d{2}:\d{2}$/);
  assert.equal(trData.submissionStatus, "Notlandırma için gönderildi");
  assert.equal(trData.gradingStatus, "Notlandırılmadı");
});


test("Moodle quiz page captures closes date and attempt state; grading view, disabled, hidden tab are skipped", async () => {
  const quizDates = makeElement({
    querySelectorAll: () => [
      makeElement({
        text: "Kapanış: 29 Aralık 2026, Salı, 20:00",
        querySelector: (sel) => sel.includes("strong") ? makeElement({ text: "Kapanış:" }) : null,
      }),
    ],
  });
  const attemptsTable = makeElement({
    querySelectorAll: (sel) => {
      if (sel.includes("thead")) return [makeElement({ text: "Deneme" }), makeElement({ text: "Durum" })];
      if (sel === "tbody tr") {
        return [makeElement({
          querySelectorAll: () => [makeElement({ text: "1" }), makeElement({ text: "Tamamlandı" })],
        })];
      }
      return [];
    },
  });

  const f = fixture("https://obs.yildiz.edu.tr/mod/quiz/view.php?id=8901", {
    querySelector: (sel) => {
      if (sel.includes("page-header-headings")) return makeElement({ text: "Quiz 2" });
      if (sel.includes("activity-dates")) return quizDates;
      if (sel.includes("quizattemptsummary")) return attemptsTable;
      return null;
    },
    querySelectorAll: (sel) => sel.includes("breadcrumb") ? [makeElement({ text: "BLM3041" })] : [],
  });

  // Disabled & hidden tab skip capture.
  f.settings.adapters.moodle = false;
  await f.flush();
  assert.equal(f.logs.length, 0);

  f.settings.adapters.moodle = true;
  f.context.document.hidden = true;
  f.mutation();
  await f.flush();
  assert.equal(f.logs.length, 0);

  f.context.document.hidden = false;
  f.listeners.visibilitychange();
  await f.flush();
  assert.equal(f.logs.length, 1);
  assert.equal(f.logs[0][1].data.cmid, "8901");
  assert.equal(f.logs[0][1].data.activityType, "quiz");
  assert.match(f.logs[0][1].data.closes, /^2026-12-29T20:00:00[+-]\d{2}:\d{2}$/);
  assert.equal(f.logs[0][1].data.submissionStatus, "Tamamlandı");

  // Grading action view must never be captured (other students' data).
  const fGrading = fixture("https://obs.yildiz.edu.tr/mod/assign/view.php?id=4567&action=grading", {
    querySelector: () => makeElement({ text: "Grading table" }),
  });
  await fGrading.flush();
  assert.equal(fGrading.logs.length, 0);

  // Idempotent injection
  const api = f.context.SecondBrainMoodle;
  vm.runInContext(sources[1], f.context);
  assert.equal(f.context.SecondBrainMoodle, api);
});
