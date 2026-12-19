import type { ReactNode, RefObject } from "react";
import type { BackendError, Status } from "../backend";
import { BackArrowIcon, MenuIcon } from "./Icons";

export type ConnectionState = "connecting" | "connected" | "disconnected";

export interface TopbarSharedProps {
  menuOpen: boolean;
  menuToggleRef: RefObject<HTMLButtonElement | null>;
  connectionState: ConnectionState;
  backendStatus: Status | null;
  statusLoading: boolean;
  statusError: BackendError | null;
  onToggleMenu: () => void;
  onGoHome: () => void;
  onRefreshStatus: () => Promise<void>;
}

interface TopbarProps extends TopbarSharedProps {
  pageTitle?: string;
  actions?: ReactNode;
}

export function Topbar({
  menuOpen,
  menuToggleRef,
  connectionState,
  backendStatus,
  statusLoading,
  statusError,
  onToggleMenu,
  onGoHome,
  onRefreshStatus,
  pageTitle,
  actions,
}: TopbarProps) {
  const connectionLabel =
    connectionState === "connected"
      ? "Connected"
      : connectionState === "connecting"
        ? "Connecting…"
        : "Disconnected";

  const connectionTitle =
    connectionState === "connected"
      ? backendStatus
        ? `Connected — ${backendStatus.files.indexed ?? 0} indexed files, ${backendStatus.chunks} chunks. Click to refresh.`
        : "Connected. Click to refresh."
      : connectionState === "connecting"
        ? "Connecting to local backend…"
        : statusError
          ? `${statusError.code}: ${statusError.message}. Click to retry.`
          : "Backend disconnected. Click to retry.";

  return (
    <header className="topbar">
      <div className="brand-group">
        <button
          ref={menuToggleRef}
          type="button"
          className="icon-button menu-toggle"
          id="menu-toggle"
          aria-label="Open workspace menu"
          aria-controls="workspace-menu"
          aria-expanded={menuOpen}
          onClick={onToggleMenu}
        >
          <MenuIcon />
        </button>
        <button
          type="button"
          className="wordmark"
          aria-label="Core home"
          onClick={onGoHome}
        >
          Core
        </button>
        {pageTitle && (
          <div className="topbar-context">
            <span className="topbar-divider" aria-hidden="true" />
            <h1 className="topbar-title">{pageTitle}</h1>
          </div>
        )}
      </div>

      <div className="topbar-actions">
        {pageTitle && (
          <button type="button" className="back-link" onClick={onGoHome}>
            <BackArrowIcon />
            <span>Back to chat</span>
          </button>
        )}
        {actions}
        <button
          type="button"
          className={`connection-indicator ${connectionState}`}
          title={connectionTitle}
          aria-label={`Backend status: ${connectionLabel}`}
          disabled={statusLoading}
          onClick={() => void onRefreshStatus()}
        >
          <span className="connection-dot" aria-hidden="true" />
          <span>{connectionLabel}</span>
        </button>
      </div>
    </header>
  );
}
