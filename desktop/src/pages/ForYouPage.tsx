import { openUrl } from "@tauri-apps/plugin-opener";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  approveWebInsight,
  dismissInsight,
  feedbackInsight,
  getInsightSettings,
  listInsights,
  refreshInsights,
  saveInsightAsNote,
  setInsightSettings,
  type BackendError,
  type InsightFeedbackAction,
  type InsightRecord,
  type InsightSettings,
  type InsightSource,
  type InsightStatus,
} from "../backend";
import { CopyIcon, RefreshIcon, WorkspaceIcon } from "../components/Icons";
import { Topbar, type TopbarSharedProps } from "../components/Topbar";
import { toBackendError } from "../utils";

type FeedFilter = "active" | "saved" | "all";

interface ForYouPageProps {
  topbar: TopbarSharedProps;
  insightsVersion: number;
  onNotify: (message: string) => void;
}

function signalLabel(signal: string): string {
  switch (signal) {
    case "returned":
      return "Where you left off";
    case "long_running":
      return "Ongoing project";
    case "resurface":
      return "Resurfaced";
    case "manual":
      return "On demand";
    default:
      return signal;
  }
}

function formatTimestamp(iso: string): string {
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) {
    return "";
  }
  return parsed.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function isSafeHttpUrl(url: string): boolean {
  try {
    const parsed = new URL(url);
    return parsed.protocol === "http:" || parsed.protocol === "https:";
  } catch {
    return false;
  }
}

