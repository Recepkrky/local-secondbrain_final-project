import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  getIgnoreRules,
  listFiles,
  request,
  setIgnoreRules,
  type BackendError,
  type IgnoreRules,
  type IndexedFile,
} from "../backend";
import { CloseIcon, RefreshIcon, SearchIcon, WorkspaceIcon } from "../components/Icons";
import { Topbar, type TopbarSharedProps } from "../components/Topbar";
import {
  formatDateTime,
  formatFileSize,
  statusPillTone,
  toBackendError,
} from "../utils";

const PAGE_SIZE = 100;

type FileStatusFilter = "all" | "indexed" | "pending" | "failed";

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

function relativeWatchPath(folder: string, filePath: string): string | null {
  const normalizedFolder = folder.replace(/\\/g, "/").replace(/\/+$/, "");
  const normalizedFile = filePath.replace(/\\/g, "/");
  const prefix = `${normalizedFolder}/`;
  return normalizedFile.startsWith(prefix)
    ? normalizedFile.slice(prefix.length)
    : null;
}

function toIgnorePattern(relPath: string): string {
  const escaped = relPath
    .replace(/([\\*?[])/g, "\\$1")
    .replace(/ +$/g, (spaces) => spaces.replace(/ /g, "\\ "));
  return `/${escaped}`;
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

  const [ignoreOpen, setIgnoreOpen] = useState(false);
  const [ignoreRules, setIgnoreRulesState] = useState<IgnoreRules | null>(null);
  const [ignoreDraft, setIgnoreDraft] = useState("");
  const [ignoreLoading, setIgnoreLoading] = useState(false);
  const [ignoreSaving, setIgnoreSaving] = useState(false);
  const [ignoreError, setIgnoreError] = useState<BackendError | null>(null);
  const [ignoringPath, setIgnoringPath] = useState<string | null>(null);

  const pageRequest = useRef(0);
  const loadPage = useCallback(
    async (offset: number, filter: FileStatusFilter) => {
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

  useEffect(() => {
    void loadPage(0, statusFilter);
  }, [statusFilter, fileEventVersion, loadPage]);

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

  const watchedFolder = topbar.backendStatus?.watching.folder;
  const ignoreDirty =
    ignoreRules !== null && ignoreDraft !== ignoreRules.content;
  const patternCount = useMemo(
    () => (ignoreRules ? countIgnorePatterns(ignoreRules.content) : 0),
    [ignoreRules],
  );

  const loadIgnoreRules = useCallback(async () => {
    setIgnoreLoading(true);
    setIgnoreError(null);
    try {
      const rules = await getIgnoreRules();
      setIgnoreRulesState(rules);
      setIgnoreDraft(rules.content);
    } catch (cause) {
      setIgnoreError(toBackendError(cause));
    } finally {
      setIgnoreLoading(false);
    }
  }, []);

  useEffect(() => {
    if (watchedFolder) {
      void loadIgnoreRules();
    } else {
      setIgnoreRulesState(null);
      setIgnoreDraft("");
      setIgnoreError(null);
    }
  }, [watchedFolder, loadIgnoreRules]);

  function handleToggleIgnorePanel() {
    const nextOpen = !ignoreOpen;
    setIgnoreOpen(nextOpen);
    if (nextOpen && !ignoreRules && !ignoreLoading && watchedFolder) {
      void loadIgnoreRules();
    }
  }

  async function handleSaveIgnore() {
    if (ignoreSaving || !ignoreRules) {
      return;
    }
    setIgnoreSaving(true);
    setIgnoreError(null);
    try {
      const saved = await setIgnoreRules(ignoreDraft, ignoreRules.content);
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

  async function handleIgnoreFile(file: IndexedFile, relPath: string) {
    if (ignoreSaving || ignoringPath || ignoreDirty) {
      return;
    }
    setIgnoringPath(file.path);
    setIgnoreError(null);
    try {
      const current = await getIgnoreRules();
      const pattern = toIgnorePattern(relPath);
      const existingLines = current.content.split(/\r?\n/);
      const nextContent = existingLines.includes(pattern)
        ? current.content
        : current.content && !current.content.endsWith("\n")
          ? `${current.content}\n${pattern}\n`
          : `${current.content}${pattern}\n`;
      const saved = await setIgnoreRules(nextContent, current.content);
      setIgnoreRulesState(saved);
      setIgnoreDraft(saved.content);
      onNotify(`Saved an ignore rule for "${file.name}". Nested rules can override it.`);
      void loadPage(0, statusFilter);
      void topbar.onRefreshStatus();
    } catch (cause) {
      setIgnoreError(toBackendError(cause));
      setIgnoreOpen(true);
    } finally {
      setIgnoringPath(null);
    }
  }

  return (
    <>
      <Topbar
        {...topbar}
        pageTitle="Indexed files"
        actions={
          <button
            type="button"
            className="btn-secondary"
            disabled={loading}
            onClick={() => {
              void loadPage(0, statusFilter);
              if (watchedFolder && !ignoreDirty) {
                void loadIgnoreRules();
              }
            }}
          >
            <RefreshIcon />
            <span>{loading ? "Refreshing…" : "Refresh"}</span>
          </button>
        }
      />

      <main id="main" className="page-main">
        {watchedFolder && (
          <div className="privacy-banner">
            <div className="privacy-banner-copy">
              <div className="privacy-icon">
                <WorkspaceIcon name="folders" />
              </div>
              <div>
                <strong>Watched directory</strong>
                <span>{watchedFolder}</span>
              </div>
            </div>
            <div className="privacy-banner-actions">
              <button
                type="button"
                className="btn-secondary btn-xs"
                aria-expanded={ignoreOpen}
                onClick={handleToggleIgnorePanel}
              >
                {patternCount > 0 ? `Ignore rules (${patternCount})` : "Ignore rules"}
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
        )}

        {watchedFolder && ignoreOpen && (
          <section className="settings-card" aria-label="Ignore rules">
            <div className="setting-rows">
              <div className="setting-row setting-row-column">
                <div className="ignore-card-head">
                  <div className="setting-copy">
                    <strong>Ignore rules (.coreignore)</strong>
                    <span className="ignore-card-path">
                      {ignoreRules?.path ?? `${watchedFolder}/.coreignore`}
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
                      <span className="badge badge-muted">.gitignore active</span>
                    )}
                  </div>
                </div>
                <p className="ignore-card-hint">
                  Uses <code>.gitignore</code> syntax, one pattern per line. Excluded
                  files stay on disk and are only removed from Core&apos;s index.
                  Later rules win. Within each directory Core reads .gitignore first,
                  then .coreignore. Deeper folders override earlier rules. Negation
                  requires an included parent folder. Core always skips{" "}
                  <code>
                    {(ignoreRules?.defaults ?? [".git", ".venv", "__pycache__", "node_modules"]).join(", ")}
                  </code>
                  , hidden and temporary files.
                </p>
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
                    {ignoreError && <button type="button" className="btn-secondary btn-xs"
                      disabled={ignoreLoading || ignoreSaving} onClick={() => void loadIgnoreRules()}>
                      Discard edits and reload
                    </button>}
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
              {(["all", "indexed", "pending", "failed"] as FileStatusFilter[]).map(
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
                      : filter.charAt(0).toUpperCase() + filter.slice(1)}
                  </button>
                ),
              )}
            </div>
          </div>

          <span className="result-count" aria-live="polite">
            {query.trim()
              ? `${visibleFiles.length} of ${files.length} loaded`
              : `${total} ${total === 1 ? "file" : "files"}`}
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
                : "Files placed in your watched folder appear here automatically once indexed."}
            </p>
          </div>
        )}

        {visibleFiles.length > 0 && (
          <div className="indexed-files-list" role="list">
            {visibleFiles.map((file) => {
              const sizeLabel = formatFileSize(file.size);
              const modifiedLabel = formatDateTime(file.modified_at);
              const relPath = watchedFolder
                ? relativeWatchPath(watchedFolder, file.path)
                : null;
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
                    {relPath && (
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
                            : `Add /${relPath} to .coreignore`
                        }
                        onClick={() => void handleIgnoreFile(file, relPath)}
                      >
                        {ignoringPath === file.path ? "Ignoring…" : "Ignore"}
                      </button>
                    )}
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
      </main>
    </>
  );
}
