import { invoke } from "@tauri-apps/api/core";
import { listen, type UnlistenFn } from "@tauri-apps/api/event";

export interface BackendError {
  code: string;
  message: string;
}

export interface Status {
  files: Record<string, number>;
  chunks: number;
  browserResources: number;
  activities: number;
}

export interface SearchResult {
  file_id: number;
  path: string;
  name: string;
  score: number;
  chunk: { id: number; index: number; page: number | null; heading: string | null; text: string };
}

export interface IndexedFile {
  id: number;
  path: string;
  name: string;
  status: string;
  project_id: number | null;
  error: string | null;
}

export interface Activity {
  id: number;
  occurredAt: string;
  type: string;
  application: string | null;
  role: string | null;
  name: string | null;
  data: Record<string, unknown>;
  segment_id: number | null;
}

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
  | { event: "ready"; data: { protocol: number; pid: number } }
  | { event: "fatal"; data: { message: string } }
  | { event: "backend.exited"; data: Record<string, never> };

export function request<T>(method: string, params: Record<string, unknown> = {}): Promise<T> {
  return invoke<T>("backend_request", { method, params });
}

export function onBackendEvent(handler: (message: BackendEvent) => void): Promise<UnlistenFn> {
  return listen<BackendEvent>("backend-event", event => handler(event.payload));
}

export const status = () => request<Status>("status");
export const search = (query: string, k = 5) =>
  request<{ results: SearchResult[]; warnings: string[] }>("search", { query, k });
export const listFiles = (options: { limit?: number; offset?: number; status?: string } = {}) =>
  request<{ total: number; files: IndexedFile[] }>("files.list", options);
export const recentActivity = (limit = 20) => request<Activity[]>("activity.recent", { limit });
export const recentBrowser = (limit = 20) => request<BrowserResource[]>("browser.recent", { limit });
