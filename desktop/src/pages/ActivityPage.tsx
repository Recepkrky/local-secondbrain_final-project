import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  nowPlaying,
  onBackendEvent,
  recentActivity,
  recentBrowser,
  recentFiles,
  recentMedia,
  type BackendError,
  type BrowserResource,
  type FileEvent,
  type FocusSpan,
  type MediaSpan,
  type NowPlaying,
} from "../backend";
import { RefreshIcon } from "../components/Icons";
import { Topbar, type TopbarSharedProps } from "../components/Topbar";
import { toBackendError } from "../utils";
import { dayLabel, formatDuration } from "./activityFormat";
import { ContextsView } from "./ContextsView";

type Kind = "window" | "browser" | "media" | "file";

/** One row of the timeline, from any of the four recorded sources. */
interface Entry {
  key: string;
  kind: Kind;
  at: Date;
  title: string;
  keywords?: string;
  detail: string;
  seconds: number | null;
}

const LIMIT = 60;
const REFRESH_DELAY_MS = 1500; // live events arrive in bursts; refetch once they settle
const POLL_MS = 60_000; // a safety net; changes arrive as live events

const FILTERS: [Kind | "all", string][] = [
  ["all", "All"],
  ["window", "Windows"],
  ["browser", "Browser"],
  ["media", "Music"],
  ["file", "Files"],
];

const KIND_LABEL: Record<Kind, string> = {
  window: "Window",
  browser: "Browser",
  media: "Music",
  file: "File",
};

const FILE_VERBS: Record<FileEvent["status"], string> = {
  indexed: "Indexed",
  moved: "Moved",
  deleted: "Deleted",
  failed: "Could not index",
};

const BROWSER_VERBS: Record<string, string> = {
  video_watched: "Watched",
  watch_later_saved: "Saved to Watch later",
  watch_later_removed: "Removed from Watch later",
  playlist_saved: "Saved to playlist",
  playlist_removed: "Removed from playlist",
  email_viewed: "Read",
  email_send_clicked: "Sent",
  events_viewed: "Viewed the calendar",
  event_viewed: "Opened an event",
};

const SITE_NAMES: Record<string, string> = {
  youtube: "YouTube", gmail: "Gmail", outlook: "Outlook", google_calendar: "Google Calendar",
  google_docs: "Google Docs", github: "GitHub", arxiv: "arXiv",
};

const baseName = (path: string) => path.split(/[\\/]/).pop() || path;

function fromFocus(span: FocusSpan): Entry | null {
  if (span.kind === "idle") {
    return null;
  }
  const title = span.window_title?.trim();
  return {
    key: `w${span.id}`,
    kind: "window",
    at: new Date(span.started_at),
    title: title || span.app_name,
    detail: title && title !== span.app_name ? span.app_name : "",
    seconds: span.duration_seconds,
  };
}

function fromMedia(span: MediaSpan): Entry {
  return {
    key: `m${span.id}`,
    kind: "media",
    at: new Date(span.started_at),
    title: span.title || "Unknown track",
    detail: [span.artist, span.app_name].filter(Boolean).join(" · "),
    seconds: span.duration_seconds,
  };
}

function fromFile(event: FileEvent): Entry {
  const from = event.old_path ? ` from ${baseName(event.old_path)}` : "";
  return {
    key: `f${event.id}`,
    kind: "file",
    at: new Date(event.occurred_at),
    title: baseName(event.path),
    detail: [`${FILE_VERBS[event.status] ?? event.status}${from}`, event.error].filter(Boolean).join(" · "),
    seconds: null,
  };
}

function fromBrowser(item: BrowserResource): Entry {
  const text = (key: string) => {
    const value = item.data[key];
    return typeof value === "string" && value.trim() ? value.trim() : null;
  };
  const verb = BROWSER_VERBS[item.type] ?? item.type.replace(/_/g, " ");
  const playlist = item.type.startsWith("playlist") ? text("playlistName") : null;
  const site = SITE_NAMES[item.adapter] ?? item.adapter.charAt(0).toUpperCase() + item.adapter.slice(1);
  return {
    key: `b${item.resourceId}`,
    kind: "browser",
    keywords: item.keywords,
    at: new Date(item.occurredAt),
    // The page title says little for some sites (Outlook's is always "Mail - <name> - Outlook"):
    // the captured subject or title comes first.
    title: text("videoTitle") || text("subject") || text("title") || item.title || item.url,
    detail: [site, playlist ? `${verb} “${playlist}”` : verb, text("channelName")].filter(Boolean).join(" · "),
    seconds: null,
  };
}

