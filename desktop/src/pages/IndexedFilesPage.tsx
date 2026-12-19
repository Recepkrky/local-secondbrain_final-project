import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from "react";
import {
  addIgnorePath,
  addWatchPaths,
  getIgnoreRules,
  listFiles,
  listIgnoredFiles,
  listWatchPaths,
  pickPaths,
  removeWatchPath,
  request,
  setIgnoreRules,
  unignorePath,
  type BackendError,
  type IgnoredEntry,
  type IgnoredList,
  type IgnoreRuleEntry,
  type IgnoreRules,
  type IndexedFile,
  type WatchList,
  type WatchedRoot,
} from "../backend";
import { CloseIcon, PlusIcon, RefreshIcon, SearchIcon, WorkspaceIcon } from "../components/Icons";
import { Topbar, type TopbarSharedProps } from "../components/Topbar";
import {
  formatDateTime,
  formatFileSize,
  statusPillTone,
  toBackendError,
} from "../utils";

const PAGE_SIZE = 100;

type FileStatusFilter = "all" | "indexed" | "pending" | "failed" | "ignored";

interface IndexedFilesPageProps {
  topbar: TopbarSharedProps;
  fileEventVersion: number;
  onNotify: (message: string) => void;
}

const IGNORE_PLACEHOLDER = `# Examples (.gitignore syntax):
*.png
assets/
drafts/*
!drafts/final.md`;

function countIgnorePatterns(content: string): number {
  return content
    .split(/\r?\n/)
    .filter((line) => line.trim().length > 0 && !line.startsWith("#")).length;
}

function normalizePath(value: string): string {
  return value.replace(/\\/g, "/").replace(/\/+$/, "");
}

function findOwnerRoot(roots: WatchedRoot[], filePath: string): string | null {
  const normalizedFile = normalizePath(filePath);
  let best: string | null = null;
  for (const root of roots) {
    const normalizedRoot = normalizePath(root.path);
    if (normalizedFile.startsWith(`${normalizedRoot}/`)) {
      if (best === null || normalizedRoot.length > normalizePath(best).length) {
        best = root.path;
      }
    }
  }
  return best;
}

interface FileLink {
  source: number;
  target: number;
  paths: string[];
  versions: (string | null)[];
  chunks: (number | null)[];
  current: boolean;
  explanation: string | null;
  decision: "suggested" | "accepted" | "rejected";
}

function SupportingPassages({ link }: {link: FileLink}) {
  const [passages, setPassages] = useState<string[]>();
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  async function read() {
    setLoading(true);
    setError("");
    const {source, target, versions} = link;
    try {
      setPassages((await request<{passages: string[]}>("links.passages", {source, target, versions})).passages);
    } catch (cause) {
      setError(toBackendError(cause).message);
    } finally {
      setLoading(false);
    }
  }
  return (
    <details onToggle={e => {
      if (e.currentTarget.open && !loading) void read();
    }}>
      <summary>Supporting passages</summary>
      {loading ? <span>Reading indexed versions…</span> : error ?
        <p className="error-message" role="alert">{error}</p> :
        passages?.map((passage, i) => <p key={i}>{i+1}. {passage}</p>)}
    </details>
  );
}

