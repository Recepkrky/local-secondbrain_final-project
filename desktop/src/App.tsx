import {
  lazy,
  Suspense,
  useCallback,
  useEffect,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent,
} from "react";
import {
  ask,
  completeReminder,
  listOverdueReminders,
  runTools,
  onBackendEvent,
  request,
  status,
  updateReminder,
  type BackendError,
  type ReminderRecord,
  type Status,
} from "./backend";
import { ChatMessage, type ChatTurn } from "./components/ChatMessage";
import { CloseIcon, ContextIcon, SendIcon } from "./components/Icons";
import { ParticleOrb } from "./components/ParticleOrb";
import {
  Topbar,
  type ConnectionState,
  type TopbarSharedProps,
} from "./components/Topbar";
import { WorkspaceMenu } from "./components/WorkspaceMenu";
import { ActivityPage } from "./pages/ActivityPage";
import { ForYouPage } from "./pages/ForYouPage";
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

const FILE_EVENT_COALESCE_MS = 2000;

// Passages the answer may draw on; five fit the model's context with room for the answer.
const ANSWER_SOURCES = 5;
const FilesPage = lazy(() => import("./pages/FilesPage").then(m => ({default: m.FilesPage})));

type SavedChat = { id: number; title: string };

function App() {
  const [thinking, setThinking] = useState(false);
  const [activePage, setActivePage] = useState<AppPage>("chat");
  const [theme, setTheme] = useState<ThemeMode>(() => loadTheme());
  const [settings, setSettings] = useState<CoreSettings>(() => loadSettings());
  const [workspaceResetKey, setWorkspaceResetKey] = useState(0);

  const [connectionState, setConnectionState] =
    useState<ConnectionState>("connecting");
  const [backendStatus, setBackendStatus] = useState<Status | null>(null);
  const [statusLoading, setStatusLoading] = useState(false);
  const [statusError, setStatusError] = useState<BackendError | null>(null);
  const [initialFile, setInitialFile] = useState<{id: number; path: string}>();
  const [fileEventVersion, setFileEventVersion] = useState(0);
  const [remindersVersion, setRemindersVersion] = useState(0);
  const [insightsVersion, setInsightsVersion] = useState(0);
  const [dueAlerts, setDueAlerts] = useState<
    Array<{ reminder: ReminderRecord; missed: boolean }>
  >([]);
  const [dueBusyId, setDueBusyId] = useState<number | null>(null);

  const [menuOpen, setMenuOpen] = useState(false);
  const [inputValue, setInputValue] = useState("");
  const [turns, setTurns] = useState<ChatTurn[]>([]);

  const [noticeText, setNoticeText] = useState("");
  const [noticeVisible, setNoticeVisible] = useState(false);

  const menuToggleRef = useRef<HTMLButtonElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const noticeTimerRef = useRef<number | null>(null);
  // While a folder is indexed, file events come every second or so: the pages that list
  // files and the status refresh at most once per FILE_EVENT_COALESCE_MS, not per file.
  const fileEventTimerRef = useRef<number | null>(null);
  const [chatId, setChatId] = useState<number | null>(null);
  const [chats, setChats] = useState<SavedChat[]>([]);
  const [editing, setEditing] = useState<SavedChat | null>(null);
  const [older, setOlder] = useState(false);
  const [pending, setPending] = useState(false);
  const [compacting, setCompacting] = useState<number | null>(null);
  const busy = pending || turns.some(t => t.state === "loading");
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (noticeTimerRef.current !== null) {
        window.clearTimeout(noticeTimerRef.current);
      }
      if (fileEventTimerRef.current !== null) {
        window.clearTimeout(fileEventTimerRef.current);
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

  // The backend keeps the settings (settings.json). Once per connection: take its copy, or give it
  // this window's settings the first time (from before settings were kept by the backend).
  const settingsSyncedRef = useRef(false);
  useEffect(() => {
    if (connectionState !== "connected" || settingsSyncedRef.current) return;
    settingsSyncedRef.current = true;
    void request<{ settings: CoreSettings; initialized: boolean }>("settings.get")
      .then(async (result) => {
        if (!result.initialized) {
          await saveSettings(loadSettings());
        } else if (mountedRef.current) {
          setSettings(result.settings);
          try {
            localStorage.setItem(STORAGE_KEYS.settings, JSON.stringify(result.settings));
          } catch {
            // ignore
          }
        }
      })
      .catch((cause) => notify(`Could not load settings. ${toBackendError(cause).message}`));
  }, [connectionState, notify]);

  const handleUpdateSettings = useCallback(
    (nextSettings: CoreSettings, toastMessage?: string) => {
      setSettings(nextSettings);
      void saveSettings(nextSettings).catch((cause) =>
        notify(`Settings could not be saved. ${toBackendError(cause).message}`),
      );
      if (toastMessage) {
        notify(toastMessage);
      }
    },
    [notify],
  );

  const handleResetWorkspace = useCallback(() => {
    setSettings({ ...DEFAULT_SETTINGS });
    void saveSettings({ ...DEFAULT_SETTINGS }).catch((cause) =>
      notify(`Settings reset failed. ${toBackendError(cause).message}`),
    );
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
        case "chat.compacting":
          setCompacting(message.data.active ? message.data.messageId : null);
          break;
        case "ready":
          void refreshStatus();
          break;
        case "file.event":
        case "file.queued":
          if (fileEventTimerRef.current === null) {
            fileEventTimerRef.current = window.setTimeout(() => {
              fileEventTimerRef.current = null;
              if (!mountedRef.current) return;
              setFileEventVersion((version) => version + 1);
              void refreshStatus();
            }, FILE_EVENT_COALESCE_MS);
          }
          break;
        case "browser.capture": // the count of captured pages in the status
          void refreshStatus();
          break;
        case "reminders.updated":
          setRemindersVersion((version) => version + 1);
          break;
        case "insights.updated":
          setInsightsVersion((version) => version + 1);
          break;
        case "reminders.due": {
          const incoming = message.data.reminders ?? [];
          const missed = Boolean(message.data.missed);
          if (incoming.length > 0) {
            setDueAlerts((prev) => {
              const map = new Map(prev.map((item) => [item.reminder.id, item]));
              for (const reminder of incoming) {
                map.set(reminder.id, { reminder, missed });
              }
              return Array.from(map.values());
            });
            setRemindersVersion((version) => version + 1);
          }
          break;
        }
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

  const lastTurnState = turns[turns.length - 1]?.state;
  const lastTurnId = turns[turns.length - 1]?.id;
  useEffect(() => {
    if (activePage === "chat" && lastTurnId !== undefined) {
      window.requestAnimationFrame(scrollToEnd);
    }
  }, [activePage, lastTurnId, lastTurnState, scrollToEnd]);

  function handleMenuClose() {
    setMenuOpen(false);
    menuToggleRef.current?.focus();
  }

  function handleSelectPage(page: AppPage) {
    setInitialFile(undefined);
    setActivePage(page);
    window.scrollTo({ top: 0 });
  }

  const refreshChats = useCallback(() => {
    request<SavedChat[]>("chats.list").then(setChats).catch(e => notify(toBackendError(e).message));
  }, [notify]);

  useEffect(() => {
    if (menuOpen && connectionState === "connected") refreshChats();
  }, [menuOpen, connectionState, refreshChats]);

  async function openChat(id: number | null, earlier = false) {
    if (busy) return;
    setPending(true);
    try {
      const page = id === null ? {turns: [], more: false} :
        await request<{turns: ChatTurn[]; more: boolean}>("chats.page", {id, before: earlier ? turns[0]?.id : undefined});
      setOlder(page.more);
      setChatId(id);
      setTurns(prev => earlier ? [...page.turns, ...prev] : page.turns);
      if (!earlier) {
        setInputValue("");
        setActivePage("chat");
        setMenuOpen(false);
        setEditing(null);
        window.requestAnimationFrame(() => {
          inputRef.current?.focus();
          window.scrollTo(0, document.body.scrollHeight);
        });
      }
    } catch (e) {
      notify(toBackendError(e).message);
    } finally { setPending(false); }
  }

  async function renameChat() {
    if (!editing?.title.trim()) return;
    try {
      setChats(await request<SavedChat[]>("chats.rename", {...editing}));
      setEditing(null);
    } catch (e) { notify(toBackendError(e).message); }
  }

  function handleGoHome() {
    if (activePage !== "chat") {
      setActivePage("chat");
      window.scrollTo({ top: 0 });
      window.setTimeout(() => inputRef.current?.focus(), 0);
      return;
    }
    void openChat(null);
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
      const result = await runTools(query.slice(7).trim(), approved, id);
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
    if (!query || busy || turns.some(t => t.state === "approval")) {
      return;
    }

    setPending(true);
    let turnId: number;
    try {
      const saved = await request<{id:number; messageId:number}>("chats.begin",
        {id: chatId, query, filesOnly: settings.filesOnly});
      setChatId(saved.id);
      turnId = saved.messageId;
      refreshChats();
    } catch (e) {
      notify(toBackendError(e).message);
      return;
    } finally { setPending(false); }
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
      const response = await ask(query, ANSWER_SOURCES, settings.filesOnly, [], thinking, turnId);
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

  // Overdue reminders announced before this window listened (startup, reload): asked once
  // per connection and shown with the live ones.
  const overdueAskedRef = useRef(false);
  useEffect(() => {
    if (connectionState !== "connected") {
      overdueAskedRef.current = false;
      return;
    }
    if (overdueAskedRef.current) return;
    overdueAskedRef.current = true;
    listOverdueReminders()
      .then(({ reminders }) => {
        if (!mountedRef.current || reminders.length === 0) return;
        setDueAlerts((prev) => {
          const map = new Map(prev.map((item) => [item.reminder.id, item]));
          for (const reminder of reminders) {
            if (!map.has(reminder.id)) map.set(reminder.id, { reminder, missed: true });
          }
          return Array.from(map.values());
        });
      })
      .catch(() => {
        // An older backend without reminders.overdue: the live events still work.
      });
  }, [connectionState]);

  const handleDueComplete = useCallback(
    async (reminder: ReminderRecord) => {
      setDueBusyId(reminder.id);
      try {
        await completeReminder(reminder.id, true);
        setDueAlerts((prev) =>
          prev.filter((item) => item.reminder.id !== reminder.id),
        );
        notify(
          reminder.repeat === "once"
            ? "Reminder completed."
            : "Moved to next occurrence.",
        );
      } catch (cause) {
        notify(toBackendError(cause).message);
      } finally {
        setDueBusyId(null);
      }
    },
    [notify],
  );

  const handleDueSnooze = useCallback(
    async (reminder: ReminderRecord) => {
      setDueBusyId(reminder.id);
      try {
        const next = new Date(Date.now() + 10 * 60 * 1000);
        const pad = (n: number) => String(n).padStart(2, "0");
        const offsetMin = -next.getTimezoneOffset();
        const sign = offsetMin >= 0 ? "+" : "-";
        const absOff = Math.abs(offsetMin);
        const localIso = `${next.getFullYear()}-${pad(next.getMonth() + 1)}-${pad(next.getDate())}T${pad(next.getHours())}:${pad(next.getMinutes())}:${pad(next.getSeconds())}${sign}${pad(Math.floor(absOff / 60))}:${pad(absOff % 60)}`;
        await updateReminder({ id: reminder.id, due: localIso, allDay: false });
        setDueAlerts((prev) =>
          prev.filter((item) => item.reminder.id !== reminder.id),
        );
        notify("Snoozed 10 minutes.");
      } catch (cause) {
        notify(toBackendError(cause).message);
      } finally {
        setDueBusyId(null);
      }
    },
    [notify],
  );

  const handleDueDismiss = useCallback((id: number) => {
    setDueAlerts((prev) => prev.filter((item) => item.reminder.id !== id));
  }, []);

  const hasMessages = turns.length > 0;
  const canSend = !busy && !turns.some(t => t.state === "approval") && inputValue.trim().length > 0;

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
              {older && <button className="chat-earlier" disabled={busy} onClick={() => void openChat(chatId, true)}>Load earlier messages</button>}
              {turns.map((turn) => (
                <ChatMessage
                  key={turn.id}
                  turn={turn}
                  compacting={compacting === turn.id}
                  onWebDecision={allow => {
                    if (allow) void toolAnswer(turn.id, turn.query, turn.approval);
                    else setTurns(prev => prev.map(t => t.id === turn.id ? {
                      ...t, state: "error", error: {code: "cancelled", message: "Web search declined."},
                    } : t));
                  }}
                  onStreamStep={scrollIfNearBottom}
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
                  readOnly={pending}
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
                  {!inputValue.startsWith("/tools ") && <label className="files-only-toggle">
                    <span>Think</span>
                    <span className="switch">
                      <input type="checkbox" checked={thinking} onChange={e => setThinking(e.target.checked)} />
                      <span className="switch-track" />
                    </span>
                  </label>}
                  {!inputValue.startsWith("/tools ") && <label
                    className="files-only-toggle"
                    title="When enabled, Core answers only from indexed files. Otherwise, Core uses your files when needed."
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
                              : "Core will use your files when needed.",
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

      {activePage === "files" && (
        <Suspense fallback={<p role="status">Loading files…</p>}>
          <FilesPage initialFile={initialFile} key={workspaceResetKey} topbar={topbarShared} fileEventVersion={fileEventVersion}
            onNotify={notify} nodeSize={settings.graphNodeSize} gravity={settings.graphGravity} />
        </Suspense>
      )}

      {activePage === "for-you" && (
        <ForYouPage
          key={`for-you-${workspaceResetKey}`}
          topbar={topbarShared}
          insightsVersion={insightsVersion}
          onNotify={notify}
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
          remindersVersion={remindersVersion}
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
          fileEventVersion={fileEventVersion}
          onOpenFile={({id, path}) => {
            setInitialFile({id, path});
            setActivePage("files");
            window.scrollTo(0, 0);
          }}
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
        chats={<section className="chat-library" aria-label="Chats">
          <div><span className="theme-block-label">Chats</span>
            <button disabled={busy} onClick={() => void openChat(null)}>+ New chat</button>
          </div>
          {chats.map(chat => editing?.id === chat.id ?
            <form key={chat.id} onSubmit={e => {e.preventDefault(); void renameChat();}}>
              <input autoFocus aria-label="Conversation title" maxLength={120} value={editing.title}
                onChange={e => setEditing({...editing, title: e.target.value})} />
              <button disabled={!editing.title.trim()}>Save</button>
              <button type="button" onClick={() => setEditing(null)}>Cancel</button>
            </form> :
            <div key={chat.id}>
              <button className="saved-chat" title={chat.title} aria-current={chat.id === chatId && activePage === "chat"}
                disabled={busy} onClick={() => void openChat(chat.id)}>{chat.title}</button>
              <button aria-label={`Rename ${chat.title}`} onClick={() => setEditing(chat)}>Rename</button>
            </div>)}
        </section>}
      />

      {dueAlerts.length > 0 && (
        <aside
          className="due-banner-stack"
          aria-label="Due reminders"
          role="region"
        >
          {dueAlerts.map(({ reminder, missed }) => (
            <div key={reminder.id} className="due-banner" role="alert">
              <div className="due-banner-head">
                <div className="due-banner-title-row">
                  <strong>{reminder.title}</strong>
                  {missed && <span className="badge badge-missed">Missed</span>}
                </div>
                <button
                  type="button"
                  className="icon-button due-banner-close"
                  aria-label={`Dismiss notification for ${reminder.title}`}
                  onClick={() => handleDueDismiss(reminder.id)}
                >
                  <CloseIcon />
                </button>
              </div>
              {reminder.note && (
                <p className="due-banner-note">{reminder.note}</p>
              )}
              <div className="due-banner-actions">
                <button
                  type="button"
                  className="btn-primary btn-xs"
                  disabled={dueBusyId === reminder.id}
                  onClick={() => void handleDueComplete(reminder)}
                >
                  Done
                </button>
                <button
                  type="button"
                  className="btn-secondary btn-xs"
                  disabled={dueBusyId === reminder.id}
                  onClick={() => void handleDueSnooze(reminder)}
                >
                  Snooze 10 min
                </button>
              </div>
            </div>
          ))}
        </aside>
      )}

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
