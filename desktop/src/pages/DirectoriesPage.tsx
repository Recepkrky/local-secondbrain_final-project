import { useCallback, useEffect, useMemo, useState } from "react";
import { listFiles, type BackendError, type IndexedFile } from "../backend";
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
}

export function DirectoriesPage({
  topbar,
  fileEventVersion,
}: DirectoriesPageProps) {
  const [files, setFiles] = useState<IndexedFile[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<BackendError | null>(null);
  const [statusFilter, setStatusFilter] = useState<FileStatusFilter>("all");
  const [query, setQuery] = useState("");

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
            onClick={() => void loadPage(0, statusFilter)}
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
            {topbar.backendStatus?.watching.state && (
              <span
                className={`status-pill ${statusPillTone(topbar.backendStatus.watching.state)}`}
              >
                {topbar.backendStatus.watching.state}
              </span>
            )}
          </div>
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