function FileConnections() {
  const [links, setLinks] = useState<FileLink[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function refresh(link?: FileLink, decision?: "accepted" | "rejected") {
    if (busy) return;
    setBusy(true);
    try {
      if (link) {
        const {source, target, versions} = link;
        await request("links.decide", {source, target, versions, decision});
      }
      setLinks((await request<{links: FileLink[]}>("links.list")).links);
      setError("");
    } catch (cause) {
      setError(toBackendError(cause).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <details className="settings-card" onToggle={e => {
      if (e.target === e.currentTarget && e.currentTarget.open) void refresh();
    }}>
      <summary className="setting-row">Related files</summary>
      <div className="setting-rows">
        <div className="setting-row">
          <div className="setting-copy">
            <span>{busy ? "Loading…" : links.length ? "Review up to 200 connections, with suggestions first." :
              "Connections appear here when Core finds supporting passages in indexed files."}</span>
          </div>
          <button className="btn-secondary btn-xs" disabled={busy} onClick={() => void refresh()}>Refresh</button>
        </div>
        {error && <p className="error-message" role="alert">{error}</p>}
        {links.map(link => (
          <div className="setting-row setting-row-column" key={[link.source, link.target, ...link.versions].join("-")}>
            <div className="setting-copy">
              <strong>{link.decision === "suggested" ? "Suggested" :
                link.decision === "accepted" ? "Kept" : "Dismissed"}
                {!link.current && " · Previous or unknown versions"}</strong>
              {link.paths.map((path, i) => (
                <span className="ignore-card-path" key={i} title={link.versions[i] ?? path}>
                  {path}{link.versions[i] && " · " + link.versions[i]?.slice(0, 8) + " · chunk " + link.chunks[i]}
                </span>
              ))}
              {link.explanation && <p>{link.explanation}</p>}
              {link.current && <SupportingPassages link={link} />}
            </div>
            <div className="editor-actions">
              {link.decision !== "accepted" && <button className="btn-primary btn-xs" disabled={busy}
                onClick={() => void refresh(link, "accepted")}>Keep</button>}
              {link.decision !== "rejected" && <button className="btn-secondary btn-xs" disabled={busy}
                onClick={() => void refresh(link, "rejected")}>Dismiss</button>}
            </div>
          </div>
        ))}
      </div>
    </details>
  );
}

export function IndexedFilesPage({
  topbar,
  fileEventVersion,
  onNotify,
}: IndexedFilesPageProps) {
  const [files, setFiles] = useState<IndexedFile[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<BackendError | null>(null);
  const [statusFilter, setStatusFilter] = useState<FileStatusFilter>("all");
  const [query, setQuery] = useState("");

  const [watchList, setWatchList] = useState<WatchList | null>(null);
  const [watchBusy, setWatchBusy] = useState(false);
  const [removingWatch, setRemovingWatch] = useState<string | null>(null);
  // Stopping a watch drops its files from the index (they stay on disk): ask once more first.
  const [confirmingRemove, setConfirmingRemove] = useState<string | null>(null);
  const [watchError, setWatchError] = useState<BackendError | null>(null);
  const [pathInputOpen, setPathInputOpen] = useState(false);
  const [manualPath, setManualPath] = useState("");

  const [ignoredList, setIgnoredList] = useState<IgnoredList | null>(null);
  const [ignoredLoading, setIgnoredLoading] = useState(false);
  const [ignoredError, setIgnoredError] = useState<BackendError | null>(null);
  const [unignoringPath, setUnignoringPath] = useState<string | null>(null);

  const [ignoreOpen, setIgnoreOpen] = useState(false);
  const [selectedIgnoreRoot, setSelectedIgnoreRoot] = useState<string | null>(null);
  const [ignoreRules, setIgnoreRulesState] = useState<IgnoreRules | null>(null);
  const [ignoreDraft, setIgnoreDraft] = useState("");
  const [ignoreLoading, setIgnoreLoading] = useState(false);
  const [ignoreSaving, setIgnoreSaving] = useState(false);
  const [ignoreError, setIgnoreError] = useState<BackendError | null>(null);
  const [ignoringPath, setIgnoringPath] = useState<string | null>(null);

  const watcherAvailable =
    topbar.backendStatus?.watching.state !== undefined &&
    topbar.backendStatus.watching.state !== "off";

  const pageRequest = useRef(0);
  const loadPage = useCallback(
    async (offset: number, filter: FileStatusFilter) => {
      if (filter === "ignored") {
        return;
      }
      const serial = ++pageRequest.current;
      const append = offset > 0;
      if (append) {
        setLoadingMore(true);
      } else {
        setLoading(true);
      }
      setError(null);
      try {
        const response = await listFiles({
          limit: PAGE_SIZE,
          offset,
          status: filter === "all" ? undefined : filter,
        });
        if (serial !== pageRequest.current) return;
        setTotal(response.total);
        setFiles((prev) =>
          append ? [...prev, ...response.files] : response.files,
        );
      } catch (cause) {
        if (serial === pageRequest.current) setError(toBackendError(cause));
      } finally {
        if (serial === pageRequest.current) {
          setLoadingMore(false);
          setLoading(false);
        }
      }
    },
    [],
  );

  const loadWatchList = useCallback(async () => {
    try {
      const next = await listWatchPaths();
      setWatchList(next);
      setWatchError(null);
      setSelectedIgnoreRoot((prev) => {
        if (prev && next.roots.some((root) => root.path === prev)) {
          return prev;
        }
        return next.roots[0]?.path ?? null;
      });
    } catch (cause) {
      setWatchError(toBackendError(cause));
    }
  }, []);

  const loadIgnored = useCallback(async () => {
    setIgnoredLoading(true);
    setIgnoredError(null);
    try {
      const next = await listIgnoredFiles();
      setIgnoredList(next);
    } catch (cause) {
      setIgnoredError(toBackendError(cause));
    } finally {
      setIgnoredLoading(false);
    }
  }, []);

  // File events (already coalesced in App) refresh the file list and the per-location counts.
  useEffect(() => {
    if (statusFilter !== "ignored") {
      void loadPage(0, statusFilter);
    }
  }, [statusFilter, fileEventVersion, loadPage]);

  useEffect(() => {
    // The saved locations are shown even where this backend does not watch (read-only then).
    void loadWatchList();
  }, [watcherAvailable, fileEventVersion, loadWatchList]);

  // The ignored list walks every watched folder: loaded when the page opens, when the Ignored
  // tab is chosen and after rule or location changes, not on each indexed file (indexing a file
  // does not change what is ignored).
  const ignoredTab = statusFilter === "ignored";
  useEffect(() => {
    if (!watcherAvailable) {
      setIgnoredList(null);
      return;
    }
    void loadIgnored();
  }, [watcherAvailable, ignoredTab, loadIgnored]);

  const visibleFiles = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) {
      return files;
    }
    return files.filter(
      (file) =>
        file.name.toLowerCase().includes(q) ||
        file.path.toLowerCase().includes(q),
    );
  }, [files, query]);

  const visibleIgnored = useMemo(() => {
    const items = ignoredList?.items ?? [];
    const q = query.trim().toLowerCase();
    if (!q) {
      return items;
    }
    return items.filter(
      (item) =>
        item.name.toLowerCase().includes(q) ||
        item.path.toLowerCase().includes(q) ||
        item.pattern.toLowerCase().includes(q),
    );
  }, [ignoredList, query]);

  const ignoreDirty =
    ignoreRules !== null && ignoreDraft !== ignoreRules.content;
  const patternCount = useMemo(
    () => (ignoreRules ? countIgnorePatterns(ignoreRules.content) : 0),
    [ignoreRules],
  );

  const loadIgnoreRules = useCallback(async (root?: string | null) => {
    if (!root) {
      setIgnoreRulesState(null);
      setIgnoreDraft("");
      setIgnoreError(null);
      return;
    }
    setIgnoreLoading(true);
    setIgnoreError(null);
    try {
      const rules = await getIgnoreRules(root);
      setIgnoreRulesState(rules);
      setIgnoreDraft(rules.content);
    } catch (cause) {
      setIgnoreError(toBackendError(cause));
    } finally {
      setIgnoreLoading(false);
    }
  }, []);

  useEffect(() => {
    if (ignoreOpen && selectedIgnoreRoot) {
      void loadIgnoreRules(selectedIgnoreRoot);
    } else if (!selectedIgnoreRoot) {
      setIgnoreRulesState(null);
      setIgnoreDraft("");
      setIgnoreError(null);
    }
  }, [ignoreOpen, selectedIgnoreRoot, loadIgnoreRules]);

  function handleOpenIgnoreForRoot(rootPath: string) {
    if (ignoreOpen && selectedIgnoreRoot === rootPath) {
      setIgnoreOpen(false);
      return;
    }
    setSelectedIgnoreRoot(rootPath);
    setIgnoreOpen(true);
  }

  async function submitAddedPaths(paths: string[]): Promise<boolean> {
    if (paths.length === 0) {
      return false;
    }
    setWatchBusy(true);
    setWatchError(null);
    try {
      const result = await addWatchPaths(paths);
      setWatchList({ roots: result.roots, files: result.files });
      if (result.added.length === 0) {
        onNotify("Already watching the selected location.");
      } else {
        const label =
          result.added.length === 1
            ? result.added[0].path.split("/").pop() || result.added[0].path
            : `${result.added.length} locations`;
        onNotify(
          result.queued > 0
            ? `Watching ${label} — ${result.queued} ${result.queued === 1 ? "file" : "files"} queued for indexing.`
            : `Watching ${label}.`,
        );
      }
      void loadIgnored();
      void loadPage(0, statusFilter);
      void topbar.onRefreshStatus();
      return true;
    } catch (cause) {
      setWatchError(toBackendError(cause));
      return false;
    } finally {
      setWatchBusy(false);
    }
  }

  async function handlePick(kind: "folder" | "file") {
    if (watchBusy) {
      return;
    }
    setWatchBusy(true);
    setWatchError(null);
    try {
      const picked = await pickPaths(kind);
      if (picked.length > 0) {
        await submitAddedPaths(picked);
      }
    } catch (cause) {
      setWatchError(toBackendError(cause));
      setPathInputOpen(true);
    } finally {
      setWatchBusy(false);
    }
  }

  async function handleAddManualPath(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmed = manualPath.trim();
    if (!trimmed || watchBusy) {
      return;
    }
    const ok = await submitAddedPaths([trimmed]);
    if (ok) {
      setManualPath("");
      setPathInputOpen(false);
    }
  }

  function removeWatchControl(path: string, label: string, title: string, className: string,
                              idle: ReactNode, indexed?: number) {
    if (confirmingRemove === path) {
      const note = indexed && indexed > 0
        ? `${indexed} indexed ${indexed === 1 ? "file leaves" : "files leave"} the index; files stay on disk.`
        : "It leaves the index; files stay on disk.";
      return (
        <span className="watch-remove-confirm" role="group" aria-label={`Confirm: stop watching ${label}`}>
          <span className="watch-remove-note">{note}</span>
          <button
            type="button"
            className="btn-danger-ghost btn-xs"
            disabled={watchBusy || removingWatch === path}
            onClick={() => {
              setConfirmingRemove(null);
              void handleRemoveWatch(path);
            }}
          >
            Stop watching
          </button>
          <button type="button" className="btn-secondary btn-xs" onClick={() => setConfirmingRemove(null)}>
            Cancel
          </button>
        </span>
      );
    }
    return (
      <button
        type="button"
        className={className}
        aria-label={`Stop watching ${label}`}
        title={title}
        disabled={watchBusy || removingWatch === path || !watcherAvailable}
        onClick={() => setConfirmingRemove(path)}
      >
        {idle}
      </button>
    );
  }

  async function handleRemoveWatch(targetPath: string) {
    if (watchBusy || removingWatch) {
      return;
    }
    setRemovingWatch(targetPath);
    setWatchError(null);
    try {
      const result = await removeWatchPath(targetPath);
      setWatchList({ roots: result.roots, files: result.files });
      if (selectedIgnoreRoot === targetPath) {
        const nextRoot = result.roots[0]?.path ?? null;
        setSelectedIgnoreRoot(nextRoot);
        if (!nextRoot) {
          setIgnoreOpen(false);
        }
      }
      const name = targetPath.split("/").pop() || targetPath;
      onNotify(
        result.removedFiles > 0
          ? `Stopped watching "${name}" — ${result.removedFiles} removed from index.`
          : `Stopped watching "${name}".`,
      );
      void loadIgnored();
      void loadPage(0, statusFilter);
      void topbar.onRefreshStatus();
    } catch (cause) {
      setWatchError(toBackendError(cause));
    } finally {
      setRemovingWatch(null);
    }
  }

  async function handleSaveIgnore() {
    if (ignoreSaving || !ignoreRules || !selectedIgnoreRoot) {
      return;
    }
    setIgnoreSaving(true);
    setIgnoreError(null);
    try {
      const saved = await setIgnoreRules(
        ignoreDraft,
        ignoreRules.content,
        selectedIgnoreRoot,
      );
      setIgnoreRulesState(saved);
      setIgnoreDraft(saved.content);
      const summary: string[] = [];
      if (saved.removed > 0) {
        summary.push(`${saved.removed} removed`);
      }
      if (saved.queued > 0) {
        summary.push(`${saved.queued} queued`);
      }
      onNotify(
        summary.length > 0
          ? `Ignore rules saved — ${summary.join(", ")}.`
          : "Ignore rules saved.",
      );
      void loadWatchList();
      void loadIgnored();
      if (saved.removed > 0 || saved.queued > 0) {
        void loadPage(0, statusFilter);
        void topbar.onRefreshStatus();
      }
    } catch (cause) {
      setIgnoreError(toBackendError(cause));
    } finally {
      setIgnoreSaving(false);
    }
  }

  async function handleRemoveIgnoreRule(rule: IgnoreRuleEntry) {
    if (ignoreSaving || !ignoreRules || !selectedIgnoreRoot || ignoreDirty) {
      return;
    }
    setIgnoreSaving(true);
    setIgnoreError(null);
    try {
      const lines = ignoreRules.content.split(/\r?\n/);
      // Preserve intentional trailing newline handling by dropping only the targeted 1-based line.
      const nextLines = lines.filter((_, idx) => idx !== rule.line - 1);
      const nextContent = nextLines.join("\n").replace(/^\n+$/, "");
      const saved = await setIgnoreRules(
        nextContent,
        ignoreRules.content,
        selectedIgnoreRoot,
      );
      setIgnoreRulesState(saved);
      setIgnoreDraft(saved.content);
      onNotify(
        saved.queued > 0
          ? `Removed "${rule.pattern}" — ${saved.queued} ${saved.queued === 1 ? "file" : "files"} queued for tracking.`
          : `Removed "${rule.pattern}" from .coreignore.`,
      );
      void loadWatchList();
      void loadIgnored();
      void loadPage(0, statusFilter);
      void topbar.onRefreshStatus();
    } catch (cause) {
      setIgnoreError(toBackendError(cause));
    } finally {
      setIgnoreSaving(false);
    }
  }

  async function handleIgnoreFile(file: IndexedFile, rootPath: string) {
    if (ignoreSaving || ignoringPath || ignoreDirty) {
      return;
    }
    setIgnoringPath(file.path);
    setIgnoreError(null);
    try {
      const saved = await addIgnorePath(file.path, rootPath, "file");
      if (selectedIgnoreRoot === rootPath) {
        setIgnoreRulesState(saved.ignore);
        setIgnoreDraft(saved.ignore.content);
      }
      onNotify(`Ignored "${file.name}" — removed from index.`);
      void loadWatchList();
      void loadIgnored();
      void loadPage(0, statusFilter);
      void topbar.onRefreshStatus();
    } catch (cause) {
      setIgnoreError(toBackendError(cause));
      setSelectedIgnoreRoot(rootPath);
      setIgnoreOpen(true);
    } finally {
      setIgnoringPath(null);
    }
  }

  async function handleUnignore(entry: IgnoredEntry) {
    if (unignoringPath || ignoreSaving) {
      return;
    }
    setUnignoringPath(entry.path);
    setIgnoredError(null);
    try {
      const result = await unignorePath(entry.path, entry.root, entry.kind);
      if (selectedIgnoreRoot === entry.root) {
        setIgnoreRulesState(result.ignore);
        setIgnoreDraft(result.ignore.content);
      }
      onNotify(
        result.queued > 0
          ? `Now tracking "${entry.name}" — ${result.queued} ${result.queued === 1 ? "file" : "files"} queued for indexing.`
          : `Now tracking "${entry.name}".`,
      );
      void loadWatchList();
      void loadIgnored();
      void loadPage(0, "all");
      void topbar.onRefreshStatus();
    } catch (cause) {
      setIgnoredError(toBackendError(cause));
    } finally {
      setUnignoringPath(null);
    }
  }

  const watchedRoots = watchList?.roots ?? [];
  const watchedFiles = watchList?.files ?? [];
  const watchedSummary = useMemo(() => {
    const parts: string[] = [];
    if (watchedRoots.length > 0) {
      parts.push(`${watchedRoots.length} ${watchedRoots.length === 1 ? "folder" : "folders"}`);
    }
    if (watchedFiles.length > 0) {
      parts.push(`${watchedFiles.length} ${watchedFiles.length === 1 ? "file" : "files"}`);
    }
    return parts.length > 0
      ? `${parts.join(" · ")} — project .gitignore files are respected automatically`
      : "No locations watched yet. Add folders or files from your computer.";
  }, [watchedRoots.length, watchedFiles.length]);

  const ignoredTotal = ignoredList?.total ?? 0;

  return (
    <>
      <Topbar
        {...topbar}
        pageTitle="Indexed files"
        actions={
          <button
            type="button"
            className="btn-secondary"
            disabled={loading || ignoredLoading}
            onClick={() => {
              if (statusFilter === "ignored") {
                void loadIgnored();
              } else {
                void loadPage(0, statusFilter);
              }
              if (watcherAvailable) {
                void loadWatchList();
                void loadIgnored();
                if (ignoreOpen && selectedIgnoreRoot && !ignoreDirty) {
                  void loadIgnoreRules(selectedIgnoreRoot);
                }
              }
            }}
          >
            <RefreshIcon />
            <span>{loading || ignoredLoading ? "Refreshing…" : "Refresh"}</span>
          </button>
        }
      />

      <main id="main" className="page-main">
        {(watcherAvailable || watchList) && (
          <section className="settings-card watch-card" aria-label="Watched locations">
            <div className="setting-rows">
              <div className="setting-row watch-card-header">
                <div className="privacy-banner-copy">
                  <div className="privacy-icon">
                    <WorkspaceIcon name="folders" />
                  </div>
                  <div>
                    <strong>Watched locations</strong>
                    <span>{watchedSummary}</span>
                  </div>
                </div>
                <div className="privacy-banner-actions">
                  <button
                    type="button"
                    className="btn-primary btn-xs"
                    disabled={watchBusy || !watcherAvailable}
                    onClick={() => void handlePick("folder")}
                  >
                    <PlusIcon />
                    <span>Add folder</span>
                  </button>
                  <button
                    type="button"
                    className="btn-secondary btn-xs"
                    disabled={watchBusy || !watcherAvailable}
                    onClick={() => void handlePick("file")}
                  >
                    <PlusIcon />
                    <span>Add file</span>
                  </button>
                  <button
                    type="button"
                    className="btn-secondary btn-xs"
                    disabled={watchBusy || !watcherAvailable}
                    aria-expanded={pathInputOpen}
                    onClick={() => setPathInputOpen((open) => !open)}
                  >
                    Add path
                  </button>
                  {topbar.backendStatus?.watching.state && (
                    <span
                      className={`status-pill ${statusPillTone(topbar.backendStatus.watching.state)}`}
                    >
                      {topbar.backendStatus.watching.state}
                    </span>
                  )}
                </div>
              </div>

              {!watcherAvailable && (
                <div className="watch-readonly-note" role="status">
                  <strong>Read-only here.</strong>{" "}
                  {topbar.backendStatus?.watching.reason || watchList?.reason || "File watching is off in this window."}
                  {" "}Close the other Core window, then restart this one to add or remove locations.
                </div>
              )}

              {pathInputOpen && (
                <form className="setting-row watch-path-form" onSubmit={(e) => void handleAddManualPath(e)}>
                  <input
                    type="text"
                    className="field-input watch-path-input"
                    aria-label="Folder or file path to watch"
                    placeholder="/Users/you/Projects/my-app or ~/Documents/notes.pdf"
                    value={manualPath}
                    disabled={watchBusy}
                    onChange={(event) => setManualPath(event.target.value)}
                  />
                  <div className="editor-actions">
                    <button
                      type="button"
                      className="btn-secondary btn-xs"
                      disabled={watchBusy}
                      onClick={() => {
                        setPathInputOpen(false);
                        setManualPath("");
                      }}
                    >
                      Cancel
                    </button>
                    <button
                      type="submit"
                      className="btn-primary btn-xs"
                      disabled={watchBusy || !manualPath.trim()}
                    >
                      {watchBusy ? "Adding…" : "Add"}
                    </button>
                  </div>
                </form>
              )}

              {watchError && (
                <div className="setting-row">
                  <div className="error-box" role="alert" style={{ width: "100%" }}>
                    <div className="error-box-header">
                      <span className="error-code">{watchError.code}</span>
                    </div>
                    <p className="error-message">{watchError.message}</p>
                  </div>
                </div>
              )}

              {watchedRoots.map((root) => {
                const isSelected = ignoreOpen && selectedIgnoreRoot === root.path;
                return (
                  <div key={root.path} className="setting-row watch-item-row">
                    <div className="setting-copy">
                      <div className="dir-file-top">
                        <strong>{root.name}</strong>
                        <span className="badge badge-muted">Folder</span>
                        <span className="badge badge-muted">
                          {root.indexedCount} indexed
                        </span>
                        {root.hasGitignore && (
                          <span
                            className="badge"
                            title={
                              root.gitignoreInheritedFrom
                                ? `Respects .gitignore from ${root.gitignoreInheritedFrom}`
                                : "Respects this project's .gitignore automatically"
                            }
                          >
                            .gitignore
                          </span>
                        )}
                        {!root.exists && (
                          <span className="status-pill failed">Missing</span>
                        )}
                      </div>
                      <span className="ignore-card-path" title={root.path}>
                        {root.path}
                      </span>
                    </div>
                    <div className="setting-control">
                      <button
                        type="button"
                        className={isSelected ? "btn-primary btn-xs" : "btn-secondary btn-xs"}
                        aria-expanded={isSelected}
                        disabled={!watcherAvailable}
                        onClick={() => handleOpenIgnoreForRoot(root.path)}
                      >
                        {root.coreignoreRuleCount > 0
                          ? `Ignore rules (${root.coreignoreRuleCount})`
                          : "Ignore rules"}
                      </button>
                      {removeWatchControl(root.path, root.name, "Stop watching (files stay on disk)",
                        "btn-secondary btn-xs watch-remove-btn", <CloseIcon />, root.indexedCount)}
                    </div>
                  </div>
                );
              })}

              {watchedFiles.map((entry) => (
                <div key={entry.path} className="setting-row watch-item-row">
                  <div className="setting-copy">
                    <div className="dir-file-top">
                      <strong>{entry.name}</strong>
                      <span className="badge badge-muted">File</span>
                      {entry.status && (
                        <span className={`status-pill ${statusPillTone(entry.status)}`}>
                          {entry.status}
                        </span>
                      )}
                      {!entry.exists && (
                        <span className="status-pill failed">Missing</span>
                      )}
                    </div>
                    <span className="ignore-card-path" title={entry.path}>
                      {entry.path}
                    </span>
                  </div>
                  <div className="setting-control">
                    {removeWatchControl(entry.path, entry.name, "Stop watching (file stays on disk)",
                      "btn-secondary btn-xs watch-remove-btn", <CloseIcon />)}
                  </div>
                </div>
              ))}
            </div>
          </section>
        )}

        {watcherAvailable && ignoreOpen && selectedIgnoreRoot && (
          <section className="settings-card" aria-label="Ignore rules">
            <div className="setting-rows">
              <div className="setting-row setting-row-column">
                <div className="ignore-card-head">
                  <div className="setting-copy">
                    <strong>Ignore rules (.coreignore)</strong>
                    <span className="ignore-card-path">
                      {ignoreRules?.path ?? `${selectedIgnoreRoot}/.coreignore`}
                    </span>
                  </div>
                  <div className="ignore-card-badges">
                    {ignoreRules && (
                      <span
                        className={
                          ignoreRules.exists && patternCount > 0
                            ? "badge"
                            : "badge badge-muted"
                        }
                      >
                        {patternCount > 0
                          ? `${patternCount} ${patternCount === 1 ? "rule" : "rules"}`
                          : ignoreRules.exists
                            ? "No active rules — defaults apply"
                            : "Not created yet — defaults apply"}
                      </span>
                    )}
                    {ignoreRules?.gitignore.exists && (
                      <span
                        className="badge badge-muted"
                        title={ignoreRules.gitignore.path}
                      >
                        {ignoreRules.gitignore.inheritedFrom
                          ? ".gitignore (repo) active"
                          : ".gitignore active"}
                      </span>
                    )}
                  </div>
                </div>
                <p className="ignore-card-hint">
                  Uses <code>.gitignore</code> syntax, one pattern per line. Excluded
                  files stay on disk and are only removed from Core&apos;s index.
                  Within each directory Core reads <code>.gitignore</code> first, then{" "}
                  <code>.coreignore</code>. Core always skips{" "}
                  <code>
                    {(ignoreRules?.defaults ?? [".git", ".venv", "__pycache__", "node_modules"]).join(", ")}
                  </code>
                  , hidden and temporary files.
                </p>

                {ignoreRules && ignoreRules.rules.length > 0 && (
                  <div className="ignore-rules-chips" aria-label="Active ignore rules">
                    {ignoreRules.rules.map((rule) => (
                      <span
                        key={`${rule.line}-${rule.pattern}`}
                        className={
                          rule.negated
                            ? "ignore-rule-chip is-negated"
                            : "ignore-rule-chip"
                        }
                      >
                        <code>{rule.pattern}</code>
                        <button
                          type="button"
                          className="ignore-rule-remove"
                          aria-label={`Remove rule ${rule.pattern}`}
                          title={
                            ignoreDirty
                              ? "Save or reset text edits first"
                              : "Remove this rule"
                          }
                          disabled={ignoreSaving || ignoreDirty}
                          onClick={() => void handleRemoveIgnoreRule(rule)}
                        >
                          <CloseIcon />
                        </button>
                      </span>
                    ))}
                  </div>
                )}

                {ignoreLoading && !ignoreRules ? (
                  <p className="result-count">Loading ignore rules…</p>
                ) : (
                  <textarea
                    className="field-textarea ignore-textarea"
                    aria-label="Ignore rules"
                    rows={6}
                    spellCheck={false}
                    placeholder={IGNORE_PLACEHOLDER}
                    value={ignoreDraft}
                    disabled={ignoreSaving}
                    onChange={(event) => setIgnoreDraft(event.target.value)}
                  />
                )}
                {ignoreError && (
                  <div className="error-box" role="alert">
                    <div className="error-box-header">
                      <span className="error-code">{ignoreError.code}</span>
                    </div>
                    <p className="error-message">{ignoreError.message}</p>
                  </div>
                )}
                <div className="ignore-card-footer">
                  <span className="ignore-card-hint">
                    Matching files leave the index immediately. Newly allowed files
                    queue for indexing.
                  </span>
                  <div className="editor-actions">
                    {ignoreError && (
                      <button
                        type="button"
                        className="btn-secondary btn-xs"
                        disabled={ignoreLoading || ignoreSaving}
                        onClick={() => void loadIgnoreRules(selectedIgnoreRoot)}
                      >
                        Discard edits and reload
                      </button>
                    )}
                    {ignoreDirty && ignoreRules && (
                      <button
                        type="button"
                        className="btn-secondary btn-xs"
                        disabled={ignoreSaving}
                        onClick={() => setIgnoreDraft(ignoreRules.content)}
                      >
                        Reset
                      </button>
                    )}
                    <button
                      type="button"
                      className="btn-primary btn-xs"
                      disabled={!ignoreDirty || ignoreSaving || ignoreLoading}
                      onClick={() => void handleSaveIgnore()}
                    >
                      {ignoreSaving ? "Saving…" : "Save rules"}
                    </button>
                  </div>
                </div>
              </div>
            </div>
          </section>
        )}

        <FileConnections />

        <section className="toolbar-row" aria-label="Filter indexed files">
          <div className="toolbar-left">
            <label className="search-field" htmlFor="files-search">
              <SearchIcon />
              <input
                id="files-search"
                type="search"
                placeholder="Filter by file name or path…"
                autoComplete="off"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
              />
              {query && (
                <button
                  type="button"
                  className="search-clear"
                  aria-label="Clear search"
                  onClick={() => setQuery("")}
                >
                  <CloseIcon />
                </button>
              )}
            </label>

            <div
              className="filter-pills"
              role="tablist"
              aria-label="File status"
            >
              {(["all", "indexed", "pending", "failed", "ignored"] as FileStatusFilter[]).map(
                (filter) => (
                  <button
                    key={filter}
                    type="button"
                    role="tab"
                    aria-selected={statusFilter === filter}
                    className={
                      statusFilter === filter ? "pill is-active" : "pill"
                    }
                    onClick={() => setStatusFilter(filter)}
                  >
                    {filter === "all"
                      ? "All"
                      : filter === "ignored"
                        ? ignoredTotal > 0
                          ? `Ignored (${ignoredTotal})`
                          : "Ignored"
                        : filter.charAt(0).toUpperCase() + filter.slice(1)}
                  </button>
                ),
              )}
            </div>
          </div>

          <span className="result-count" aria-live="polite">
            {statusFilter === "ignored"
              ? query.trim()
                ? `${visibleIgnored.length} of ${ignoredTotal} ignored`
                : `${ignoredTotal} ${ignoredTotal === 1 ? "ignored item" : "ignored items"}`
              : query.trim()
                ? `${visibleFiles.length} of ${files.length} loaded`
                : `${total} ${total === 1 ? "file" : "files"}`}
          </span>
        </section>

        {statusFilter === "ignored" ? (
          <>
            {ignoredError && (
              <div className="error-box" role="alert">
                <div className="error-box-header">
                  <span className="error-code">{ignoredError.code}</span>
                </div>
                <p className="error-message">{ignoredError.message}</p>
              </div>
            )}

            {ignoredLoading && !ignoredList && !ignoredError && (
              <p className="result-count">Scanning ignored files…</p>
            )}

            {!ignoredLoading && !ignoredError && visibleIgnored.length === 0 && (
              <div className="empty-state">
                <WorkspaceIcon name="folders" />
                <h3>
                  {query.trim() ? "No matching ignored items" : "No ignored files or folders"}
                </h3>
                <p>
                  {query.trim()
                    ? "Try a different name, path, or rule pattern."
                    : "Files and folders excluded by .coreignore or .gitignore appear here so you can bring them back to tracking anytime."}
                </p>
              </div>
            )}

            {visibleIgnored.length > 0 && (
              <div className="indexed-files-list" role="list">
                {visibleIgnored.map((item) => (
                  <div key={`${item.kind}:${item.path}`} className="dir-file-card" role="listitem">
                    <div className="dir-file-main">
                      <div className="dir-file-top">
                        <h2 className="dir-file-name">
                          {item.kind === "dir" ? `${item.name}/` : item.name}
                        </h2>
                        <span className="badge badge-muted">
                          {item.kind === "dir" ? "Folder" : "File"}
                        </span>
                        <span
                          className={
                            item.source === ".coreignore" ? "badge" : "badge badge-muted"
                          }
                          title={item.sourcePath}
                        >
                          {item.source}
                        </span>
                      </div>
                      <p className="dir-file-path" title={item.path}>
                        {item.path}
                      </p>
                      <p className="ignore-card-hint">
                        Rule: <code>{item.pattern}</code>
                      </p>
                    </div>
                    <div className="dir-file-meta">
                      <button
                        type="button"
                        className="btn-secondary btn-xs ignore-unignore-btn"
                        disabled={ignoreSaving || unignoringPath === item.path}
                        title={
                          item.source === ".coreignore"
                            ? "Remove from ignored and start tracking"
                            : "Allow in .coreignore and start tracking"
                        }
                        onClick={() => void handleUnignore(item)}
                      >
                        <CloseIcon />
                        <span>{unignoringPath === item.path ? "Restoring…" : "Track"}</span>
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            )}

            {ignoredList?.truncated && (
              <p className="result-count" style={{ textAlign: "center" }}>
                Showing the first {ignoredList.total} ignored entries.
              </p>
            )}
          </>
        ) : (
          <>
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
                    onClick={() => void loadPage(0, statusFilter)}
                  >
                    Retry
                  </button>
                </div>
              </div>
            )}

            {loading && files.length === 0 && !error && (
              <p className="result-count">Loading indexed files…</p>
            )}

            {!loading && !error && visibleFiles.length === 0 && (
              <div className="empty-state">
                <WorkspaceIcon name="folders" />
                <h3>
                  {query.trim() ? "No matching files" : "No indexed files yet"}
                </h3>
                <p>
                  {query.trim()
                    ? "Try a different file name or switch back to All."
                    : "Add folders or files above and Core will index supported documents automatically."}
                </p>
              </div>
            )}

            {visibleFiles.length > 0 && (
              <div className="indexed-files-list" role="list">
                {visibleFiles.map((file) => {
                  const sizeLabel = formatFileSize(file.size);
                  const modifiedLabel = formatDateTime(file.modified_at);
                  const ownerRoot = findOwnerRoot(watchedRoots, file.path);
                  const isDirectFile = watchedFiles.some((entry) => entry.path === file.path);
                  return (
                    <div key={file.id} className="dir-file-card" role="listitem">
                      <div className="dir-file-main">
                        <div className="dir-file-top">
                          <h2 className="dir-file-name">{file.name}</h2>
                          <span
                            className={`status-pill ${statusPillTone(file.status)}`}
                          >
                            {file.status}
                          </span>
                        </div>
                        <p className="dir-file-path" title={file.path}>
                          {file.path}
                        </p>
                        {file.error && (
                          <p className="dir-file-error">{file.error}</p>
                        )}
                      </div>
                      <div className="dir-file-meta">
                        <span className="badge badge-muted">
                          {file.chunks} {file.chunks === 1 ? "chunk" : "chunks"}
                        </span>
                        {sizeLabel && <span>{sizeLabel}</span>}
                        {modifiedLabel && <span>{modifiedLabel}</span>}
                        {ownerRoot ? (
                          <button
                            type="button"
                            className="btn-secondary btn-xs"
                            disabled={
                              ignoreSaving ||
                              ignoreDirty ||
                              ignoringPath === file.path
                            }
                            title={
                              ignoreDirty
                                ? "Save or reset open ignore rule edits first."
                                : "Exclude from tracking via .coreignore"
                            }
                            onClick={() => void handleIgnoreFile(file, ownerRoot)}
                          >
                            {ignoringPath === file.path ? "Ignoring…" : "Ignore"}
                          </button>
                        ) : isDirectFile ? (
                          removeWatchControl(file.path, file.name, "Stop watching this file (keeps it on disk)",
                            "btn-secondary btn-xs", removingWatch === file.path ? "Removing…" : "Stop tracking")
                        ) : null}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}

            {files.length < total && (
              <div style={{ display: "flex", justifyContent: "center" }}>
                <button
                  type="button"
                  className="btn-secondary"
                  disabled={loading || loadingMore}
                  onClick={() => void loadPage(files.length, statusFilter)}
                >
                  {loadingMore
                    ? "Loading more…"
                    : `Load more (${files.length} / ${total})`}
                </button>
              </div>
            )}
          </>
        )}
      </main>
    </>
  );
}
