import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent,
} from "react";
import {
  onBackendEvent,
  search,
  status,
  type BackendError,
  type ComponentStatus,
  type Status,
} from "./backend";
import { ChatMessage, type ChatTurn } from "./components/ChatMessage";
import { ContextIcon, SendIcon } from "./components/Icons";
import { ParticleOrb } from "./components/ParticleOrb";
import {
  Topbar,
  type ConnectionState,
  type TopbarSharedProps,
} from "./components/Topbar";
import { WorkspaceMenu } from "./components/WorkspaceMenu";
import { DirectoriesPage } from "./pages/DirectoriesPage";
import { NotesPage } from "./pages/NotesPage";
import { ProfilePage } from "./pages/ProfilePage";
import { RemindersPage } from "./pages/RemindersPage";
import { SettingsPage } from "./pages/SettingsPage";
import { ToolsPage } from "./pages/ToolsPage";
import {
  applyThemeToDocument,
  DEFAULT_SETTINGS,
  loadSettings,
  loadTheme,
  saveSettings,
  STORAGE_KEYS,
  type AppPage,
  type CoreSettings,
  type ThemeMode,
} from "./storage";
import { toBackendError } from "./utils";
import "./assets/orb/particles.css";
import "./App.css";
import "./workspace.css";

const SEARCH_RESULT_LIMIT = 3;

