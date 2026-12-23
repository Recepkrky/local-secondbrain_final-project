import { useFileIndex } from "./useFileIndex";
import "./FilesPage.css";
import { RuntimeSettings } from "../components/RuntimeSettings";
import { ModelSelector } from "../components/ModelSelector";
import { useNoteCount } from "../notes";
import { pauseTracking, resumeTracking } from "../backend";
import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import {
  CheckIcon,
  CloseIcon,
  ContextIcon,
  CopyIcon,
  DownloadIcon,
  PlusIcon,
  RefreshIcon,
  ResetIcon,
  ShieldIcon,
  TrashIcon,
  WorkspaceIcon,
} from "../components/Icons";
import { Topbar, type TopbarSharedProps } from "../components/Topbar";
import {
  clearLocalWorkspaceStorage,
  DEFAULT_SETTINGS,
  exportLocalWorkspaceJSON,
  getLocalWorkspaceStats,
  loadPromptState,
  savePromptState,
  SEED_PRESETS,
  type CoreSettings,
  type PromptPreset,
  type SystemPromptState,
} from "../storage";
import { statusPillTone } from "../utils";

// The backend answers with a fixed prompt (backend/AI/rag.py); presets are not sent yet.
const PROMPTS_CONNECTED = false;

type SettingsTab =
  | "workspace"
  | "indexing"
  | "model"
  | "system-prompt"
  | "notifications"
  | "privacy";

const CREATIVITY_HINTS: Record<CoreSettings["creativity"], string> = {
  Precise:
    "Tight, deterministic answers anchored strictly to your notes and stated facts.",
  Balanced:
    "Clear synthesis that blends accurate workspace recall with helpful framing.",
  Creative:
    "Broader lateral connections and exploratory ideas for brainstorming sessions.",
};

const CONTEXT_VARIABLES = [
  "{{today_date}}",
  "{{workspace_notes}}",
  "{{active_reminders}}",
  "{{user_name}}",
];

function toMinutes(time: string): number {
  const [hours, minutes] = (time || "00:00").split(":").map(Number);
  return (hours || 0) * 60 + (minutes || 0);
}

interface SettingsPageProps {
  fileEventVersion: number;
  onOpenFile: (file: {id: number; path: string}) => void;
  topbar: TopbarSharedProps;
  settings: CoreSettings;
  onUpdateSettings: (next: CoreSettings, toastMessage?: string) => void;
  onResetWorkspace: () => void;
  onNotify: (message: string) => void;
}

function IndexingSettings({ topbar, fileEventVersion, onNotify, onOpenFile }:
  Pick<SettingsPageProps, "topbar" | "fileEventVersion" | "onNotify" | "onOpenFile">) {
  const index = useFileIndex({
    topbar, fileEventVersion, onNotify, indexing: true, onOpen: onOpenFile,
    onChange: () => void topbar.onRefreshStatus(),
  });
  useEffect(() => {
    const find = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "f") {
        event.preventDefault();
        document.getElementById("files-search")?.focus();
      }
    };
    window.addEventListener("keydown", find);
    return () => window.removeEventListener("keydown", find);
  }, []);
  return <section role="tabpanel" aria-label="Indexing" className="settings-sections">
    <div>
      <div className="network-header">
        <div className="section-intro">
          <h2>Indexing</h2>
          <p>Check the queue, investigate failures and restore ignored files. Manage watched folders in Files.</p>
        </div>
        <button className="btn-secondary" disabled={topbar.statusLoading}
          onClick={() => { index.refreshIndex(); void topbar.onRefreshStatus(); }}>Refresh</button>
      </div>
      {index.panel}
    </div>
  </section>;
}

