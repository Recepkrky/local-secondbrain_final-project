import type { BackendError, SearchResult } from "./backend";

export function toBackendError(cause: unknown): BackendError {
  if (cause && typeof cause === "object") {
    const record = cause as Partial<BackendError>;
    if (typeof record.code === "string" || typeof record.message === "string") {
      return {
        code: record.code && record.code.length > 0 ? record.code : "error",
        message: record.message && record.message.length > 0 ? record.message : String(cause),
      };
    }
  }
  return {
    code: "error",
    message: cause instanceof Error ? cause.message : String(cause),
  };
}

export function formatScore(score: number): string {
  if (!Number.isFinite(score)) {
    return "—";
  }
  return score.toFixed(3);
}

export function getLocationLabel(chunk: Pick<SearchResult["chunk"], "page" | "heading">): string | null {
  const parts: string[] = [];
  if (chunk.page !== null && chunk.page !== undefined) {
    parts.push(`Page ${chunk.page}`);
  }
  const heading = chunk.heading?.trim();
  if (heading) {
    parts.push(heading);
  }
  return parts.length > 0 ? parts.join(" · ") : null;
}

export function formatFileSize(bytes: number | null): string | null {
  if (bytes === null || !Number.isFinite(bytes) || bytes < 0) {
    return null;
  }
  if (bytes < 1024) {
    return `${bytes} B`;
  }
  const units = ["KB", "MB", "GB", "TB"];
  let value = bytes / 1024;
  let unitIndex = 0;
  while (value >= 1024 && unitIndex < units.length - 1) {
    value /= 1024;
    unitIndex += 1;
  }
  return `${value >= 10 ? value.toFixed(0) : value.toFixed(1)} ${units[unitIndex]}`;
}

export function formatDateTime(iso: string | null): string | null {
  if (!iso) {
    return null;
  }
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) {
    return iso;
  }
  return parsed.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function statusPillTone(state: string): string {
  switch (state) {
    case "running":
    case "indexed":
    case "paused":
    case "starting":
    case "pending":
    case "failed":
    case "off":
    case "stopped":
    case "unavailable":
      return state;
    default:
      return "unknown";
  }
}