function App() {
  const [activePage, setActivePage] = useState<AppPage>("chat");
  const [theme, setTheme] = useState<ThemeMode>(() => loadTheme());
  const [settings, setSettings] = useState<CoreSettings>(() => loadSettings());
  const [workspaceResetKey, setWorkspaceResetKey] = useState(0);

  const [connectionState, setConnectionState] =
    useState<ConnectionState>("connecting");
  const [backendStatus, setBackendStatus] = useState<Status | null>(null);
  const [statusLoading, setStatusLoading] = useState(false);
  const [statusError, setStatusError] = useState<BackendError | null>(null);
  const [fileEventVersion, setFileEventVersion] = useState(0);

  const [menuOpen, setMenuOpen] = useState(false);
  const [inputValue, setInputValue] = useState("");
  const [turns, setTurns] = useState<ChatTurn[]>([]);

  const [noticeText, setNoticeText] = useState("");
  const [noticeVisible, setNoticeVisible] = useState(false);

  const menuToggleRef = useRef<HTMLButtonElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const conversationEndRef = useRef<HTMLDivElement>(null);
  const noticeTimerRef = useRef<number | null>(null);
  const nextTurnIdRef = useRef(1);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (noticeTimerRef.current !== null) {
        window.clearTimeout(noticeTimerRef.current);
      }
    };
  }, []);

  const notify = useCallback((message: string) => {
    setNoticeText(message);
    setNoticeVisible(true);
    if (noticeTimerRef.current !== null) {
      window.clearTimeout(noticeTimerRef.current);
    }
    noticeTimerRef.current = window.setTimeout(() => {
      setNoticeVisible(false);
      noticeTimerRef.current = null;
    }, 2600);
  }, []);

  // Apply theme & sync across windows if storage changes
  useEffect(() => {
    applyThemeToDocument(theme, false);
  }, [theme]);

  useEffect(() => {
    function handleStorage(event: StorageEvent) {
      if (event.key === STORAGE_KEYS.theme) {
        setTheme(event.newValue === "dark" ? "dark" : "light");
      }
    }
    window.addEventListener("storage", handleStorage);
    return () => window.removeEventListener("storage", handleStorage);
  }, []);

  // Sync reduced motion setting with body.motion-paused (used by orb particles.css & App.css)
  useEffect(() => {
    document.body.classList.toggle("motion-paused", settings.reducedMotion);
  }, [settings.reducedMotion]);

  const handleChangeTheme = useCallback(
    (nextTheme: ThemeMode) => {
      setTheme(nextTheme);
      applyThemeToDocument(nextTheme, true);
      notify(
        nextTheme === "dark" ? "Dark theme enabled." : "Light theme enabled.",
      );
    },
    [notify],
  );

  const handleUpdateSettings = useCallback(
    (nextSettings: CoreSettings, toastMessage?: string) => {
      setSettings(nextSettings);
      saveSettings(nextSettings);
      if (toastMessage) {
        notify(toastMessage);
      }
    },
    [notify],
  );

  const handleResetWorkspace = useCallback(() => {
    setSettings({ ...DEFAULT_SETTINGS });
    setTheme("light");
    applyThemeToDocument("light", true);
    setWorkspaceResetKey((key) => key + 1);
    notify("Workspace reset to defaults.");
  }, [notify]);

  const refreshStatus = useCallback(async () => {
    setStatusLoading(true);
    try {
      const nextStatus = await status();
      if (!mountedRef.current) {
        return;
      }
      setBackendStatus(nextStatus);
      setStatusError(null);
      setConnectionState("connected");
    } catch (cause) {
      if (!mountedRef.current) {
        return;
      }
      setStatusError(toBackendError(cause));
      setConnectionState("disconnected");
    } finally {
      if (mountedRef.current) {
        setStatusLoading(false);
      }
    }
  }, []);

  // Call status() on start and subscribe to live backend events
  useEffect(() => {
    void refreshStatus();

    let disposed = false;
    let unlisten: (() => void) | null = null;

    onBackendEvent((message) => {
      if (disposed || !mountedRef.current) {
        return;
      }
      switch (message.event) {
        case "ready":
          void refreshStatus();
          break;
        case "file.event":
          setFileEventVersion((version) => version + 1);
          void refreshStatus();
          break;
        case "fatal":
          setStatusError({ code: "fatal", message: message.data.message });
          setConnectionState("disconnected");
          break;
        case "backend.exited":
          setStatusError({
            code: "backend_exited",
            message: "The Python backend is not running.",
          });
          setConnectionState("disconnected");
          break;
        default:
          break;
      }
    })
      .then((stop) => {
        if (disposed) {
          stop();
        } else {
          unlisten = stop;
        }
      })
      .catch(() => {
        // Outside Tauri runtime, event listener is unavailable; status() handles connection state.
      });

    return () => {
      disposed = true;
      if (unlisten) {
        unlisten();
      }
    };
  }, [refreshStatus]);

  const scrollIfNearBottom = useCallback(() => {
    window.requestAnimationFrame(() => {
      const distanceFromBottom =
        document.documentElement.scrollHeight -
        window.scrollY -
        window.innerHeight;
      if (distanceFromBottom < 180) {
        conversationEndRef.current?.scrollIntoView({ block: "nearest" });
      }
    });
  }, []);

  useEffect(() => {
    if (activePage === "chat" && turns.length > 0) {
      conversationEndRef.current?.scrollIntoView({ block: "nearest" });
    }
  }, [activePage, turns]);

  const handleTrackingUpdated = useCallback(
    (updated: { tracking: ComponentStatus; media: ComponentStatus }) => {
      setBackendStatus((previous) =>
        previous
          ? {
              ...previous,
              tracking: updated.tracking,
              media: updated.media,
            }
          : previous,
      );
    },
    [],
  );

  function handleMenuClose() {
    setMenuOpen(false);
    menuToggleRef.current?.focus();
  }

  function handleSelectPage(page: AppPage) {
    setActivePage(page);
    window.scrollTo({ top: 0 });
  }

  function handleGoHome() {
    if (activePage !== "chat") {
      setActivePage("chat");
      window.scrollTo({ top: 0 });
      window.setTimeout(() => inputRef.current?.focus(), 0);
      return;
    }
    setTurns([]);
    inputRef.current?.focus();
  }

  function resizeTextarea(element: HTMLTextAreaElement) {
    element.style.height = "auto";
    element.style.height = `${Math.min(element.scrollHeight, 160)}px`;
  }

  function handleAskCoreWithDraft(draftText: string) {
    const nextValue = `${draftText}\n\n`;
    setInputValue(nextValue);
    setActivePage("chat");
    window.scrollTo({ top: 0 });
    window.setTimeout(() => {
      const textarea = inputRef.current;
      if (textarea) {
        resizeTextarea(textarea);
        textarea.scrollTop = textarea.scrollHeight;
        textarea.focus();
        textarea.setSelectionRange(nextValue.length, nextValue.length);
      }
    }, 0);
    notify("Note pasted into chat — add your question.");
  }

  function handleInputChange(element: HTMLTextAreaElement) {
    setInputValue(element.value);
    resizeTextarea(element);
  }

  async function submitQuery() {
    const query = inputValue.trim();
    if (!query) {
      return;
    }

    const turnId = nextTurnIdRef.current++;
    setTurns((previous) => [
      ...previous,
      {
        id: turnId,
        query,
        state: "loading",
        results: [],
        warnings: [],
        error: null,
      },
    ]);

    setInputValue("");
    if (inputRef.current) {
      inputRef.current.style.height = "auto";
      inputRef.current.focus();
    }

    try {
      const response = await search(query, SEARCH_RESULT_LIMIT);
      if (!mountedRef.current) {
        return;
      }
      setTurns((previous) =>
        previous.map((turn) =>
          turn.id === turnId
            ? {
                ...turn,
                state: "done",
                results: response.results,
                warnings: response.warnings ?? [],
                error: null,
              }
            : turn,
        ),
      );
    } catch (cause) {
      if (!mountedRef.current) {
        return;
      }
      const failure = toBackendError(cause);
      setTurns((previous) =>
        previous.map((turn) =>
          turn.id === turnId
            ? {
                ...turn,
                state: "error",
                error: failure,
              }
            : turn,
        ),
      );
    }
  }

  function handleFormSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void submitQuery();
  }

  function handleKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.nativeEvent.isComposing) {
      return;
    }
    const isCmdEnterMode = settings.sendKey === "cmd-enter";
    const shouldSubmit = isCmdEnterMode
      ? event.key === "Enter" && (event.metaKey || event.ctrlKey)
      : event.key === "Enter" && !event.shiftKey;

    if (shouldSubmit) {
      event.preventDefault();
      if (inputValue.trim()) {
        void submitQuery();
      }
    }
  }

  const hasMessages = turns.length > 0;
  const canSend = inputValue.trim().length > 0;

  const composerContextText =
    connectionState === "connected"
      ? "Your workspace, connected."
      : connectionState === "connecting"
        ? "Connecting to your workspace…"
        : "Your workspace is offline.";

  const topbarShared: TopbarSharedProps = {
    menuOpen,
    menuToggleRef,
    connectionState,
    backendStatus,
    statusLoading,
    statusError,
    onToggleMenu: () => setMenuOpen((wasOpen) => !wasOpen),
    onGoHome: handleGoHome,
    onRefreshStatus: refreshStatus,
  };

  return (
    <div
      className={
        activePage === "chat" && hasMessages
          ? "app-shell has-messages"
          : "app-shell"
      }
    >
      <a
        className="skip-link"
        href={activePage === "chat" ? "#chat-input" : "#main"}
      >
        {activePage === "chat" ? "Skip to chat" : "Skip to content"}
      </a>

      {activePage === "chat" && (
        <>
          <Topbar {...topbarShared} />
          <main id="main" className="chat-main">
            <section
              className="welcome"
              aria-label="Start a conversation"
              hidden={hasMessages}
            >
              <ParticleOrb />
              <h1>
                Your second brain is working. <span>Ask anything</span>
              </h1>
            </section>

            <section
              className="conversation"
              aria-label="Conversation"
              aria-live="polite"
              hidden={!hasMessages}
            >
              {turns.map((turn) => (
                <ChatMessage
                  key={turn.id}
                  turn={turn}
                  onStreamStep={scrollIfNearBottom}
                />
              ))}
              <div ref={conversationEndRef} />
            </section>

            <div className="composer-area">
              <form
                id="chat-form"
                className="composer"
                onSubmit={handleFormSubmit}
              >
                <label className="sr-only" htmlFor="chat-input">
                  Message Core
                </label>
                <textarea
                  ref={inputRef}
                  id="chat-input"
                  name="message"
                  placeholder="Ask your second brain…"
                  rows={1}
                  maxLength={4000}
                  value={inputValue}
                  onChange={(event) => handleInputChange(event.currentTarget)}
                  onKeyDown={handleKeyDown}
                />
                <div className="composer-toolbar">
                  <span
                    className={
                      connectionState === "disconnected"
                        ? "composer-context offline"
                        : "composer-context"
                    }
                  >
                    <ContextIcon />
                    {composerContextText}
                  </span>
                  <button
                    type="submit"
                    id="send-button"
                    className="send-button"
                    aria-label="Send message"
                    disabled={!canSend}
                  >
                    <SendIcon />
                  </button>
                </div>
              </form>
              <div className="composer-footer">
                <span className="keyboard-hint">
                  {settings.sendKey === "cmd-enter"
                    ? "⌘ + Enter to send"
                    : "Enter to send"}{" "}
                  <span aria-hidden="true">↵</span>
                </span>
              </div>
            </div>
          </main>
        </>
      )}

      {activePage === "directories" && (
        <DirectoriesPage
          key={`directories-${workspaceResetKey}`}
          topbar={topbarShared}
          fileEventVersion={fileEventVersion}
        />
      )}

      {activePage === "notes" && (
        <NotesPage
          key={`notes-${workspaceResetKey}`}
          topbar={topbarShared}
          onNotify={notify}
          onAskCoreWithDraft={handleAskCoreWithDraft}
        />
      )}

      {activePage === "reminders" && (
        <RemindersPage
          key={`reminders-${workspaceResetKey}`}
          topbar={topbarShared}
          onNotify={notify}
        />
      )}

      {activePage === "tools" && (
        <ToolsPage
          key={`tools-${workspaceResetKey}`}
          topbar={topbarShared}
          onTrackingUpdated={handleTrackingUpdated}
          onNotify={notify}
        />
      )}

      {activePage === "settings" && (
        <SettingsPage
          key={`settings-${workspaceResetKey}`}
          topbar={topbarShared}
          settings={settings}
          onUpdateSettings={handleUpdateSettings}
          onResetWorkspace={handleResetWorkspace}
          onNotify={notify}
        />
      )}

      {activePage === "profile" && (
        <ProfilePage
          key={`profile-${workspaceResetKey}`}
          topbar={topbarShared}
          onNotify={notify}
        />
      )}

      <WorkspaceMenu
        open={menuOpen}
        activePage={activePage}
        theme={theme}
        backendStatus={backendStatus}
        onClose={handleMenuClose}
        onSelectPage={handleSelectPage}
        onChangeTheme={handleChangeTheme}
      />

      <div
        id="notice"
        className={noticeVisible ? "notice visible" : "notice"}
        role="status"
        aria-live="polite"
      >
        {noticeText}
      </div>
    </div>
  );
}

export default App;