export function SettingsPage({
  fileEventVersion,
  onOpenFile,
  topbar,
  settings,
  onUpdateSettings,
  onResetWorkspace,
  onNotify,
}: SettingsPageProps) {
  const [activeTab, setActiveTab] = useState<SettingsTab>("workspace");

  const [changingTracking, setChangingTracking] = useState(false);
  const trackers = [topbar.backendStatus?.tracking, topbar.backendStatus?.media];
  const paused = trackers.some(t => t?.state === "paused");
  async function toggleTracking() {
    setChangingTracking(true);
    try {
      await (paused ? resumeTracking() : pauseTracking());
      await topbar.onRefreshStatus();
    } catch {
      onNotify("Could not change tracking. Check the backend status.");
    } finally {
      setChangingTracking(false);
    }
  }

  // Workspace name local draft
  const [workspaceNameDraft, setWorkspaceNameDraft] = useState(
    settings.workspaceName,
  );

  // Prompt studio state
  const [promptState, setPromptState] = useState<SystemPromptState>(() =>
    loadPromptState(),
  );
  const [selectedPresetId, setSelectedPresetId] = useState<string>(
    () => loadPromptState().activeId,
  );
  const [draftName, setDraftName] = useState("");
  const [draftDesc, setDraftDesc] = useState("");
  const [draftBody, setDraftBody] = useState("");
  const [promptDirty, setPromptDirty] = useState(false);

  // New preset modal
  const [presetModalOpen, setPresetModalOpen] = useState(false);
  const [newPresetName, setNewPresetName] = useState("");
  const [newPresetDesc, setNewPresetDesc] = useState("");
  const [newPresetBase, setNewPresetBase] = useState<"blank" | "copy">("blank");

  // Two-click reset confirmation
  const [resetArmed, setResetArmed] = useState(false);
  const resetTimerRef = useRef<number | null>(null);

  const presetModalRef = useRef<HTMLDialogElement>(null);
  const newPresetNameRef = useRef<HTMLInputElement>(null);
  const promptBodyRef = useRef<HTMLTextAreaElement>(null);

  const { backendStatus, statusLoading, statusError, onRefreshStatus } = topbar;

  useEffect(() => {
    setWorkspaceNameDraft(settings.workspaceName);
  }, [settings.workspaceName]);

  useEffect(() => {
    void onRefreshStatus();
  }, [onRefreshStatus]);

  const currentPreset = useMemo<PromptPreset | undefined>(
    () =>
      promptState.presets.find((preset) => preset.id === selectedPresetId) ??
      promptState.presets[0],
    [promptState.presets, selectedPresetId],
  );

  useEffect(() => {
    if (currentPreset) {
      setDraftName(currentPreset.name);
      setDraftDesc(currentPreset.desc || "");
      setDraftBody(currentPreset.body);
      setPromptDirty(false);
    }
  }, [currentPreset?.id]);

  useEffect(() => {
    const dialog = presetModalRef.current;
    if (!dialog) {
      return;
    }
    if (presetModalOpen) {
      if (!dialog.open) {
        dialog.showModal();
      }
      window.setTimeout(() => newPresetNameRef.current?.focus(), 0);
    } else if (dialog.open) {
      dialog.close();
    }
  }, [presetModalOpen]);

  useEffect(() => {
    return () => {
      if (resetTimerRef.current !== null) {
        window.clearTimeout(resetTimerRef.current);
      }
    };
  }, []);

  // Cmd/Ctrl+S shortcut when System prompt tab has unsaved changes
  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (
        (event.metaKey || event.ctrlKey) &&
        event.key.toLowerCase() === "s" &&
        activeTab === "system-prompt" &&
        PROMPTS_CONNECTED &&
        promptDirty
      ) {
        event.preventDefault();
        saveCurrentPreset();
      }
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  });

  function persistPrompt(next: SystemPromptState) {
    setPromptState(next);
    savePromptState(next);
  }

  function saveCurrentPreset() {
    if (!currentPreset) {
      return;
    }
    const nextPresets = promptState.presets.map((preset) =>
      preset.id === currentPreset.id
        ? {
            ...preset,
            name: draftName.trim() || "Untitled preset",
            desc: draftDesc.trim(),
            body: draftBody,
          }
        : preset,
    );
    persistPrompt({ ...promptState, presets: nextPresets });
    setPromptDirty(false);
    onNotify("System prompt saved.");
  }

  function handleSetActivePreset() {
    if (!currentPreset) {
      return;
    }
    const updatedName = draftName.trim() || currentPreset.name;
    const nextPresets = promptDirty
      ? promptState.presets.map((preset) =>
          preset.id === currentPreset.id
            ? {
                ...preset,
                name: updatedName,
                desc: draftDesc.trim(),
                body: draftBody,
              }
            : preset,
        )
      : promptState.presets;
    persistPrompt({
      ...promptState,
      activeId: currentPreset.id,
      presets: nextPresets,
    });
    setPromptDirty(false);
    onNotify(`"${updatedName}" is now active in Core.`);
  }

  async function handleCopyPrompt() {
    try {
      await navigator.clipboard.writeText(draftBody);
      onNotify("System prompt copied.");
    } catch {
      onNotify("Clipboard unavailable in this context.");
    }
  }

  function handleResetPreset() {
    if (!currentPreset) {
      return;
    }
    const seed = SEED_PRESETS.find((item) => item.id === currentPreset.id);
    if (!seed) {
      return;
    }
    const nextPresets = promptState.presets.map((preset) =>
      preset.id === currentPreset.id
        ? { ...preset, name: seed.name, desc: seed.desc, body: seed.body }
        : preset,
    );
    persistPrompt({ ...promptState, presets: nextPresets });
    setDraftName(seed.name);
    setDraftDesc(seed.desc);
    setDraftBody(seed.body);
    setPromptDirty(false);
    onNotify("Preset restored to default.");
  }

  function handleDeletePreset() {
    if (!currentPreset || currentPreset.builtin) {
      return;
    }
    const removedName = currentPreset.name;
    const remaining = promptState.presets.filter(
      (preset) => preset.id !== currentPreset.id,
    );
    const nextActiveId =
      promptState.activeId === currentPreset.id
        ? remaining[0].id
        : promptState.activeId;
    persistPrompt({
      ...promptState,
      activeId: nextActiveId,
      presets: remaining,
    });
    setSelectedPresetId(nextActiveId);
    setPromptDirty(false);
    onNotify(`Deleted "${removedName}".`);
  }

  function handleInsertVariable(token: string) {
    const textarea = promptBodyRef.current;
    const start = textarea?.selectionStart ?? draftBody.length;
    const end = textarea?.selectionEnd ?? draftBody.length;
    const next = draftBody.slice(0, start) + token + draftBody.slice(end);
    setDraftBody(next);
    setPromptDirty(true);
    window.setTimeout(() => {
      if (textarea) {
        textarea.focus();
        const cursor = start + token.length;
        textarea.setSelectionRange(cursor, cursor);
      }
    }, 0);
  }

  function handleCreatePreset(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const name = newPresetName.trim();
    if (!name) {
      return;
    }
    const created: PromptPreset = {
      id: `custom-${Date.now()}`,
      builtin: false,
      name,
      desc: newPresetDesc.trim(),
      body: newPresetBase === "copy" ? draftBody : "",
    };
    persistPrompt({
      ...promptState,
      presets: [...promptState.presets, created],
    });
    setSelectedPresetId(created.id);
    setPresetModalOpen(false);
    onNotify(`Created "${name}".`);
    window.setTimeout(() => promptBodyRef.current?.focus(), 0);
  }

  function handleResetWorkspaceClick() {
    if (!resetArmed) {
      setResetArmed(true);
      if (resetTimerRef.current !== null) {
        window.clearTimeout(resetTimerRef.current);
      }
      resetTimerRef.current = window.setTimeout(() => {
        setResetArmed(false);
        resetTimerRef.current = null;
      }, 3500);
      return;
    }
    clearLocalWorkspaceStorage();
    setResetArmed(false);
    onResetWorkspace();
  }

  function handleModalBackdropClick(event: React.MouseEvent<HTMLDialogElement>) {
    const dialog = presetModalRef.current;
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
      setPresetModalOpen(false);
    }
  }

  // Quiet hours timeline spans
  const quietSpans = useMemo(() => {
    if (!settings.quietEnabled) {
      return [];
    }
    const start = toMinutes(settings.quietStart);
    const end = toMinutes(settings.quietEnd);
    if (start <= end) {
      return [{ from: start, to: end }];
    }
    return [
      { from: start, to: 1440 },
      { from: 0, to: end },
    ];
  }, [settings.quietEnabled, settings.quietStart, settings.quietEnd]);

  const noteCount = useNoteCount();
  const storageStats = useMemo(
    () => getLocalWorkspaceStats(),
    [activeTab, settings, promptState],
  );
  const storageKb = (storageStats.bytes / 1024).toFixed(1);
  const storagePct = Math.max(
    4,
    Math.min(100, Math.round((storageStats.bytes / (1024 * 512)) * 100)),
  );

  const isCurrentActive = currentPreset?.id === promptState.activeId;
  const charCount = draftBody.length;
  const tokenEstimate = Math.ceil(charCount / 4);
  const indexedCount = backendStatus?.files?.indexed ?? 0;

  return (
    <>
      <Topbar
        {...topbar}
        pageTitle="Settings"
        actions={
          activeTab === "system-prompt" ? (
            <button
              disabled={!PROMPTS_CONNECTED}
              type="button"
              id="new-preset-btn"
              className="btn-primary"
              onClick={() => {
                setNewPresetName("");
                setNewPresetDesc("");
                setNewPresetBase("blank");
                setPresetModalOpen(true);
              }}
            >
              <PlusIcon />
              <span>New preset</span>
            </button>
          ) : undefined
        }
      />

      <main id="main" className="page-main">
        <nav className="settings-bar" aria-label="Settings sections">
          <div className="settings-tabs" role="tablist">
            {(
              [
                ["workspace", "Workspace", <WorkspaceIcon key="w" name="settings" />],
                ["model", "Model & memory", <ContextIcon key="m" />],
                ["indexing", "Indexing", <WorkspaceIcon key="i" name="folders" />],
                ["system-prompt", "System prompt", <WorkspaceIcon key="p" name="prompt" />],
                ["notifications", "Notifications", <WorkspaceIcon key="n" name="reminders" />],
                ["privacy", "Data & privacy", <ShieldIcon key="d" />],
              ] as [SettingsTab, string, React.ReactNode][]
            ).map(([tabId, label, icon]) => (
              <button
                key={tabId}
                type="button"
                role="tab"
                aria-selected={activeTab === tabId}
                className={
                  activeTab === tabId ? "settings-tab is-active" : "settings-tab"
                }
                onClick={() => setActiveTab(tabId)}
              >
                {icon}
                <span>{label}</span>
              </button>
            ))}
          </div>
        </nav>

        {activeTab === "indexing" && <IndexingSettings topbar={topbar} fileEventVersion={fileEventVersion}
          onNotify={onNotify} onOpenFile={onOpenFile} />}

        {/* 1. WORKSPACE */}
        {activeTab === "workspace" && (
          <section
            className="settings-sections"
            role="tabpanel"
            aria-label="Workspace settings"
          >
            <div className="settings-section">
              <div className="section-intro">
                <h2>Activity tracking</h2>
                <p>Pausing windows and media leaves browser capture and file indexing running.</p>
              </div>
              <div className="settings-card">
                <div className="setting-rows">
                  {[...trackers, backendStatus?.browser].map((t, i) => (
                    <div key={i} className="setting-row">
                      <div className="setting-copy">
                        <strong>{["Windows", "Media", "Browser receiver"][i]}</strong>
                        <span>{t?.reason ?? t?.error ?? t?.warnings?.join(" ")}</span>
                      </div>
                      <span className="badge">{t?.state ?? "Unknown"}</span>
                    </div>
                  ))}
                  {(paused || trackers.some(t => t?.state === "running")) && (
                    <div className="setting-row">
                      <button className="btn-secondary" disabled={changingTracking} onClick={toggleTracking}>
                        {paused ? "Resume tracking" : "Pause tracking"}
                      </button>
                    </div>
                  )}
                </div>
              </div>
            </div>
            {/* Live backend watched folder & index status */}
            <div className="settings-section">
              <div className="section-intro">
                <h2>Watched folder</h2>
                <p>
                  The local directory monitored by the Core backend for semantic
                  search indexing. Edit .coreignore in Files → Manage.
                </p>
              </div>
              <div className="section-body">
                {statusError && (
                  <div className="error-box" role="alert">
                    <div className="error-box-header">
                      <span className="error-code">{statusError.code}</span>
                    </div>
                    <p className="error-message">{statusError.message}</p>
                  </div>
                )}

                <div className="settings-card">
                  <div className="setting-rows">
                    <div className="setting-row setting-row-column">
                      <div
                        style={{
                          display: "flex",
                          alignItems: "center",
                          justifyContent: "space-between",
                          gap: 12,
                          flexWrap: "wrap",
                        }}
                      >
                        <div className="setting-copy">
                          <strong>Indexed folder path</strong>
                          <span>Reported by local backend status()</span>
                        </div>
                        <div className="setting-control">
                          {backendStatus && (
                            <span
                              className={`status-pill ${statusPillTone(backendStatus.watching.state)}`}
                            >
                              {backendStatus.watching.state}
                            </span>
                          )}
                          <button
                            type="button"
                            className="btn-secondary btn-xs"
                            disabled={statusLoading}
                            onClick={() => void onRefreshStatus()}
                          >
                            <RefreshIcon />
                            <span>Refresh</span>
                          </button>
                        </div>
                      </div>
                      <div className="folder-box">
                        {backendStatus
                          ? backendStatus.watching.folder ?? "Not configured"
                          : statusLoading
                            ? "Loading watched folder…"
                            : "Backend unavailable"}
                      </div>
                      {backendStatus?.watching.error && (
                        <p className="tool-card-detail is-error">
                          {backendStatus.watching.error}
                        </p>
                      )}
                      {backendStatus?.watching.reason && (
                        <p className="tool-card-detail">
                          {backendStatus.watching.reason}
                        </p>
                      )}
                    </div>

                    {backendStatus && (
                      <div className="storage-stats">
                        <div className="storage-stat">
                          <strong>{indexedCount}</strong>
                          <span>Indexed files</span>
                        </div>
                        <div className="storage-stat">
                          <strong>{backendStatus.chunks}</strong>
                          <span>Passages (chunks)</span>
                        </div>
                        <div className="storage-stat">
                          <strong>{backendStatus.browserResources}</strong>
                          <span>Browser captures</span>
                        </div>
                      </div>
                    )}
                  </div>
                </div>
              </div>
            </div>

            <div className="settings-section">
              <div className="section-intro">
                <h2>
                  Identity <span className="soon-badge">Not connected yet</span>
                </h2>
                <p>
                  Name your workspace and choose the language Core uses across
                  menus and exports.
                </p>
              </div>
              <div className="section-body" inert>
                <div className="settings-card">
                  <div className="setting-rows">
                    <div className="setting-row">
                      <div className="setting-copy">
                        <strong>Workspace name</strong>
                        <span>Shown in exported backups and digests</span>
                      </div>
                      <div className="setting-control">
                        <input
                          id="set-workspace-name"
                          className="modal-input"
                          type="text"
                          maxLength={60}
                          placeholder="My Core workspace"
                          value={workspaceNameDraft}
                          onChange={(event) =>
                            setWorkspaceNameDraft(event.target.value)
                          }
                          onBlur={() => {
                            const cleaned =
                              workspaceNameDraft.trim() ||
                              DEFAULT_SETTINGS.workspaceName;
                            if (cleaned !== settings.workspaceName) {
                              onUpdateSettings(
                                { ...settings, workspaceName: cleaned },
                                "Workspace name updated.",
                              );
                            }
                          }}
                        />
                      </div>
                    </div>
                  </div>
                </div>

                <div
                  className="choice-grid-3"
                  role="radiogroup"
                  aria-label="Interface language"
                >
                  {(
                    [
                      ["en", "English", "Default UI"],
                      ["tr", "Türkçe", "Turkish UI"],
                      ["de", "Deutsch", "German UI"],
                    ] as [CoreSettings["language"], string, string][]
                  ).map(([val, title, desc]) => {
                    const selected = settings.language === val;
                    return (
                      <button
                        key={val}
                        type="button"
                        role="radio"
                        aria-checked={selected}
                        className={
                          selected
                            ? "choice-card choice-card-compact is-selected"
                            : "choice-card choice-card-compact"
                        }
                        onClick={() =>
                          onUpdateSettings(
                            { ...settings, language: val },
                            `Selected ${title}.`,
                          )
                        }
                      >
                        <div>
                          <div className="choice-card-title">{title}</div>
                          <div className="choice-card-desc">{desc}</div>
                        </div>
                        <span className="choice-check">
                          <CheckIcon />
                        </span>
                      </button>
                    );
                  })}
                </div>
              </div>
            </div>

            <div className="settings-section">
              <div className="section-intro">
                <h2>Chat composer</h2>
                <p>
                  Choose the keyboard shortcut for sending messages from the
                  main Core input.
                </p>
              </div>
              <div className="section-body">
                <div
                  className="choice-grid-2"
                  role="radiogroup"
                  aria-label="Send shortcut"
                >
                  <button
                    type="button"
                    role="radio"
                    aria-checked={settings.sendKey === "enter"}
                    className={
                      settings.sendKey === "enter"
                        ? "choice-card is-selected"
                        : "choice-card"
                    }
                    onClick={() =>
                      onUpdateSettings(
                        { ...settings, sendKey: "enter" },
                        "Selected Enter to send.",
                      )
                    }
                  >
                    <div className="choice-card-top">
                      <span className="choice-card-title">Enter to send</span>
                      <span className="choice-check">
                        <CheckIcon />
                      </span>
                    </div>
                    <span className="choice-card-desc">
                      Fast single-key sending. Use Shift + Enter for a new line.
                    </span>
                    <div className="choice-card-meta">
                      <span className="kbd-group">
                        <kbd className="kbd">Enter ↵</kbd>
                      </span>
                    </div>
                  </button>

                  <button
                    type="button"
                    role="radio"
                    aria-checked={settings.sendKey === "cmd-enter"}
                    className={
                      settings.sendKey === "cmd-enter"
                        ? "choice-card is-selected"
                        : "choice-card"
                    }
                    onClick={() =>
                      onUpdateSettings(
                        { ...settings, sendKey: "cmd-enter" },
                        "Selected Command + Enter.",
                      )
                    }
                  >
                    <div className="choice-card-top">
                      <span className="choice-card-title">
                        Command + Enter
                      </span>
                      <span className="choice-check">
                        <CheckIcon />
                      </span>
                    </div>
                    <span className="choice-card-desc">
                      Better for multi-paragraph notes and structured prompts.
                    </span>
                    <div className="choice-card-meta">
                      <span className="kbd-group">
                        <kbd className="kbd">⌘</kbd>
                        <kbd className="kbd">Enter ↵</kbd>
                      </span>
                    </div>
                  </button>
                </div>
              </div>
            </div>

            <div className="settings-section">
              <div className="section-intro">
                <h2>Motion &amp; calm</h2>
                <p>
                  Control ambient transitions across drawers, dialogs, and the
                  home orb.
                </p>
              </div>
              <div className="section-body">
                <div className="settings-card">
                  <div className="setting-rows">
                    <div className="setting-row">
                      <div className="setting-copy">
                        <strong>Reduce motion</strong>
                        <span>
                          Keep transitions instant and still the background orb
                        </span>
                      </div>
                      <div className="setting-control">
                        <label className="switch">
                          <input
                            type="checkbox"
                            checked={settings.reducedMotion}
                            onChange={(event) =>
                              onUpdateSettings(
                                {
                                  ...settings,
                                  reducedMotion: event.target.checked,
                                },
                                event.target.checked
                                  ? "Reduced motion enabled."
                                  : "Reduced motion disabled.",
                              )
                            }
                          />
                          <span className="switch-track" />
                        </label>
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </section>
        )}

        {/* 2. MODEL & MEMORY */}
        {activeTab === "model" && (
          <section
            className="settings-sections"
            role="tabpanel"
            aria-label="Model and memory settings"
          >
            <div className="settings-section">
              <div className="section-intro"><h2>File graph</h2><p>Adjust file dots and how strongly they gather toward the center.</p></div>
              <div className="section-body"><div className="settings-card">
                <div className="setting-row"><label htmlFor="graph-node-size">Dot size · {settings.graphNodeSize}</label>
                  <input id="graph-node-size" type="range" min="1" max="8" step="1" value={settings.graphNodeSize}
                    onChange={e => onUpdateSettings({...settings, graphNodeSize: Number(e.target.value)})} /></div>
                <div className="setting-row"><label htmlFor="graph-gravity">Gravity · {settings.graphGravity}</label>
                  <input id="graph-gravity" type="range" min="1" max="20" step="1" value={settings.graphGravity}
                    onChange={e => onUpdateSettings({...settings, graphGravity: Number(e.target.value)})} /></div>
              </div></div>
            </div>
            <RuntimeSettings />
            <ModelSelector />
            <div className="settings-section">
              <div className="section-intro">
                <h2>Answers</h2>
                <p>
                  Choose what Core may answer from. Your configured local model
                  writes the answers on this computer.
                </p>
              </div>
              <div className="section-body">
                <div
                  className="choice-grid-2"
                  role="radiogroup"
                  aria-label="Answer sources"
                >
                  {(
                    [
                      [
                        true,
                        "Only my files",
                        "Answers come from your indexed files, with numbered sources. If the files do not cover a question, Core says so.",
                        "Recommended",
                      ],
                      [
                        false,
                        "Automatic",
                        "Core answers directly and searches your indexed files when the question needs them.",
                        "Uses files when needed",
                      ],
                    ] as [boolean, string, string, string][]
                  ).map(([val, title, desc, meta]) => {
                    const selected = settings.filesOnly === val;
                    return (
                      <button
                        key={title}
                        type="button"
                        role="radio"
                        aria-checked={selected}
                        className={
                          selected ? "choice-card is-selected" : "choice-card"
                        }
                        onClick={() =>
                          onUpdateSettings(
                            { ...settings, filesOnly: val },
                            `Answers: ${title.toLowerCase()}.`,
                          )
                        }
                      >
                        <div className="choice-card-top">
                          <span className="choice-card-title">{title}</span>
                          <span className="choice-check">
                            <CheckIcon />
                          </span>
                        </div>
                        <span className="choice-card-desc">{desc}</span>
                        <span className="choice-card-meta">{meta}</span>
                      </button>
                    );
                  })}
                </div>
              </div>
            </div>

            <div className="settings-section">
              <div className="section-intro">
                <h2>
                  Reasoning style <span className="soon-badge">Not connected yet</span>
                </h2>
                <p>
                  Adjust how tightly Core sticks to facts versus exploring open
                  ideas.
                </p>
              </div>
              <div className="section-body" inert>
                <div
                  className="segment-control"
                  role="radiogroup"
                  aria-label="Reasoning style"
                >
                  {(["Precise", "Balanced", "Creative"] as const).map((val) => (
                    <button
                      key={val}
                      type="button"
                      role="radio"
                      aria-checked={settings.creativity === val}
                      className={
                        settings.creativity === val
                          ? "segment-btn is-active"
                          : "segment-btn"
                      }
                      onClick={() =>
                        onUpdateSettings(
                          { ...settings, creativity: val },
                          `Reasoning style set to ${val}.`,
                        )
                      }
                    >
                      {val}
                    </button>
                  ))}
                </div>
                <p className="mode-hint">
                  {CREATIVITY_HINTS[settings.creativity]}
                </p>
              </div>
            </div>

            <div className="settings-section">
              <div className="section-intro">
                <h2>
                  Second brain memory <span className="soon-badge">Not connected yet</span>
                </h2>
                <p>
                  Decide what Core automatically extracts and how far back it
                  searches.
                </p>
              </div>
              <div className="section-body" inert>
                <div className="settings-card">
                  <div className="setting-rows">
                    <div className="setting-row">
                      <div className="setting-copy">
                        <strong>Auto-generate notes</strong>
                        <span>
                          Synthesize clean takeaways after idle conversations
                        </span>
                      </div>
                      <div className="setting-control">
                        <label className="switch">
                          <input
                            type="checkbox"
                            checked={settings.autoNotes}
                            onChange={(event) =>
                              onUpdateSettings(
                                { ...settings, autoNotes: event.target.checked },
                                event.target.checked
                                  ? "Auto-generated notes enabled."
                                  : "Auto-generated notes paused.",
                              )
                            }
                          />
                          <span className="switch-track" />
                        </label>
                      </div>
                    </div>
                    <div className="setting-row">
                      <div className="setting-copy">
                        <strong>Ambient reminder detection</strong>
                        <span>
                          Catch commitments in chat and surface them in
                          Reminders
                        </span>
                      </div>
                      <div className="setting-control">
                        <label className="switch">
                          <input
                            type="checkbox"
                            checked={settings.ambientReminders}
                            onChange={(event) =>
                              onUpdateSettings(
                                {
                                  ...settings,
                                  ambientReminders: event.target.checked,
                                },
                                event.target.checked
                                  ? "Ambient reminder detection enabled."
                                  : "Ambient reminder detection paused.",
                              )
                            }
                          />
                          <span className="switch-track" />
                        </label>
                      </div>
                    </div>
                    <div className="setting-row">
                      <div className="setting-copy">
                        <strong>Memory horizon</strong>
                        <span>
                          Default search window across past conversations
                        </span>
                      </div>
                      <div className="setting-control">
                        <div
                          className="segment-control"
                          role="radiogroup"
                          aria-label="Memory horizon"
                          style={{ width: 236 }}
                        >
                          {(
                            [
                              ["30d", "30 days"],
                              ["90d", "90 days"],
                              ["all", "All time"],
                            ] as [CoreSettings["memoryWindow"], string][]
                          ).map(([val, label]) => (
                            <button
                              key={val}
                              type="button"
                              role="radio"
                              aria-checked={settings.memoryWindow === val}
                              className={
                                settings.memoryWindow === val
                                  ? "segment-btn is-active"
                                  : "segment-btn"
                              }
                              onClick={() =>
                                onUpdateSettings(
                                  { ...settings, memoryWindow: val },
                                  "Memory horizon updated.",
                                )
                              }
                            >
                              {label}
                            </button>
                          ))}
                        </div>
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </section>
        )}

        {/* 3. SYSTEM PROMPT STUDIO */}
        {activeTab === "system-prompt" && (
          <>
          <p className="soon-banner" role="note">
            <span className="soon-badge">Not connected yet</span> Core answers
            with a fixed prompt for now; these presets are not used yet.
          </p>
          <section
            inert={!PROMPTS_CONNECTED}
            className="prompt-layout"
            role="tabpanel"
            aria-label="System prompt settings"
          >
            <aside
              className="prompt-rail"
              aria-label="Prompt presets and behavior"
            >
              <section className="aside-card" aria-labelledby="presets-heading">
                <div className="aside-card-head">
                  <h2 id="presets-heading" className="aside-card-title">
                    Presets
                  </h2>
                  <span className="badge">{promptState.presets.length}</span>
                </div>
                <div className="preset-list" role="list">
                  {promptState.presets.map((preset) => {
                    const selected = preset.id === currentPreset?.id;
                    const active = preset.id === promptState.activeId;
                    return (
                      <button
                        key={preset.id}
                        type="button"
                        role="listitem"
                        className={
                          selected ? "preset-item is-selected" : "preset-item"
                        }
                        onClick={() => setSelectedPresetId(preset.id)}
                      >
                        <div className="preset-item-top">
                          <span className="preset-item-name">
                            {preset.name}
                          </span>
                          {active && <span className="active-pill">Active</span>}
                        </div>
                        <span className="preset-item-desc">
                          {preset.desc || "Custom system instructions"}
                        </span>
                      </button>
                    );
                  })}
                </div>
              </section>

              <section
                className="aside-card"
                aria-labelledby="behavior-heading"
              >
                <h2 id="behavior-heading" className="aside-card-title">
                  Behavior
                </h2>

                <div className="segment-group">
                  <span className="segment-label">Tone</span>
                  <div
                    className="segment-control"
                    role="radiogroup"
                    aria-label="Response tone"
                  >
                    {(["Calm", "Direct", "Analytical"] as const).map((val) => (
                      <button
                        key={val}
                        type="button"
                        role="radio"
                        aria-checked={promptState.prefs.tone === val}
                        className={
                          promptState.prefs.tone === val
                            ? "segment-btn is-active"
                            : "segment-btn"
                        }
                        onClick={() => {
                          persistPrompt({
                            ...promptState,
                            prefs: { ...promptState.prefs, tone: val },
                          });
                          onNotify(`Tone set to ${val}.`);
                        }}
                      >
                        {val}
                      </button>
                    ))}
                  </div>
                </div>

                <div className="segment-group">
                  <span className="segment-label">Response length</span>
                  <div
                    className="segment-control"
                    role="radiogroup"
                    aria-label="Response length"
                  >
                    {(["Brief", "Balanced", "Detailed"] as const).map((val) => (
                      <button
                        key={val}
                        type="button"
                        role="radio"
                        aria-checked={promptState.prefs.length === val}
                        className={
                          promptState.prefs.length === val
                            ? "segment-btn is-active"
                            : "segment-btn"
                        }
                        onClick={() => {
                          persistPrompt({
                            ...promptState,
                            prefs: { ...promptState.prefs, length: val },
                          });
                          onNotify(`Response length set to ${val}.`);
                        }}
                      >
                        {val}
                      </button>
                    ))}
                  </div>
                </div>

                <div className="pref-list">
                  <div className="pref-row">
                    <div className="pref-copy">
                      <strong>Cite workspace notes</strong>
                      <span>Reference note titles inline</span>
                    </div>
                    <label className="switch">
                      <input
                        type="checkbox"
                        checked={promptState.prefs.cite}
                        onChange={(event) => {
                          const checked = event.target.checked;
                          persistPrompt({
                            ...promptState,
                            prefs: { ...promptState.prefs, cite: checked },
                          });
                          onNotify(
                            checked
                              ? "Workspace note citations enabled."
                              : "Workspace note citations paused.",
                          );
                        }}
                      />
                      <span className="switch-track" />
                    </label>
                  </div>
                  <div className="pref-row">
                    <div className="pref-copy">
                      <strong>Clarify before acting</strong>
                      <span>Ask when intent is ambiguous</span>
                    </div>
                    <label className="switch">
                      <input
                        type="checkbox"
                        checked={promptState.prefs.clarify}
                        onChange={(event) => {
                          const checked = event.target.checked;
                          persistPrompt({
                            ...promptState,
                            prefs: { ...promptState.prefs, clarify: checked },
                          });
                          onNotify(
                            checked
                              ? "Clarifying questions enabled."
                              : "Clarifying questions disabled.",
                          );
                        }}
                      />
                      <span className="switch-track" />
                    </label>
                  </div>
                </div>
              </section>
            </aside>

            {currentPreset && (
              <article
                className="prompt-sheet"
                aria-label="System prompt editor"
              >
                <div className="note-sheet-bar">
                  <div className="note-source-meta">
                    <WorkspaceIcon name="prompt" />
                    <span>
                      {isCurrentActive ? "Active in Core" : "Inactive preset"}
                    </span>
                  </div>
                  <div className="note-sheet-actions">
                    {!isCurrentActive && (
                      <button
                        type="button"
                        className="btn-secondary btn-xs"
                        onClick={handleSetActivePreset}
                      >
                        Set as active
                      </button>
                    )}
                    <button
                      type="button"
                      className="icon-button"
                      aria-label="Copy prompt"
                      title="Copy prompt"
                      onClick={() => void handleCopyPrompt()}
                    >
                      <CopyIcon />
                    </button>
                    {currentPreset.builtin ? (
                      <button
                        type="button"
                        className="icon-button"
                        aria-label="Reset preset"
                        title="Reset to default"
                        onClick={handleResetPreset}
                      >
                        <ResetIcon />
                      </button>
                    ) : (
                      <button
                        type="button"
                        className="icon-button is-danger"
                        aria-label="Delete preset"
                        title="Delete preset"
                        onClick={handleDeletePreset}
                      >
                        <TrashIcon />
                      </button>
                    )}
                  </div>
                </div>

                <div className="prompt-sheet-body">
                  <div className="prompt-title-row">
                    <label className="sr-only" htmlFor="prompt-name">
                      Preset name
                    </label>
                    <input
                      id="prompt-name"
                      className="prompt-title-input"
                      type="text"
                      maxLength={80}
                      placeholder="Preset name"
                      value={draftName}
                      onChange={(event) => {
                        setDraftName(event.target.value);
                        setPromptDirty(true);
                      }}
                    />
                    {isCurrentActive && (
                      <span className="active-pill">Active</span>
                    )}
                  </div>
                  <label className="sr-only" htmlFor="prompt-desc">
                    Short description
                  </label>
                  <input
                    id="prompt-desc"
                    className="prompt-desc-input"
                    type="text"
                    maxLength={140}
                    placeholder="Short description of when to use this preset…"
                    value={draftDesc}
                    onChange={(event) => {
                      setDraftDesc(event.target.value);
                      setPromptDirty(true);
                    }}
                  />

                  <div className="prompt-editor-box">
                    <label className="sr-only" htmlFor="prompt-body">
                      System instructions
                    </label>
                    <textarea
                      ref={promptBodyRef}
                      id="prompt-body"
                      className="prompt-textarea"
                      placeholder="Write the core instructions that guide how Core thinks, writes, and uses your workspace…"
                      value={draftBody}
                      onChange={(event) => {
                        setDraftBody(event.target.value);
                        setPromptDirty(true);
                      }}
                    />
                    <div
                      className="vars-bar"
                      aria-label="Insert context variables"
                    >
                      <span className="vars-label">Insert context:</span>
                      {CONTEXT_VARIABLES.map((token) => (
                        <button
                          key={token}
                          type="button"
                          className="var-chip"
                          onClick={() => handleInsertVariable(token)}
                        >
                          {token}
                        </button>
                      ))}
                    </div>
                  </div>
                </div>

                <footer className="note-sheet-footer">
                  <span className="footer-status">
                    <span className="status-dot" aria-hidden="true" />
                    <span>
                      {charCount.toLocaleString()} chars · ~
                      {tokenEstimate.toLocaleString()} tokens
                      {promptDirty ? " · Unsaved changes" : " · Saved"}
                    </span>
                  </span>
                  <div className="prompt-footer-actions">
                    <button
                      type="button"
                      className="btn-primary"
                      disabled={!promptDirty}
                      onClick={saveCurrentPreset}
                    >
                      Save changes
                    </button>
                  </div>
                </footer>
              </article>
            )}
          </section>
          </>
        )}

        {/* 4. NOTIFICATIONS */}
        {activeTab === "notifications" && (
          <section
            className="settings-sections"
            role="tabpanel"
            aria-label="Notification settings"
          >
            <div className="settings-section">
              <div className="section-intro">
                <h2>Quiet hours</h2>
                <p>Pause Linux desktop alerts during this time. Reminders still appear in Core.</p>
              </div>
              <div className="section-body">
                <div className="settings-card" inert>
                  <div className="setting-rows">
                    <div className="setting-row">
                      <div className="setting-copy">
                        <strong>Morning brief <span className="soon-badge">Not connected yet</span></strong>
                        <span>
                          Calm overview of today&apos;s reminders and fresh
                          notes
                        </span>
                      </div>
                      <div className="setting-control">
                        <input
                          className="modal-input"
                          type="time"
                          style={{ width: 106, height: 34 }}
                          value={settings.briefTime}
                          onChange={(event) =>
                            onUpdateSettings(
                              { ...settings, briefTime: event.target.value },
                              "Morning brief time updated.",
                            )
                          }
                        />
                        <label className="switch">
                          <input
                            type="checkbox"
                            checked={settings.briefEnabled}
                            onChange={(event) =>
                              onUpdateSettings(
                                {
                                  ...settings,
                                  briefEnabled: event.target.checked,
                                },
                                event.target.checked
                                  ? "Morning brief enabled."
                                  : "Morning brief paused.",
                              )
                            }
                          />
                          <span className="switch-track" />
                        </label>
                      </div>
                    </div>
                  </div>
                </div>

                <div className="settings-card">
                  <div className="quiet-card">
                    <div className="quiet-top">
                      <div className="setting-copy">
                        <strong>Quiet hours</strong>
                        <span>
                          Pause non-urgent nudges during your rest window
                        </span>
                      </div>
                      <div className="setting-control">
                        <div className="time-range">
                          <input
                            className="modal-input"
                            type="time"
                            value={settings.quietStart}
                            onChange={(event) =>
                              onUpdateSettings(
                                { ...settings, quietStart: event.target.value },
                                "Quiet hours updated.",
                              )
                            }
                          />
                          <span>to</span>
                          <input
                            className="modal-input"
                            type="time"
                            value={settings.quietEnd}
                            onChange={(event) =>
                              onUpdateSettings(
                                { ...settings, quietEnd: event.target.value },
                                "Quiet hours updated.",
                              )
                            }
                          />
                        </div>
                        <label className="switch">
                          <input
                            type="checkbox"
                            checked={settings.quietEnabled}
                            onChange={(event) =>
                              onUpdateSettings(
                                {
                                  ...settings,
                                  quietEnabled: event.target.checked,
                                },
                                event.target.checked
                                  ? "Quiet hours enabled."
                                  : "Quiet hours paused.",
                              )
                            }
                          />
                          <span className="switch-track" />
                        </label>
                      </div>
                    </div>
                    <div className="quiet-timeline" aria-hidden="true">
                      <div className="quiet-track">
                        {quietSpans.map((span, index) => (
                          <div
                            key={index}
                            className="quiet-span"
                            style={{
                              left: `${(span.from / 1440) * 100}%`,
                              width: `${Math.max(1, ((span.to - span.from) / 1440) * 100)}%`,
                            }}
                          />
                        ))}
                      </div>
                      <div className="quiet-axis">
                        <span>00:00</span>
                        <span>06:00</span>
                        <span>12:00</span>
                        <span>18:00</span>
                        <span>24:00</span>
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            </div>

            <div className="settings-section">
              <div className="section-intro">
                <h2>Alerts</h2>
                <p>Linux notifications use your desktop’s sound and Do Not Disturb settings.</p>
              </div>
              <div className="section-body">
                <div className="settings-card">
                  <div className="setting-rows">
                    <div className="setting-row">
                      <div className="setting-copy">
                        <strong>Desktop notifications</strong>
                        <span>
                          Show due reminders, upcoming deadline alerts and new For you notes
                        </span>
                      </div>
                      <div className="setting-control">
                        <label className="switch">
                          <input
                            type="checkbox"
                            checked={settings.desktopAlerts}
                            onChange={(event) =>
                              onUpdateSettings(
                                {
                                  ...settings,
                                  desktopAlerts: event.target.checked,
                                },
                                event.target.checked
                                  ? "Desktop alerts enabled."
                                  : "Desktop alerts disabled.",
                              )
                            }
                          />
                          <span className="switch-track" />
                        </label>
                      </div>
                    </div>
                    <div className="setting-row">
                      <div className="setting-copy">
                        <strong>Subtle sound cue</strong>
                        <span>Allow the desktop to play its notification sound</span>
                      </div>
                      <div className="setting-control">
                        <label className="switch">
                          <input
                            type="checkbox"
                            checked={settings.soundCue}
                            onChange={(event) =>
                              onUpdateSettings(
                                { ...settings, soundCue: event.target.checked },
                                event.target.checked
                                  ? "Sound cue enabled."
                                  : "Sound cue muted.",
                              )
                            }
                          />
                          <span className="switch-track" />
                        </label>
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </section>
        )}

        {/* 5. DATA & PRIVACY */}
        {activeTab === "privacy" && (
          <section
            className="settings-sections"
            role="tabpanel"
            aria-label="Data and privacy settings"
          >
            <div className="settings-section">
              <div className="section-intro">
                <h2>Local storage</h2>
                <p>
                  Core keeps your workspace portable and stored directly on this
                  device.
                </p>
              </div>
              <div className="section-body">
                <div className="privacy-banner">
                  <div className="privacy-banner-copy">
                    <div className="privacy-icon">
                      <ShieldIcon />
                    </div>
                    <div>
                      <strong>Local-first workspace</strong>
                      <span>
                        Notes, calendar reminders, prompts, and file indexes
                        remain on this device.
                      </span>
                    </div>
                  </div>
<span className="soon-badge is-on">Always on</span>
                </div>

                <div className="settings-card">
                  <div className="storage-stats">
                    <div className="storage-stat">
                      <strong>{noteCount}</strong>
                      <span>Notes</span>
                    </div>
                    <div className="storage-stat">
                      <strong>{storageStats.reminderCount}</strong>
                      <span>Reminders</span>
                    </div>
                    <div className="storage-stat">
                      <strong>{storageStats.presetCount}</strong>
                      <span>Prompt presets</span>
                    </div>
                  </div>
                  <div className="storage-bar-wrap">
                    <div className="storage-meta">
                      <span>Local preference footprint</span>
                      <span>{storageKb} KB stored locally</span>
                    </div>
                    <div className="storage-track">
                      <div
                        className="storage-fill"
                        style={{ width: `${storagePct}%` }}
                      />
                    </div>
                  </div>
                  <div className="setting-rows">
                    <div className="setting-row">
                      <div className="setting-copy">
                        <strong>Export workspace</strong>
                        <span>
                          Download reminders, prompts and preferences as JSON. Note files stay in the notes folder.
                        </span>
                      </div>
                      <div className="setting-control">
                        <button
                          type="button"
                          className="btn-secondary"
                          onClick={() => {
                            exportLocalWorkspaceJSON();
                            onNotify("Workspace exported as JSON.");
                          }}
                        >
                          <DownloadIcon />
                          <span>Export JSON</span>
                        </button>
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            </div>

            <div className="settings-section">
              <div className="section-intro">
                <h2>Reset</h2>
                <p>
                  Restore UI preferences, reminders and presets
                  to defaults. Your indexed backend files are not touched.
                </p>
              </div>
              <div className="section-body">
                <div className="settings-card is-danger-card">
                  <div className="setting-rows">
                    <div className="setting-row">
                      <div className="setting-copy">
                        <strong>Reset local workspace</strong>
                        <span>
                          Clears reminders, custom presets and UI
                          settings
                        </span>
                      </div>
                      <div className="setting-control">
                        <button
                          type="button"
                          className="btn-danger-ghost"
                          onClick={handleResetWorkspaceClick}
                        >
                          {resetArmed
                            ? "Click again to confirm"
                            : "Reset defaults"}
                        </button>
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </section>
        )}
      </main>

      <dialog
        ref={presetModalRef}
        id="preset-modal"
        className="core-modal"
        aria-labelledby="preset-modal-title"
        onClick={handleModalBackdropClick}
        onClose={() => setPresetModalOpen(false)}
      >
        <div className="modal-head">
          <h2 id="preset-modal-title">New preset</h2>
          <button
            type="button"
            className="icon-button"
            aria-label="Close"
            onClick={() => setPresetModalOpen(false)}
          >
            <CloseIcon />
          </button>
        </div>
        <form className="modal-body" onSubmit={handleCreatePreset}>
          <div className="field-group">
            <label className="field-label" htmlFor="new-preset-name">
              Name
            </label>
            <input
              ref={newPresetNameRef}
              id="new-preset-name"
              className="modal-input"
              type="text"
              required
              maxLength={80}
              placeholder="e.g. Architecture reviewer"
              value={newPresetName}
              onChange={(event) => setNewPresetName(event.target.value)}
            />
          </div>
          <div className="field-group">
            <label className="field-label" htmlFor="new-preset-desc">
              Description
            </label>
            <input
              id="new-preset-desc"
              className="modal-input"
              type="text"
              maxLength={140}
              placeholder="Short note on when to use it"
              value={newPresetDesc}
              onChange={(event) => setNewPresetDesc(event.target.value)}
            />
          </div>
          <div className="field-group">
            <label className="field-label" htmlFor="new-preset-base">
              Starting point
            </label>
            <select
              id="new-preset-base"
              className="modal-select"
              value={newPresetBase}
              onChange={(event) =>
                setNewPresetBase(event.target.value as "blank" | "copy")
              }
            >
              <option value="blank">Start blank</option>
              <option value="copy">Duplicate current preset</option>
            </select>
          </div>
          <div className="modal-footer">
            <div className="modal-footer-right">
              <button
                type="button"
                className="btn-secondary"
                onClick={() => setPresetModalOpen(false)}
              >
                Cancel
              </button>
              <button type="submit" className="btn-primary">
                Create preset
              </button>
            </div>
          </div>
        </form>
      </dialog>
    </>
  );
}
