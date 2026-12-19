// Calls to the Python backend through Rust (src-tauri/src/backend.rs).
// Protocol and field meanings: backend/server/README.md.
import { invoke } from "@tauri-apps/api/core";
import { listen, type UnlistenFn } from "@tauri-apps/api/event";

/** Rejection value of every call: a backend error, or timeout / backend_exited / backend_unavailable. */
export interface BackendError {
  code: string;
  message: string;
}

export interface ComponentStatus {
  state: string;
  folder?: string;
  folders?: string[];
  files?: string[];
  error?: string;
  reason?: string;
  warnings?: string[];
  port?: number; // browser: where the extension posts
  lastRun?: string; // contexts: when segments were last built
}

export interface Status {
  files: Record<string, number>;
  chunks: number;
  browserResources: number; // pages and items captured by the browser extension
  watching: ComponentStatus;
  tracking: ComponentStatus;
  media: ComponentStatus;
  browser?: ComponentStatus; // the browser extension's receiver, in the same backend
  contexts?: ComponentStatus; // batches activities and reviews contexts hourly (only where recording)
}

export interface SearchResult {
  file_id: number;
  path: string;
  name: string;
  score: number;
  chunk: { id: number; index: number; page: number | null; heading: string | null; text: string };
}

export interface FocusSpan {
  id: number;
  platform: string;
  app_name: string;
  app_id: string | null;
  window_title: string | null;
  document_path: string | null;
  file_id: number | null; // the indexed file the window showed, if any
  started_at: string;
  ended_at: string;
  duration_seconds: number;
  end_reason: string;
  kind: "active" | "idle"; // idle: no input for 5 minutes in this window (reading or away)
}

/** One stretch of a track playing in Spotify or Music, in the background or not. */
export interface MediaSpan {
  id: number;
  platform: string;
  app_name: string;
  app_id: string;
  title: string | null;
  artist: string | null;
  album: string | null;
  track_id: string | null;
  started_at: string;
  ended_at: string;
  duration_seconds: number;
  end_reason: "track_change" | "pause" | "stop" | "quit" | "sleep" | "shutdown";
}

export interface FileEvent {
  id: number;
  occurred_at: string;
  status: "indexed" | "moved" | "deleted" | "failed";
  path: string;
  old_path: string | null;
  file_id: number | null;
  error: string | null;
}

/** A file in files.list. Times here and elsewhere are local with their offset: "2026-10-28T18:12:01+03:00". */
export interface IndexedFile {
  id: number;
  path: string;
  name: string;
  status: string; // indexed, pending or failed
  project_id: number | null;
  chunks: number;
  error: string | null;
  size: number | null; // null if the file is gone
  modified_at: string | null;
}

export interface WatchedRoot {
  path: string;
  name: string;
  kind: "dir";
  exists: boolean;
  indexedCount: number;
  hasGitignore: boolean;
  gitignoreInheritedFrom: string | null;
  hasCoreignore: boolean;
  coreignoreRuleCount: number;
}

export interface WatchedFile {
  path: string;
  name: string;
  kind: "file";
  exists: boolean;
  status: string | null;
}

export interface WatchList {
  roots: WatchedRoot[];
  files: WatchedFile[];
  /** True where this backend does not watch (another Core records): saved locations, not editable here. */
  readOnly?: boolean;
  reason?: string;
}

export interface AddWatchResult extends WatchList {
  added: Array<{ path: string; kind: "dir" | "file" }>;
  removedFiles: number;
  queued: number;
}

export interface RemoveWatchResult extends WatchList {
  removedFiles: number;
  queued: number;
}

export interface IgnoreRuleEntry {
  line: number;
  pattern: string;
  negated: boolean;
}

/** Optional `.coreignore` rules for a watched directory, plus whether `.gitignore` is active. */
export interface IgnoreRules {
  folder: string;
  path: string;
  exists: boolean;
  content: string;
  rules: IgnoreRuleEntry[];
  gitignore: { path: string; exists: boolean; inheritedFrom?: string | null };
  defaults: string[];
}

export interface SaveIgnoreRulesResult extends IgnoreRules {
  removed: number;
  queued: number;
}

export interface IgnoredEntry {
  path: string;
  root: string;
  relativePath: string;
  name: string;
  kind: "file" | "dir";
  source: string;
  sourcePath: string;
  pattern: string;
  line: number;
}

