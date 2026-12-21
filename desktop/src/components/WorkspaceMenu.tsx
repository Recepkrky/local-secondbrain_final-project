import { Fragment, useEffect, useRef } from "react";
import type { Status } from "../backend";
import type { AppPage, ThemeMode } from "../storage";
import {
  CloseIcon,
  MoonIcon,
  SunIcon,
  WorkspaceIcon,
  type MenuIconName,
} from "./Icons";

interface MenuEntry {
  page: Exclude<AppPage, "chat">;
  label: string;
  icon: MenuIconName;
}

const MENU_ENTRIES: MenuEntry[] = [
  { page: "activity", label: "Activity", icon: "activity" },
  { page: "file-graph", label: "Files", icon: "folders" },
  { page: "indexed-files", label: "Indexed files", icon: "folders" },
  { page: "for-you", label: "For you", icon: "for-you" },
  { page: "notes", label: "Notes", icon: "notes" },
  { page: "reminders", label: "Reminders", icon: "reminders" },
  { page: "tools", label: "Plugins / tools", icon: "tools" },
  { page: "settings", label: "Settings", icon: "settings" },
  { page: "profile", label: "Profile", icon: "profile" },
];

interface WorkspaceMenuProps {
  open: boolean;
  activePage: AppPage;
  theme: ThemeMode;
  backendStatus: Status | null;
  onClose: () => void;
  onSelectPage: (page: AppPage) => void;
  onChangeTheme: (theme: ThemeMode) => void;
}

export function WorkspaceMenu({
  open,
  activePage,
  theme,
  backendStatus,
  onClose,
  onSelectPage,
  onChangeTheme,
}: WorkspaceMenuProps) {
  const dialogRef = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) {
      return;
    }
    if (open) {
      if (!dialog.open) {
        dialog.showModal();
      }
    } else if (dialog.open) {
      dialog.close();
    }
  }, [open]);

  function handleDialogClick(event: React.MouseEvent<HTMLDialogElement>) {
    const dialog = dialogRef.current;
    if (!dialog || event.target !== dialog) {
      return;
    }
    const rect = dialog.getBoundingClientRect();
    if (
      event.clientX < rect.left ||
      event.clientX > rect.right ||
      event.clientY < rect.top ||
      event.clientY > rect.bottom
    ) {
      onClose();
    }
  }

  function handleDialogClose() {
    if (open) {
      onClose();
    }
  }

  const indexedCount = backendStatus?.files?.indexed ?? 0;

  return (
    <dialog
      ref={dialogRef}
      id="workspace-menu"
      aria-labelledby="menu-title"
      onClick={handleDialogClick}
      onClose={handleDialogClose}
    >
      <aside className="glass-panel" aria-label="Workspace menu">
        <div className="panel-heading">
          <h2 id="menu-title">Your workspace</h2>
          <button
            type="button"
            id="menu-close"
            className="icon-button"
            aria-label="Close workspace menu"
            onClick={onClose}
          >
            <CloseIcon />
          </button>
        </div>

        <nav aria-label="Workspace">
          <div id="menu-items">
            {MENU_ENTRIES.map((entry, index) => {
              const isActive = activePage === entry.page;
              return (
                <Fragment key={entry.page}>
                  {index === 4 && <div className="menu-separator" />}
                  <button
                    type="button"
                    className={isActive ? "menu-item is-active" : "menu-item"}
                    aria-current={isActive ? "page" : undefined}
                    onClick={() => {
                      onSelectPage(entry.page);
                      onClose();
                    }}
                  >
                    <WorkspaceIcon name={entry.icon} />
                    <span>{entry.label}</span>
                  </button>
                </Fragment>
              );
            })}
          </div>
        </nav>

        <div className="theme-block">
          <span className="theme-block-label">Theme</span>
          <div className="theme-switch" role="group" aria-label="Color theme">
            <button
              type="button"
              className={theme === "light" ? "theme-opt is-active" : "theme-opt"}
              aria-pressed={theme === "light"}
              onClick={() => onChangeTheme("light")}
            >
              <SunIcon />
              <span>Light</span>
            </button>
            <button
              type="button"
              className={theme === "dark" ? "theme-opt is-active" : "theme-opt"}
              aria-pressed={theme === "dark"}
              onClick={() => onChangeTheme("dark")}
            >
              <MoonIcon />
              <span>Dark</span>
            </button>
          </div>
        </div>

        <div className="panel-footer">
          <span className="panel-mark">Core</span>
          <p>
            A little space for everything
            <br />
            on your mind.
          </p>
          <small>
            {backendStatus
              ? `${indexedCount} ${indexedCount === 1 ? "file" : "files"} indexed locally.`
              : "Local-first workspace."}
          </small>
        </div>
      </aside>
    </dialog>
  );
}
