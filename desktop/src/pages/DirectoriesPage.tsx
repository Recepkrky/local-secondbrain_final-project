import { useCallback, useEffect, useMemo, useState } from "react";
import {
  getIgnoreRules,
  listFiles,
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

interface DirectoriesPageProps {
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

export function DirectoriesPage({
  topbar,
  fileEventVersion,
  onNotify,
}: DirectoriesPageProps) {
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

  const loadPage = useCallback(
    async (offset: number, filter: FileStatusFilter) => {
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
        setTotal(response.total);
        setFiles((prev) =>
          append ? [...prev, ...response.files] : response.files,
        );
      } catch (cause) {
        setError(toBackendError(cause));
      } finally {
        if (append) {
          setLoadingMore(false);
        } else {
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
    if (ignoreSaving) {
      return;
    }
    setIgnoreSaving(true);
    setIgnoreError(null);
    try {
      const saved = await setIgnoreRules(ignoreDraft);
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
      const current = ignoreRules ?? (await getIgnoreRules());
      const pattern = toIgnorePattern(relPath);
      const existingLines = current.content.split(/\r?\n/);
      const nextContent = existingLines.includes(pattern)
        ? current.content
        : current.content && !current.content.endsWith("\n")
          ? `${current.content}\n${pattern}\n`
          : `${current.content}${pattern}\n`;
      const saved = await setIgnoreRules(nextContent);
      setIgnoreRulesState(saved);
      setIgnoreDraft(saved.content);
      onNotify(`Ignored "${file.name}" — removed from index.`);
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
        pageTitle="Virtual directories"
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
                  Always ignored:{" "}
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
                    Matching indexed files are removed right away; newly allowed files
                    queue for indexing.
                  </span>
                  <div className="editor-actions">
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
          <div className="directories-list" role="list">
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

        {!query.trim() && files.length < total && (
          <div style={{ display: "flex", justifyContent: "center" }}>
            <button
              type="button"
              className="btn-secondary"
              disabled={loadingMore}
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