export interface IgnoredList {
  items: IgnoredEntry[];
  total: number;
  truncated: boolean;
}

export interface IgnorePathResult {
  path: string;
  root: string;
  removed: number;
  queued: number;
  ignore: IgnoreRules;
}

export interface UnignorePathResult extends IgnorePathResult {
  action: "removed_rule" | "added_negation" | "already_tracked";
}

/** A track playing right now (media.now, media.playing). */
export interface NowPlaying {
  app_name: string;
  app_id: string;
  title: string | null;
  artist: string | null;
  album: string | null;
  track_id: string | null;
  started_at: string;
  seconds: number; // played so far
}

/** A numbered passage an answer is based on (ask). */
export interface AnswerSource {
  number: number;
  file_id: number;
  chunk_id: number;
  path: string;
  name: string;
  page: number | null;
  heading: string | null;
  score: number;
  text: string;
}

/**
 * An answer by the local LLM; `cited` lists the source numbers it uses. `basis`: "files" (from the
 * sources), "general" (the model's own knowledge; only with filesOnly false), "none" (not found).
 */
export interface Answer {
  answer: string;
  sources: AnswerSource[];
  cited: number[];
  basis: "files" | "general" | "none" | "tools";
}

/** A page or item captured by the browser extension (browser.recent). Times are UTC with "Z". */
export interface BrowserResource {
  resourceId: number;
  schemaVersion: number;
  id: string;
  itemId: string | null;
  mainType: "item" | "event";
  adapter: string;
  type: string;
  occurredAt: string;
  url: string;
  title: string;
  data: Record<string, unknown>;
}

/** A long-running goal or interest, built from recorded activity (contexts.list). */
export interface ContextSummary {
  id: number;
  name: string;
  nameSource: "anchor" | "title" | "model" | "user"; // anchor: a project folder or repository
  status: "provisional" | "active" | "archived"; // provisional: suggested by Core, not confirmed yet
  description: string;
  segments: number;
  seconds: number;
  days: number;
  firstAt: string | null;
  lastAt: string | null;
  anchors: string[]; // "folder:core", "repo:…", "doc:…", "playlist:…"
  inProgress: boolean; // the session going on right now adds to it
}

export interface SegmentItem {
  text: string;
  label: string; // site, app, or action ("YouTube", "Terminal", "file indexed")
  seconds: number;
}

/** One thread of related activity inside a session (contexts.segments). */
export interface SegmentSummary {
  id: number;
  contextId: number | null;
  title: string | null;
  status: "active" | "suspended" | "closed"; // active: its session is still going on
  startedAt: string;
  endedAt: string | null;
  seconds: number;
  anchor: string | null;
  assignment: { method: "rule" | "similarity" | "new" | "user" | null; reason: string | null };
  items: SegmentItem[];
  music: string[];
}

export interface ContextList {
  contexts: ContextSummary[];
  unassigned: { segments: number; seconds: number };
  job: ComponentStatus;
}

export type BackendEvent =
  | { event: "ready"; data: { protocol: number; pid: number } & Omit<Status, "files" | "chunks"> }
  | { event: "file.event"; data: FileEvent & { name: string; chunks?: number } }
  | { event: "activity.span"; data: FocusSpan }
  | { event: "media.playing"; data: NowPlaying }
  | { event: "media.span"; data: MediaSpan }
  | { event: "browser.capture"; data: { resourceId: number; updated: boolean } }
  | { event: "contexts.updated"; data: Record<string, unknown> }
  | { event: "fatal"; data: { message: string } }
  | { event: "backend.exited"; data: Record<string, never> };

export function request<T>(method: string, params: Record<string, unknown> = {}): Promise<T> {
  return invoke<T>("backend_request", { method, params });
}

/**
 * Every backend event. "ready" can arrive before the page listens, so call status() on start
 * instead of waiting for it.
 */
export function onBackendEvent(handler: (message: BackendEvent) => void): Promise<UnlistenFn> {
  if (!("__TAURI_INTERNALS__" in window)) return Promise.resolve(() => {});
  return listen<BackendEvent>("backend-event", (event) => handler(event.payload));
}

export const status = () => request<Status>("status");
export const search = (query: string, k = 5) =>
  request<{ results: SearchResult[]; warnings: string[] }>("search", { query, k });
