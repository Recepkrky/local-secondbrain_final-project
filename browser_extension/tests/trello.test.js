import { installEvents, assertRecord, settleEvents } from "./helpers.js";
import assert from "node:assert/strict";
import test from "node:test";
import vm from "node:vm";
import { readFile } from "node:fs/promises";

const sources = await Promise.all(["selectors.js", "content.js"].map(name =>
  readFile(new URL(`../adapters/trello/${name}`, import.meta.url), "utf8")));


function board() {
  return {
    id: "a".repeat(24), shortLink: "AbCd1234", name: "Fixture board",
    lists: [{ id: "list-b", name: "Done", pos: 2, closed: false }, { id: "list-a", name: "Todo", pos: 1, closed: false }],
    members: [{ id: "member-a", fullName: "Alice" }],
    cards: [{ id: "card-a", idBoard: "a".repeat(24), idList: "list-a", name: "Task",
      desc: "Description\nSecond line", labels: [{ id: "label-a", name: "Urgent", color: "red" }],
      due: "2026-10-20T12:00:00.000Z", dueComplete: false, closed: false, pos: 1, idMembers: ["member-a", "unknown"] }],
    actions: [{ text: "Must not be captured" }],
  };
}


function fixture() {
  const logs = [];
  const warnings = [];
  const requests = [];
  const settings = { adapters: { trello: true } };
  const raw = board();
  let tick;
  let responder = async () => ({ ok: true, headers: { get: () => "application/json; charset=utf-8" }, json: async () => raw });
  const context = vm.createContext({
    URL, AbortController,
    location: { href: "https://trello.com/b/AbCd1234/fixture-board?filter=none" },
    document: { title: "Fixture board | Trello", hidden: false, querySelector: () => ({}), addEventListener: () => {} },
    window: { addEventListener: () => {} },
    console: { info: () => {}, log: (...args) => { assertRecord(args[1], "trello", "item"); logs.push(args); } },
    SecondBrainLogger: { warn: (...args) => warnings.push(args) },
    setTimeout: () => 1, clearTimeout: () => {}, setInterval: fn => { tick = fn; },
    fetch: async (url, options) => { requests.push({ url, options }); return responder(); },
  });
  installEvents(context, settings);
  sources.forEach(source => vm.runInContext(source, context));
  return { context, raw, settings, logs, warnings, requests, tick: () => tick(),
    settle: () => settleEvents(context), respond: fn => { responder = fn; } };
}


test("board export becomes one item with ordered lists, card details and resolved assignees", async () => {
  const f = fixture(); await f.settle();
  assert.equal(f.requests[0].url, "https://trello.com/b/AbCd1234/fixture-board.json");
  assert.equal(f.requests[0].options.credentials, "same-origin");
  const data = f.logs[0][1].data;
  assert.equal(data.name, "Fixture board");
  assert.deepEqual(Array.from(data.lists, list => list.name), ["Todo", "Done"]);
  const card = data.lists[0].cards[0];
  assert.equal(card.description, "Description\nSecond line");
  assert.equal(card.labels[0].color, "red");
  assert.equal(card.dueAt, "2026-10-20T12:00:00.000Z");
  assert.equal(card.assignees[0].name, "Alice");
  assert.equal(card.assignees[1].name, null);
  assert.equal(Object.hasOwn(data, "actions"), false);
  f.tick(); await f.settle();
  assert.equal(f.requests.length, 1);
});


test("same board revisited after changes has the same itemId and a new record ID", async () => {
  const f = fixture(); await f.settle();
  const first = f.logs[0][1];
  f.context.location.href = "https://trello.com/";
  f.tick(); await f.settle();
  f.context.location.href = "https://trello.com/b/AbCd1234/renamed-board";
  f.raw.name = "Renamed"; f.raw.cards[0].desc = "Edited";
  f.tick(); await f.settle();
  const second = f.logs[1][1];
  assert.equal(first.itemId, second.itemId);
  assert.notEqual(first.id, second.id);
  assert.equal(second.data.name, "Renamed");
});


test("wrong board, incomplete exports and orphan cards are rejected", async () => {
  const f = fixture(); await f.settle();
  const normalize = f.context.SecondBrainTrello.normalizeBoard;
  assert.throws(() => normalize(board(), "other123"));
  const incomplete = board(); delete incomplete.cards;
  assert.throws(() => normalize(incomplete, "AbCd1234"));
  const orphan = board(); orphan.cards[0].idList = "missing";
  assert.throws(() => normalize(orphan, "AbCd1234"));
});


test("archived flags remain in the snapshot and empty boards are supported", async () => {
  const f = fixture();
  f.raw.cards[0].closed = true;
  f.raw.lists[0].closed = true;
  await f.settle();
  assert.equal(f.logs[0][1].data.lists[0].cards[0].closed, true);
  assert.equal(f.logs[0][1].data.lists[1].closed, true);
  const empty = board(); empty.lists = []; empty.cards = [];
  assert.equal(f.context.SecondBrainTrello.normalizeBoard(empty, empty.shortLink).lists.length, 0);
});


test("disabled adapter and background board do not request JSON", async () => {
  const f = fixture(); f.settings.adapters.trello = false;
  await f.settle(); assert.equal(f.requests.length, 0);
  f.settings.adapters.trello = true; f.context.document.hidden = true;
  f.tick(); await f.settle(); assert.equal(f.requests.length, 0);
  f.context.document.hidden = false;
  f.tick(); await f.settle(); assert.equal(f.logs.length, 1);
});


test("HTML authentication response is rejected without repeated requests", async () => {
  const f = fixture();
  f.respond(async () => ({ ok: true, headers: { get: () => "text/html" } }));
  await f.settle();
  assert.equal(f.logs.length, 0); assert.equal(f.warnings.length, 1);
  f.tick(); await f.settle(); assert.equal(f.requests.length, 1);
});


test("navigation cancels export and a card JSON URL is never treated as a board", async () => {
  const f = fixture(); let resolve;
  f.respond(() => new Promise(done => { resolve = done; }));
  await f.settle();
  f.context.location.href = "https://trello.com/c/card1234/task";
  f.tick(); assert.equal(f.requests[0].options.signal.aborted, true);
  resolve({ ok: true, headers: { get: () => "application/json" }, json: async () => f.raw });
  await f.settle(); assert.equal(f.logs.length, 0);
  const api = f.context.SecondBrainTrello;
  assert.equal(api.boardContext(), null);
  f.context.location.href = "https://trello.com/b/AbCd1234/board.json";
  assert.equal(api.boardContext(), null);
});
