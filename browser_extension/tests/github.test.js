import { installEvents, assertRecord, settleEvents } from "./helpers.js";
import assert from "node:assert/strict";
import test from "node:test";
import vm from "node:vm";
import { readFile } from "node:fs/promises";

const sources = await Promise.all(["selectors.js", "content.js"].map(name =>
  readFile(new URL(`../adapters/github/${name}`, import.meta.url), "utf8")));


function fixture() {
  const logs = [];
  const settings = { adapters: { github: true } };
  const state = { selected: "README", repositoryId: "1234", fullName: "Owner/Repo", content: "README heading\n\nParagraph\nconst x = 1;", hasReadme: true, hasNavigation: true };
  let tick;
  const article = { get innerText() { return state.content; }, getClientRects: () => [{}] };
  const navigation = {
    querySelector: () => ({ querySelector: () => ({ textContent: state.selected }) }),
    parentElement: { parentElement: { querySelector: () => state.hasReadme ? article : null } },
  };
  const context = vm.createContext({
    URL, location: { href: "https://github.com/Owner/Repo?tab=readme-ov-file" },
    document: {
      hidden: false, title: "Owner/Repo · GitHub", addEventListener: () => {},
      querySelector: selector => {
        if (selector.includes('repository_id')) return { content: state.repositoryId };
        if (selector.includes('repository_nwo')) return { content: state.fullName };
        if (selector.startsWith('nav')) return state.hasNavigation ? navigation : null;
        return state.hasReadme ? article : null;
      },
    },
    window: { addEventListener: () => {} },
    console: { info: () => {}, log: (...args) => { assertRecord(args[1], "github", "item"); logs.push(args); } },
    SecondBrainLogger: { warn: () => {} },
    setInterval: fn => { tick = fn; },
  });
  installEvents(context, settings);
  sources.forEach(source => vm.runInContext(source, context));
  return { context, logs, state, settings, tick: () => tick(), settle: () => settleEvents(context) };
}


test("repository root captures rendered README in the shared item schema once", async () => {
  const f = fixture(); await f.settle();
  assert.equal(f.logs.length, 1);
  const record = f.logs[0][1];
  assert.equal(record.type, "repository_readme_viewed");
  assert.equal(record.data.content, f.state.content);
  assert.equal(record.data.repositoryUrl, "https://github.com/Owner/Repo");
  f.tick(); await f.settle(); assert.equal(f.logs.length, 1);
});


test("License/Contributing selections are ignored until README is selected", async () => {
  const f = fixture(); f.state.selected = "License";
  await f.settle(); assert.equal(f.logs.length, 0);
  f.state.selected = "Contributing";
  f.tick(); await f.settle(); assert.equal(f.logs.length, 0);
  f.state.selected = "README";
  f.tick(); await f.settle(); assert.equal(f.logs.length, 1);
});


test("profile, issues, file pages and different hosts are not repository roots", async () => {
  const f = fixture(); await f.settle();
  const api = f.context.SecondBrainGitHub;
  for (const href of ["https://github.com/Owner", "https://github.com/Owner/Repo/issues", "https://github.com/Owner/Repo/blob/main/README.md", "https://example.com/Owner/Repo"]) {
    f.context.location.href = href;
    assert.equal(api.repositoryContext(), null);
  }
  f.context.location.href = "https://github.com/settings/profile";
  assert.equal(api.readReadme(), null);
});


test("stale repository metadata prevents old README capture during navigation", async () => {
  const f = fixture();
  f.state.fullName = "Other/Repo";
  await f.settle(); assert.equal(f.logs.length, 0);
  f.state.fullName = "Owner/Repo";
  f.tick(); await f.settle(); assert.equal(f.logs.length, 1);
});


test("repository rename keeps identity while different repositories get different itemIds", async () => {
  const f = fixture(); await f.settle();
  const first = f.logs[0][1];
  f.context.location.href = "https://github.com/NewOwner/Renamed";
  f.state.fullName = "NewOwner/Renamed"; f.state.content = "Updated README";
  f.tick(); await f.settle();
  assert.equal(first.itemId, f.logs[1][1].itemId);
  assert.notEqual(first.id, f.logs[1][1].id);
  f.context.location.href = "https://github.com/Other/Project";
  f.state.fullName = "Other/Project"; f.state.repositoryId = "5678";
  f.tick(); await f.settle();
  assert.notEqual(first.itemId, f.logs[2][1].itemId);
});


test("missing/empty README or repository identity waits without emitting an item", async () => {
  const f = fixture(); f.state.hasReadme = false;
  await f.settle(); assert.equal(f.logs.length, 0);
  f.state.hasReadme = true; f.state.content = "";
  f.tick(); await f.settle(); assert.equal(f.logs.length, 0);
  f.state.content = "Text"; f.state.repositoryId = "";
  f.tick(); await f.settle(); assert.equal(f.logs.length, 0);
  f.state.repositoryId = "1234";
  f.tick(); await f.settle(); assert.equal(f.logs.length, 1);
});


test("disabled and hidden pages remain silent; legacy readme container works", async () => {
  const f = fixture(); f.settings.adapters.github = false;
  await f.settle(); assert.equal(f.logs.length, 0);
  f.settings.adapters.github = true; f.context.document.hidden = true;
  f.tick(); await f.settle(); assert.equal(f.logs.length, 0);
  f.context.document.hidden = false; f.state.hasNavigation = false;
  f.tick(); await f.settle(); assert.equal(f.logs.length, 1);
  vm.runInContext(sources[1], f.context);
  await f.settle(); assert.equal(f.logs.length, 1);
});