// Can take 10-30 seconds on the CPU (the first call also loads the model); a general-knowledge
// fallback (filesOnly false) asks the model twice. history: the earlier turns, for follow-ups.
export interface AskTurn {
  question: string;
  answer: string;
}
export const ask = (query: string, k = 5, filesOnly = true, history: AskTurn[] = []) =>
  request<Answer>("ask", { query, k, files_only: filesOnly, history });
// Only the model's own knowledge, no search: offered under an answer from the files.
export const askGeneral = (query: string, history: AskTurn[] = []) =>
  request<Answer>("ask", { query, general: true, history });
export async function pickPaths(kind: "folder" | "file"): Promise<string[]> {
  if (!("__TAURI_INTERNALS__" in window)) {
    throw { code: "unavailable", message: "Native file picker requires the desktop app." };
  }
  return invoke<string[]>("pick_paths", { kind });
}

export const listFiles = (options: { limit?: number; offset?: number; status?: string } = {}) =>
  request<{ total: number; files: IndexedFile[] }>("files.list", options);
export const listWatchPaths = () => request<WatchList>("files.watch.list");
export const addWatchPaths = (paths: string[]) =>
  request<AddWatchResult>("files.watch.add", { paths });
export const removeWatchPath = (path: string) =>
  request<RemoveWatchResult>("files.watch.remove", { path });
export const getIgnoreRules = (root?: string) =>
  request<IgnoreRules>("files.ignore.get", root ? { root } : {});
export const setIgnoreRules = (content: string, previous: string, root?: string) =>
  request<SaveIgnoreRulesResult>("files.ignore.set", root ? { content, previous, root } : { content, previous });
export const addIgnorePath = (path: string, root?: string, kind?: "file" | "dir") =>
  request<IgnorePathResult>("files.ignore.add", {
    path,
    ...(root ? { root } : {}),
    ...(kind ? { kind } : {}),
  });
export const unignorePath = (path: string, root?: string, kind?: "file" | "dir") =>
  request<UnignorePathResult>("files.ignore.unignore", {
    path,
    ...(root ? { root } : {}),
    ...(kind ? { kind } : {}),
  });
export const listIgnoredFiles = (root?: string, limit = 500) =>
  request<IgnoredList>("files.ignored.list", root ? { root, limit } : { limit });
export const recentActivity = (limit = 20) => request<FocusSpan[]>("activity.recent", { limit });
export const recentMedia = (limit = 20) => request<MediaSpan[]>("media.recent", { limit });
export const nowPlaying = () => request<{ playing: NowPlaying[]; media: ComponentStatus }>("media.now");
export const recentFiles = (limit = 20) => request<FileEvent[]>("files.recent", { limit });
export const recentBrowser = (limit = 20) => request<BrowserResource[]>("browser.recent", { limit });
export const pauseTracking = () => request<{ tracking: ComponentStatus; media: ComponentStatus }>("tracking.pause");
export const resumeTracking = () => request<{ tracking: ComponentStatus; media: ComponentStatus }>("tracking.resume");
export const listContexts = () => request<ContextList>("contexts.list");
// contextId null: the segments not in a context yet.
export const contextSegments = (contextId: number | null, limit = 50) =>
  request<{ segments: SegmentSummary[] }>(
    "contexts.segments",
    contextId === null ? { unassigned: true, limit } : { contextId, limit },
  );
export const renameContext = (id: number, name: string) =>
  request<{ id: number; name: string }>("contexts.rename", { id, name });
export const confirmContext = (id: number) => request<{ id: number; status: string }>("contexts.confirm", { id });
export const mergeContexts = (id: number, into: number) =>
  request<{ id: number; moved: number }>("contexts.merge", { id, into });
// contextId null: a new context of its own.
export const moveSegment = (id: number, contextId: number | null) =>
  request<{ id: number; contextId: number }>("segments.move", { id, contextId });
export const refreshContexts = () => request<Record<string, unknown>>("contexts.refresh");


export interface ToolResult {
  answer: string;
  cited: number[];
  sources: Array<{
    number: number;
    tool: string;
    file?: number;
    chunk?: number;
    path?: string;
    url?: string;
    title?: string;
    text?: string;
    content?: string;
  }>;
}
export const runTools = (query: string, approvedWebQuery?: string) =>
  request<ToolResult | {approvalRequired: {query: string; provider: string}}>("tools.run", {query, approvedWebQuery});
