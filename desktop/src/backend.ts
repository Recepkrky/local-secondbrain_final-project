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
  error?: string;
  reason?: string;
  warnings?: string[];
}

export interface Status {
  files: Record<string, number>;
  chunks: number;
  browserResources: number; // pages and items captured by the browser extension
  watching: ComponentStatus;
  tracking: ComponentStatus;
  media: ComponentStatus;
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

export type BackendEvent =
  | { event: "ready"; data: { protocol: number; pid: number } & Omit<Status, "files" | "chunks"> }
  | { event: "file.event"; data: FileEvent & { name: string; chunks?: number } }
  | { event: "activity.span"; data: FocusSpan }
  | { event: "media.playing"; data: NowPlaying }
  | { event: "media.span"; data: MediaSpan }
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
  return listen<BackendEvent>("backend-event", (event) => handler(event.payload));
}

export const status = () => request<Status>("status");
export const search = (query: string, k = 5) =>
  request<{ results: SearchResult[]; warnings: string[] }>("search", { query, k });
export const listFiles = (options: { limit?: number; offset?: number; status?: string } = {}) =>
  request<{ total: number; files: IndexedFile[] }>("files.list", options);
export const recentActivity = (limit = 20) => request<FocusSpan[]>("activity.recent", { limit });
export const recentMedia = (limit = 20) => request<MediaSpan[]>("media.recent", { limit });
export const nowPlaying = () => request<{ playing: NowPlaying[]; media: ComponentStatus }>("media.now");
export const recentFiles = (limit = 20) => request<FileEvent[]>("files.recent", { limit });
export const recentBrowser = (limit = 20) => request<BrowserResource[]>("browser.recent", { limit });
export const pauseTracking = () => request<{ tracking: ComponentStatus; media: ComponentStatus }>("tracking.pause");
export const resumeTracking = () => request<{ tracking: ComponentStatus; media: ComponentStatus }>("tracking.resume");