/** Back-to-back rows of the same window or track (newest first) become one row with their
 * total time: switching away for a moment should not split one task into many lines. */
function mergeRepeats(sorted: Entry[]): Entry[] {
  const merged: Entry[] = [];
  for (const entry of sorted) {
    const last = merged[merged.length - 1];
    if (
      last &&
      (entry.kind === "window" || entry.kind === "media") &&
      last.kind === entry.kind &&
      last.title === entry.title &&
      last.detail === entry.detail &&
      last.at.toDateString() === entry.at.toDateString()
    ) {
      merged[merged.length - 1] = {
        ...last,
        at: entry.at, // the earlier start
        seconds: (last.seconds ?? 0) + (entry.seconds ?? 0),
      };
    } else {
      merged.push(entry);
    }
  }
  return merged;
}

interface ActivityPageProps {
  topbar: TopbarSharedProps;
}

export function ActivityPage({ topbar }: ActivityPageProps) {
  const [entries, setEntries] = useState<Entry[]>([]);
  const [playing, setPlaying] = useState<NowPlaying[]>([]);
  const [filter, setFilter] = useState<Kind | "all">("all");
  const [loading, setLoading] = useState(true);
  const [errors, setErrors] = useState<BackendError[]>([]);
  const [view, setView] = useState<"timeline" | "contexts">("timeline");
  const [contextsRefresh, setContextsRefresh] = useState(0);
  const [contextsBusy, setContextsBusy] = useState(false);
  const refreshTimer = useRef<number | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    // Each source on its own: media tracking can be off while the rest works.
    const [focus, media, browser, files, now] = await Promise.allSettled([
      recentActivity(LIMIT),
      recentMedia(LIMIT),
      recentBrowser(LIMIT),
      recentFiles(LIMIT),
      nowPlaying(),
    ]);
    const next: Entry[] = [];
    const failures: BackendError[] = [];
    const take = <T,>(result: PromiseSettledResult<T[]>, convert: (item: T) => Entry | null) => {
      if (result.status === "fulfilled") {
        result.value.forEach((item) => {
          const entry = convert(item);
          if (entry && !Number.isNaN(entry.at.getTime())) {
            next.push(entry);
          }
        });
      } else {
        const error = toBackendError(result.reason);
        if (error.code !== "unavailable") {
          failures.push(error);
        }
      }
    };
    take(focus, fromFocus);
    take(media, fromMedia);
    take(browser, fromBrowser);
    take(files, fromFile);
    next.sort((a, b) => b.at.getTime() - a.at.getTime());
    setEntries(next);
    setPlaying(now.status === "fulfilled" ? now.value.playing : []);
    setErrors(failures);
    setLoading(false);
  }, []);

  useEffect(() => {
    void load();
    const poll = window.setInterval(() => void load(), POLL_MS);
    const scheduleRefresh = () => {
      if (refreshTimer.current !== null) {
        window.clearTimeout(refreshTimer.current);
      }
      refreshTimer.current = window.setTimeout(() => void load(), REFRESH_DELAY_MS);
    };
    const unlisten = onBackendEvent((message) => {
      if (["activity.span", "media.span", "media.playing", "file.event", "browser.capture"].includes(message.event)) {
        scheduleRefresh();
      }
    });
    return () => {
      window.clearInterval(poll);
      if (refreshTimer.current !== null) {
        window.clearTimeout(refreshTimer.current);
      }
      void unlisten.then((stop) => stop());
    };
  }, [load]);

  const days = useMemo(() => {
    const groups: [string, Entry[]][] = [];
    const shown = mergeRepeats(entries.filter((entry) => filter === "all" || entry.kind === filter));
    for (const entry of shown) {
      const label = dayLabel(entry.at);
      const last = groups[groups.length - 1];
      if (last && last[0] === label) {
        last[1].push(entry);
      } else {
        groups.push([label, [entry]]);
      }
    }
    return groups;
  }, [entries, filter]);

  return (
    <>
      <Topbar
        {...topbar}
        pageTitle="Activity"
        actions={
          view === "timeline" ? (
            <button type="button" className="btn-secondary" disabled={loading} onClick={() => void load()}>
              <RefreshIcon />
              <span>{loading ? "Refreshing…" : "Refresh"}</span>
            </button>
          ) : (
            <button
              type="button"
              className="btn-secondary"
              disabled={contextsBusy}
              onClick={() => setContextsRefresh((count) => count + 1)}
            >
              <RefreshIcon />
              <span>{contextsBusy ? "Classifying…" : "Classify now"}</span>
            </button>
          )
        }
      />

      <main id="main" className="page-main">
        <div className="segment-control activity-views" role="tablist" aria-label="Activity view">
          {(
            [
              ["timeline", "Timeline"],
              ["contexts", "Contexts"],
            ] as const
          ).map(([value, label]) => (
            <button
              key={value}
              type="button"
              role="tab"
              aria-selected={view === value}
              className={view === value ? "segment-btn is-active" : "segment-btn"}
              onClick={() => setView(value)}
            >
              {label}
            </button>
          ))}
        </div>

        {view === "contexts" ? (
          <ContextsView refreshKey={contextsRefresh} onBusyChange={setContextsBusy} />
        ) : (
          <>
            <p className="activity-intro">
              What Core recorded on this computer: focused windows, pages and videos from the browser
              extension, music, and changes in your watched folder. Nothing leaves this computer.
            </p>

            {playing.length > 0 && (
              <section className="settings-card activity-now" aria-label="Playing now">
                {playing.map((track) => (
                  <div key={track.app_id} className="activity-now-row">
                    <span className="activity-kind is-media">Playing now</span>
                    <strong>{track.title || "Unknown track"}</strong>
                    <span>{[track.artist, track.app_name].filter(Boolean).join(" · ")}</span>
                  </div>
                ))}
              </section>
            )}

            <div className="segment-control activity-filters" role="radiogroup" aria-label="Show">
              {FILTERS.map(([value, label]) => (
                <button
                  key={value}
                  type="button"
                  role="radio"
                  aria-checked={filter === value}
                  className={filter === value ? "segment-btn is-active" : "segment-btn"}
                  onClick={() => setFilter(value)}
                >
                  {label}
                </button>
              ))}
            </div>

            {errors.map((error, index) => (
              <div key={index} className="error-box" role="alert">
                <div className="error-box-header">
                  <span className="error-code">{error.code}</span>
                </div>
                <p className="error-message">{error.message}</p>
              </div>
            ))}

            {!loading && days.length === 0 && errors.length === 0 && (
              <div className="empty-state">
                <h3>Nothing recorded yet</h3>
                {topbar.backendStatus?.tracking.state === "unavailable" && (
                  <p>Desktop window tracking is unavailable. Browser captures and watched file changes can still appear here.</p>
                )}
                <p>View tracking status in Settings → Workspace.</p>
              </div>
            )}

            {days.map(([label, items]) => (
              <section key={label} className="activity-day" aria-label={label}>
                <h2 className="activity-day-title">{label}</h2>
                <ol className="activity-list">
                  {items.map((entry) => (
                    <li key={entry.key} className="activity-row">
                      <time className="activity-time" dateTime={entry.at.toISOString()}>
                        {entry.at.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" })}
                      </time>
                      <span className={`activity-kind is-${entry.kind}`}>{KIND_LABEL[entry.kind]}</span>
                      <div className="activity-copy">
                        <strong title={entry.title}>{entry.title}</strong>
                        {entry.detail && <span title={entry.detail}>{entry.detail}</span>}
                        {entry.keywords && <span style={{whiteSpace: "normal"}}>Important words · {entry.keywords}</span>}
                      </div>
                      <span className="activity-duration">{formatDuration(entry.seconds)}</span>
                    </li>
                  ))}
                </ol>
              </section>
            ))}
          </>
        )}
      </main>
    </>
  );
}