export function ForYouPage({
  topbar,
  insightsVersion,
  onNotify,
}: ForYouPageProps) {
  const [insights, setInsights] = useState<InsightRecord[]>([]);
  const [settings, setSettings] = useState<InsightSettings | null>(null);
  const [filter, setFilter] = useState<FeedFilter>("active");
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [settingsBusy, setSettingsBusy] = useState(false);
  const [error, setError] = useState<BackendError | null>(null);
  const [highlightedSource, setHighlightedSource] = useState<string | null>(
    null,
  );

  const loadSerialRef = useRef(0);

  const loadAll = useCallback(async () => {
    const serial = ++loadSerialRef.current;
    setLoading(true);
    setError(null);
    try {
      const statusParam: InsightStatus[] =
        filter === "active"
          ? ["new", "seen", "needs_approval"]
          : filter === "saved"
            ? ["saved"]
            : ["new", "seen", "needs_approval", "saved"];
      const [listRes, setRes] = await Promise.all([
        listInsights({
          status: statusParam,
          limit: 60,
        }),
        getInsightSettings(),
      ]);
      if (serial !== loadSerialRef.current) {
        return;
      }
      setInsights(listRes.insights);
      setSettings(setRes);
    } catch (cause) {
      if (serial === loadSerialRef.current) {
        setError(toBackendError(cause));
      }
    } finally {
      if (serial === loadSerialRef.current) {
        setLoading(false);
      }
    }
  }, [filter]);

  useEffect(() => {
    void loadAll();
  }, [insightsVersion, loadAll]);

  const visibleInsights = useMemo(() => {
    const webEnabled = Boolean(settings?.web);
    return insights.filter(
      (item) => webEnabled || item.status !== "needs_approval",
    );
  }, [insights, settings]);

  async function handleRefresh() {
    if (refreshing) {
      return;
    }
    setRefreshing(true);
    setError(null);
    try {
      const res = await refreshInsights();
      await loadAll();
      if (res.created > 0) {
        onNotify(
          res.status === "needs_approval"
            ? "Web search suggestion is ready for your approval."
            : "Added a new card for your current context.",
        );
      } else if (res.status === "skipped") {
        onNotify("No new card needed right now.");
      } else {
        onNotify("Could not generate a grounded card right now.");
      }
    } catch (cause) {
      setError(toBackendError(cause));
    } finally {
      setRefreshing(false);
    }
  }

  async function handleFeedback(id: number, value: InsightFeedbackAction) {
    if (busyId !== null) {
      return;
    }
    setBusyId(id);
    setError(null);
    try {
      await feedbackInsight(id, value);
      await loadAll();
      if (value === "useful") {
        onNotify("Marked useful — future suggestions will learn from this.");
      } else if (value === "not_useful") {
        onNotify("Card removed — won't show this again.");
      } else if (value === "not_now") {
        onNotify("Hidden for now.");
      } else {
        onNotify("Muted this suggestion type for this context.");
      }
    } catch (cause) {
      setError(toBackendError(cause));
    } finally {
      setBusyId(null);
    }
  }

  async function handleDismiss(id: number) {
    if (busyId !== null) {
      return;
    }
    setBusyId(id);
    setError(null);
    try {
      await dismissInsight(id);
      await loadAll();
      onNotify("Card dismissed.");
    } catch (cause) {
      setError(toBackendError(cause));
    } finally {
      setBusyId(null);
    }
  }

  async function handleSaveNote(id: number) {
    if (busyId !== null) {
      return;
    }
    setBusyId(id);
    setError(null);
    try {
      const res = await saveInsightAsNote(id);
      await loadAll();
      onNotify(`Saved as note: ${res.note.id}`);
    } catch (cause) {
      setError(toBackendError(cause));
    } finally {
      setBusyId(null);
    }
  }

  async function handleApproveWeb(id: number) {
    if (busyId !== null) {
      return;
    }
    setBusyId(id);
    setError(null);
    try {
      await approveWebInsight(id);
      await loadAll();
      onNotify("Web search completed.");
    } catch (cause) {
      setError(toBackendError(cause));
    } finally {
      setBusyId(null);
    }
  }

  async function handleToggleSetting(key: keyof InsightSettings) {
    if (!settings || settingsBusy) {
      return;
    }
    setSettingsBusy(true);
    setError(null);
    try {
      const next = await setInsightSettings({ [key]: !settings[key] });
      setSettings(next);
      await loadAll();
      onNotify("For you settings updated.");
    } catch (cause) {
      setError(toBackendError(cause));
    } finally {
      setSettingsBusy(false);
    }
  }

  function handleJumpToSource(insightId: number, sourceNumber: number) {
    const key = `${insightId}-${sourceNumber}`;
    setHighlightedSource(key);
    const el = document.getElementById(`insight-${insightId}-source-${sourceNumber}`);
    el?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    window.setTimeout(() => {
      setHighlightedSource((current) => (current === key ? null : current));
    }, 1800);
  }

  async function handleOpenUrl(url: string) {
    if (!isSafeHttpUrl(url)) {
      return;
    }
    try {
      if ("__TAURI_INTERNALS__" in window) {
        await openUrl(url);
      } else {
        window.open(url, "_blank", "noopener,noreferrer");
      }
    } catch {
      onNotify("Could not open link.");
    }
  }

  async function handleCopyPath(path: string) {
    try {
      await navigator.clipboard.writeText(path);
      onNotify("Path copied.");
    } catch {
      onNotify("Could not copy path.");
    }
  }

  function renderSourceItem(insightId: number, src: InsightSource) {
    const key = `${insightId}-${src.number}`;
    const isHighlighted = highlightedSource === key;
    const url = src.url && isSafeHttpUrl(src.url) ? src.url : null;
    const path = src.path || null;

    return (
      <li
        key={key}
        id={`insight-${insightId}-source-${src.number}`}
        className={
          isHighlighted ? "foryou-source-item is-highlighted" : "foryou-source-item"
        }
      >
        <span className="foryou-source-num">[{src.number}]</span>
        <div className="foryou-source-copy">
          <span className="foryou-source-title">{src.title}</span>
          {url && (
            <button
              type="button"
              className="foryou-source-link"
              onClick={() => void handleOpenUrl(url)}
            >
              {url}
            </button>
          )}
          {!url && path && (
            <div className="foryou-source-path-row">
              <code className="foryou-source-path">{path}</code>
              <button
                type="button"
                className="icon-button foryou-copy-btn"
                aria-label={`Copy path ${path}`}
                title="Copy path"
                onClick={() => void handleCopyPath(path)}
              >
                <CopyIcon />
              </button>
            </div>
          )}
        </div>
      </li>
    );
  }

  return (
    <>
      <Topbar
        {...topbar}
        pageTitle="For you"
        actions={
          <button
            type="button"
            className="btn-primary"
            disabled={refreshing || loading}
            onClick={() => void handleRefresh()}
          >
            <RefreshIcon />
            <span>{refreshing ? "Refreshing…" : "Refresh"}</span>
          </button>
        }
      />

      <main id="main" className="page-main">
        <div className="foryou-shell">
          <section className="foryou-toolbar" aria-label="For you filters">
            <div className="view-switch" role="tablist" aria-label="Card filter">
              {(
                [
                  ["active", "Active"],
                  ["saved", "Saved"],
                  ["all", "All"],
                ] as [FeedFilter, string][]
              ).map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  role="tab"
                  aria-selected={filter === key}
                  className={filter === key ? "pill is-active" : "pill"}
                  onClick={() => setFilter(key)}
                >
                  {label}
                </button>
              ))}
            </div>
            <span className="foryou-count">
              {visibleInsights.length}{" "}
              {visibleInsights.length === 1 ? "card" : "cards"}
            </span>
          </section>

          {error && (
            <div className="error-box" role="alert">
              <div className="error-box-header">
                <span className="error-code">{error.code}</span>
              </div>
              <p className="error-message">{error.message}</p>
              <div style={{ marginTop: 10 }}>
                <button
                  type="button"
                  className="btn-secondary btn-xs"
                  onClick={() => void loadAll()}
                >
                  Retry
                </button>
              </div>
            </div>
          )}

          {loading && visibleInsights.length === 0 ? (
            <div className="empty-state">
              <WorkspaceIcon name="for-you" />
              <h3>Loading suggestions…</h3>
              <p>Reading cards prepared on this computer.</p>
            </div>
          ) : visibleInsights.length === 0 ? (
            <div className="empty-state">
              <WorkspaceIcon name="for-you" />
              <h3>
                {filter === "saved"
                  ? "No saved cards yet"
                  : "Nothing waiting for you right now"}
              </h3>
              <p>
                {filter === "saved"
                  ? "Cards you save as notes will also stay listed here."
                  : "Cards appear automatically when you return to a project after 5+ days away, sustain work across several days, or when an older file or article matches what you are working on."}
              </p>
              {filter !== "saved" && (
                <button
                  type="button"
                  className="btn-secondary"
                  disabled={refreshing}
                  onClick={() => void handleRefresh()}
                >
                  <RefreshIcon />
                  <span>{refreshing ? "Checking…" : "Check current context"}</span>
                </button>
              )}
            </div>
          ) : (
            <section className="foryou-list" aria-label="Proactive cards">
              {visibleInsights.map((insight) => {
                const isBusy = busyId === insight.id;
                const isApproval = insight.status === "needs_approval";
                const isSaved = insight.status === "saved";

                return (
                  <article
                    key={insight.id}
                    className={
                      isApproval
                        ? "foryou-card is-approval"
                        : "foryou-card"
                    }
                    aria-labelledby={`insight-title-${insight.id}`}
                  >
                    <header className="foryou-card-head">
                      <div className="foryou-card-meta">
                        <span className="badge">{signalLabel(insight.signal)}</span>
                        {insight.contextName && (
                          <span className="badge badge-muted">
                            {insight.contextName}
                          </span>
                        )}
                        {isSaved && (
                          <span className="badge badge-muted">Saved</span>
                        )}
                      </div>
                      <span className="foryou-card-time">
                        {formatTimestamp(insight.createdAt)}
                      </span>
                    </header>

                    <h3
                      id={`insight-title-${insight.id}`}
                      className="foryou-card-title"
                    >
                      {insight.title}
                    </h3>

                    {insight.why && (
                      <p className="foryou-card-why">{insight.why}</p>
                    )}

                    {isApproval ? (
                      <div className="foryou-approval-box">
                        <p className="foryou-approval-prompt">
                          Search the web for:{" "}
                          <strong>{insight.webQuery}</strong> (via{" "}
                          {insight.webProvider || "search provider"})
                        </p>
                        <div className="foryou-card-actions">
                          <button
                            type="button"
                            className="btn-primary btn-xs"
                            disabled={isBusy}
                            onClick={() => void handleApproveWeb(insight.id)}
                          >
                            {isBusy ? "Searching…" : "Search"}
                          </button>
                          <button
                            type="button"
                            className="btn-secondary btn-xs"
                            disabled={isBusy}
                            onClick={() => void handleDismiss(insight.id)}
                          >
                            Dismiss
                          </button>
                        </div>
                      </div>
                    ) : (
                      <>
                        <div className="foryou-card-body">
                          {insight.body.map((sentence, idx) => (
                            <p key={idx} className="foryou-sentence">
                              <span>{sentence.text}</span>
                              {sentence.sources.length > 0 && (
                                <span className="foryou-citations">
                                  {sentence.sources.map((num) => (
                                    <button
                                      key={num}
                                      type="button"
                                      className="foryou-cite-chip"
                                      aria-label={`Jump to source ${num}`}
                                      onClick={() =>
                                        handleJumpToSource(insight.id, num)
                                      }
                                    >
                                      [{num}]
                                    </button>
                                  ))}
                                </span>
                              )}
                            </p>
                          ))}
                        </div>

                        {insight.sources.length > 0 && (
                          <div className="foryou-sources">
                            <span className="foryou-sources-label">Sources</span>
                            <ol className="foryou-sources-list">
                              {insight.sources.map((src) =>
                                renderSourceItem(insight.id, src),
                              )}
                            </ol>
                          </div>
                        )}

                        <footer className="foryou-card-actions">
                          <button
                            type="button"
                            className={
                              insight.feedback === "useful"
                                ? "btn-primary btn-xs"
                                : "btn-secondary btn-xs"
                            }
                            aria-pressed={insight.feedback === "useful"}
                            disabled={isBusy}
                            onClick={() =>
                              void handleFeedback(insight.id, "useful")
                            }
                          >
                            Useful
                          </button>
                          <button
                            type="button"
                            className={
                              insight.feedback === "not_useful"
                                ? "btn-primary btn-xs"
                                : "btn-secondary btn-xs"
                            }
                            aria-pressed={insight.feedback === "not_useful"}
                            disabled={isBusy}
                            onClick={() =>
                              void handleFeedback(insight.id, "not_useful")
                            }
                          >
                            Not useful
                          </button>
                          <button
                            type="button"
                            className="btn-secondary btn-xs"
                            disabled={isBusy}
                            onClick={() =>
                              void handleFeedback(insight.id, "not_now")
                            }
                          >
                            Not now
                          </button>
                          {insight.contextId !== null && (
                            <button
                              type="button"
                              className="btn-secondary btn-xs"
                              disabled={isBusy}
                              onClick={() =>
                                void handleFeedback(insight.id, "mute")
                              }
                            >
                              Mute for this context
                            </button>
                          )}
                          {isSaved && insight.noteId ? (
                            <span className="foryou-saved-note">
                              Saved: {insight.noteId}
                            </span>
                          ) : (
                            <button
                              type="button"
                              className="btn-secondary btn-xs"
                              disabled={isBusy}
                              onClick={() => void handleSaveNote(insight.id)}
                            >
                              Save as note
                            </button>
                          )}
                          <button
                            type="button"
                            className="btn-secondary btn-xs"
                            disabled={isBusy}
                            onClick={() => void handleDismiss(insight.id)}
                          >
                            Dismiss
                          </button>
                        </footer>
                      </>
                    )}
                  </article>
                );
              })}
            </section>
          )}

          <section
            className="settings-card foryou-settings-card"
            aria-label="For you settings"
          >
            <div className="setting-rows">
              <div className="setting-row">
                <div className="setting-copy">
                  <strong>Suggestions on this computer</strong>
                  <span>
                    Prepare proactive cards locally from your segment and
                    context memory; nothing leaves this machine.
                  </span>
                </div>
                <label className="switch">
                  <input
                    type="checkbox"
                    aria-label="Suggestions on this computer"
                    checked={Boolean(settings?.auto)}
                    disabled={!settings || settingsBusy}
                    onChange={() => void handleToggleSetting("auto")}
                  />
                  <span className="switch-track" />
                </label>
              </div>
              <div className="setting-row">
                <div className="setting-copy">
                  <strong>
                    Allow web search suggestions (asks before each search)
                  </strong>
                  <span>
                    Off by default. When enabled and a search provider is
                    configured, web queries always wait for your approval.
                  </span>
                </div>
                <label className="switch">
                  <input
                    type="checkbox"
                    aria-label="Allow web search suggestions (asks before each search)"
                    checked={Boolean(settings?.web)}
                    disabled={!settings || settingsBusy}
                    onChange={() => void handleToggleSetting("web")}
                  />
                  <span className="switch-track" />
                </label>
              </div>
            </div>
          </section>
        </div>
      </main>
    </>
  );
}
