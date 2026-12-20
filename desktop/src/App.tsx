import "./assets/orb/particles.css";
import { GeneratedFilesPage } from "./pages/GeneratedFilesPage";
import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent,
} from "react";
import {
  request,
  ask,
  askGeneral,
  runTools,
  onBackendEvent,
  status,
  type AskTurn,
  type BackendError,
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
import { ActivityPage } from "./pages/ActivityPage";
import { IndexedFilesPage } from "./pages/IndexedFilesPage";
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
import "./App.css";
import "./workspace.css";

// Passages the answer may draw on; five fit the model's context with room for the answer.
const ANSWER_SOURCES = 5;
// The backend uses the last 3 turns of the conversation (rag.MAX_HISTORY_TURNS).
const ASK_HISTORY_TURNS = 3;

/** Earlier answered turns, so a follow-up ("how many goals does he have?") knows who "he" is.
 * A turn not found in the files counts with its general-knowledge answer, if it has one. */
function historyOf(turns: ChatTurn[]): AskTurn[] {
  return turns
    .filter((turn) => turn.state === "done" && turn.answer)
    .slice(-ASK_HISTORY_TURNS)
    .map((turn) => ({
      question: turn.query,
      answer:
        turn.answer?.basis === "none" && turn.general?.answer
          ? turn.general.answer.answer
          : (turn.answer?.answer ?? ""),
    }));
}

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

  // Sync reduced motion setting with body.motion-paused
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
      void saveSettings(nextSettings).catch(e => notify("Settings could not be saved. " + String(e.message || e)));
      if (toastMessage) {
        notify(toastMessage);
      }
    },
    [notify],
  );

  useEffect(() => {
    let cancelled = false;
    void request<{settings: typeof DEFAULT_SETTINGS; initialized: boolean}>("settings.get").then(async result => {
      if (!result.initialized) {
        const legacy = loadSettings();
        await saveSettings(legacy);
        if (!cancelled) setSettings(legacy);
      } else if (!cancelled) setSettings(result.settings);
    }).catch(e => notify("Could not load settings. " + String(e.message || e)));
    return () => { cancelled = true; };
  }, [notify]);

  const handleResetWorkspace = useCallback(() => {
    setSettings({ ...DEFAULT_SETTINGS });
    void saveSettings({...DEFAULT_SETTINGS}).catch(e => notify("Settings reset failed. " + String(e.message || e)));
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
        case "browser.capture": // the count of captured pages in the status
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

  // The composer sticks to the bottom of the window and covers whatever is under it, so
  // scroll to the very end of the page (the composer's own place), not to the last message.
  const scrollToEnd = useCallback(() => {
    window.scrollTo({ top: document.documentElement.scrollHeight });
  }, []);

  const scrollIfNearBottom = useCallback(() => {
    window.requestAnimationFrame(() => {
      const distanceFromBottom =
        document.documentElement.scrollHeight -
        window.scrollY -
        window.innerHeight;
      if (distanceFromBottom < 180) {
        scrollToEnd();
      }
    });
  }, [scrollToEnd]);

  // A new question or the last answer arriving: show the end. (A general-knowledge part added
  // to an older turn does not jump there.)
  const lastTurnState = turns[turns.length - 1]?.state;
  useEffect(() => {
    if (activePage === "chat" && turns.length > 0) {
      window.requestAnimationFrame(scrollToEnd);
    }
  }, [activePage, turns.length, lastTurnState, scrollToEnd]);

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

  async function toolAnswer(id: number, query: string, approved?: string) {
    function update(change: Partial<ChatTurn>) {
      setTurns(prev => prev.map(t => t.id === id ? { ...t, ...change } : t));
    }
    update({state: "loading", approval: undefined});
    try {
      const result = await runTools(query.slice(7).trim(), approved);
      if ("approvalRequired" in result) {
        update({state: "approval", approval: result.approvalRequired.query, provider: result.approvalRequired.provider});
        return;
      }
      const sources = result.sources.map(s => ({
        number: s.number, file_id: s.file ?? 0, chunk_id: s.chunk ?? 0,
        name: s.title ?? s.path ?? (s.file ? "File #" + s.file : s.tool),
        path: s.url ?? s.path ?? "", heading: s.tool, page: null, score: 0,
        text: [s.url, s.text ?? s.content ?? JSON.stringify(s)].filter(Boolean).join(" · "),
      }));
      update({state: "done", answer: {...result, sources, basis: "tools"}});
    } catch (cause) {
      update({state: "error", error: toBackendError(cause)});
    }
  }

  async function submitQuery() {
    const query = inputValue.trim();
    if (!query) {
      return;
    }

    const history = historyOf(turns);
    const turnId = nextTurnIdRef.current++;
    setTurns((previous) => [
      ...previous,
      {
        id: turnId,
        query,
        filesOnly: settings.filesOnly,
        state: "loading",
        answer: null,
        error: null,
        general: null,
      },
    ]);

    setInputValue("");
    if (inputRef.current) {
      inputRef.current.style.height = "auto";
      inputRef.current.focus();
    }

    if (query.startsWith("/tools ")) return toolAnswer(turnId, query);
    try {
      const response = await ask(query, ANSWER_SOURCES, settings.filesOnly, history);
      if (!mountedRef.current) {
        return;
      }
      setTurns((previous) =>
        previous.map((turn) =>
          turn.id === turnId
            ? {
                ...turn,
                state: "done",
                answer: response,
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

  // "Also answer from general knowledge" under an answer: the model's own answer, a separate part.
  async function askGeneralFor(turnId: number) {
    const index = turns.findIndex((turn) => turn.id === turnId);
    const target = turns[index];
    if (!target || target.general?.state === "loading") {
      return;
    }
    const setGeneral = (general: ChatTurn["general"]) =>
      setTurns((previous) =>
        previous.map((turn) => (turn.id === turnId ? { ...turn, general } : turn)),
      );
    setGeneral({ state: "loading", answer: null, error: null });
    try {
      const response = await askGeneral(target.query, historyOf(turns.slice(0, index)));
      if (mountedRef.current) {
        setGeneral({ state: "done", answer: response, error: null });
        scrollIfNearBottom();
      }
    } catch (cause) {
      if (mountedRef.current) {
        setGeneral({ state: "error", answer: null, error: toBackendError(cause) });
      }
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
    inputValue.startsWith("/tools ") ? "Tools · web requires approval" :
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
                  onWebDecision={allow => {
                    if (allow) void toolAnswer(turn.id, turn.query, turn.approval);
                    else setTurns(prev => prev.map(t => t.id === turn.id ? {
                      ...t, state: "error", error: {code: "cancelled", message: "Web search declined."},
                    } : t));
                  }}
                  onStreamStep={scrollIfNearBottom}
                  onAskGeneral={() => void askGeneralFor(turn.id)}
                />
              ))}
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
                  {!inputValue.startsWith("/tools ") && <label
                    className="files-only-toggle"
                    title="On: answers only from your indexed files. Off: when your files do not cover a question, the local model answers from general knowledge."
                  >
                    <span>Only my files</span>
                    <span className="switch">
                      <input
                        type="checkbox"
                        checked={settings.filesOnly}
                        onChange={(event) =>
                          handleUpdateSettings(
                            { ...settings, filesOnly: event.target.checked },
                            event.target.checked
                              ? "Answers only from your files."
                              : "General knowledge allowed when your files do not cover a question.",
                          )
                        }
                      />
                      <span className="switch-track" />
                    </span>
                  </label>}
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

      {activePage === "activity" && (
        <ActivityPage key={`activity-${workspaceResetKey}`} topbar={topbarShared} />
      )}

      {activePage === "indexed-files" && (
        <IndexedFilesPage
          key={`indexed-files-${workspaceResetKey}`}
          topbar={topbarShared}
          fileEventVersion={fileEventVersion}
          onNotify={notify}
        />
      )}

      {activePage === "generated" && <GeneratedFilesPage topbar={topbarShared} />}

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
