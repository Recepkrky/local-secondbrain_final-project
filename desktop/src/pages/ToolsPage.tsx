import { useEffect, useState } from "react";
import {
  pauseTracking,
  resumeTracking,
  type BackendError,
  type ComponentStatus,
} from "../backend";
import { RefreshIcon } from "../components/Icons";
import { Topbar, type TopbarSharedProps } from "../components/Topbar";
import { statusPillTone, toBackendError } from "../utils";

interface ToolsPageProps {
  topbar: TopbarSharedProps;
  onTrackingUpdated: (updated: {
    tracking: ComponentStatus;
    media: ComponentStatus;
  }) => void;
  onNotify: (message: string) => void;
}

function ComponentStatusCard({
  title,
  componentKey,
  description,
  component,
  showFolder = false,
}: {
  title: string;
  componentKey: string;
  description: string;
  component: ComponentStatus;
  showFolder?: boolean;
}) {
  return (
    <article className="tool-card">
      <div className="tool-card-head">
        <div>
          <h2 className="tool-card-title">{title}</h2>
          <p className="tool-card-key">{componentKey}</p>
        </div>
        <span className={`status-pill ${statusPillTone(component.state)}`}>
          {component.state}
        </span>
      </div>
      <p className="tool-card-detail">{description}</p>
      {showFolder && component.folder && (
        <div className="folder-box" title={component.folder}>
          {component.folder}
        </div>
      )}
      {component.reason && (
        <p className="tool-card-detail">{component.reason}</p>
      )}
      {component.error && (
        <p className="tool-card-detail is-error">{component.error}</p>
      )}
      {component.warnings &&
        component.warnings.length > 0 &&
        component.warnings.map((warning, index) => (
          <p key={index} className="tool-card-warning">
            {warning}
          </p>
        ))}
    </article>
  );
}

export function ToolsPage({
  topbar,
  onTrackingUpdated,
  onNotify,
}: ToolsPageProps) {
  const [toggling, setToggling] = useState(false);
  const [toggleError, setToggleError] = useState<BackendError | null>(null);

  const { backendStatus, statusLoading, statusError, onRefreshStatus } = topbar;

  useEffect(() => {
    void onRefreshStatus();
  }, [onRefreshStatus]);

  const isRunning =
    backendStatus?.tracking.state === "running" ||
    backendStatus?.media.state === "running";
  const isPaused =
    backendStatus?.tracking.state === "paused" ||
    backendStatus?.media.state === "paused";
  const canToggle = isRunning || isPaused;
  const shouldResume = isPaused && !isRunning;

  async function handleToggleTracking() {
    if (!backendStatus || toggling) {
      return;
    }
    setToggling(true);
    setToggleError(null);
    try {
      const updated = shouldResume
        ? await resumeTracking()
        : await pauseTracking();
      onTrackingUpdated(updated);
      onNotify(shouldResume ? "Tracking resumed." : "Tracking paused.");
    } catch (cause) {
      setToggleError(toBackendError(cause));
    } finally {
      setToggling(false);
    }
  }

  return (
    <>
      <Topbar
        {...topbar}
        pageTitle="Plugins / tools"
        actions={
          <button
            type="button"
            className="btn-secondary"
            disabled={statusLoading}
            onClick={() => void onRefreshStatus()}
          >
            <RefreshIcon />
            <span>{statusLoading ? "Refreshing…" : "Refresh"}</span>
          </button>
        }
      />

      <main id="main" className="page-main">
        {statusError && (
          <div className="error-box" role="alert">
            <div className="error-box-header">
              <span className="error-code">{statusError.code}</span>
            </div>
            <p className="error-message">{statusError.message}</p>
            <div style={{ marginTop: 10 }}>
              <button
                type="button"
                className="btn-secondary btn-xs"
                onClick={() => void onRefreshStatus()}
              >
                Retry
              </button>
            </div>
          </div>
        )}

        {statusLoading && !backendStatus && !statusError && (
          <p className="result-count">Loading component status…</p>
        )}

        {backendStatus && (
          <>
            <section className="tools-grid" aria-label="Backend components">
              <ComponentStatusCard
                title="File watcher"
                componentKey="watching"
                description="Monitors your watched folder and keeps local search chunks up to date."
                component={backendStatus.watching}
                showFolder
              />
              <ComponentStatusCard
                title="Activity tracking"
                componentKey="tracking"
                description="Records active and idle desktop focus spans across windows and documents."
                component={backendStatus.tracking}
              />
              <ComponentStatusCard
                title="Media tracking"
                componentKey="media"
                description="Tracks local playback sessions announced by Spotify and Music."
                component={backendStatus.media}
              />
              {backendStatus.browser && (
                <ComponentStatusCard
                  title="Browser extension"
                  componentKey="browser"
                  description={`Receives pages and videos from the Chrome extension on 127.0.0.1:${backendStatus.browser.port ?? 8000}.`}
                  component={backendStatus.browser}
                />
              )}
            </section>

            <section className="settings-card" aria-label="Tracking controls">
              <div className="setting-rows">
                <div className="setting-row">
                  <div className="setting-copy">
                    <strong>Activity &amp; media tracking</strong>
                    <span>
                      {canToggle
                        ? shouldResume
                          ? "Tracking is currently paused. Resume to continue recording focus and media spans."
                          : "Pause window focus and media tracking temporarily without stopping file indexing."
                        : "Activity and media tracking are currently unavailable or turned off."}
                    </span>
                  </div>
                  <div className="setting-control">
                    <button
                      type="button"
                      className="btn-primary"
                      disabled={!canToggle || toggling}
                      onClick={() => void handleToggleTracking()}
                    >
                      {toggling
                        ? shouldResume
                          ? "Resuming…"
                          : "Pausing…"
                        : shouldResume
                          ? "Resume tracking"
                          : "Pause tracking"}
                    </button>
                  </div>
                </div>
              </div>
            </section>

            {toggleError && (
              <div className="error-box" role="alert">
                <div className="error-box-header">
                  <span className="error-code">{toggleError.code}</span>
                </div>
                <p className="error-message">{toggleError.message}</p>
              </div>
            )}
          </>
        )}
      </main>
    </>
  );
}
