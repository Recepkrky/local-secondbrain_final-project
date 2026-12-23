import { useEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { request } from "../backend";
import { toBackendError } from "../utils";

export type BrowserEntry = {name: string; path: string; kind: "directory" | "file"; available: boolean; symlink?: boolean};
type IndexedFile = {id: number; name: string; path: string; status: string};
type Directory = {path: string | null; parent: string | null; breadcrumbs: {name: string; path: string}[];
  entries: BrowserEntry[]; total: number; nextOffset: number | null};
type Preview = {name: string; path: string; kind: "markdown" | "text" | "image" | "pdf" | "extracted" | "unsupported";
  text: string; url: string | null; size: number; truncated: boolean; message?: string};

function EntryIcon({directory}: {directory: boolean}) {
  return <svg viewBox="0 0 24 24" aria-hidden="true" className="browser-entry-icon" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round">
    {directory ? <path d="M3 7V5h6l2 2h10v13H3Z" /> : <><path d="M5 3h9l5 5v13H5Z" /><path d="M14 3v6h5M8 13h8M8 17h6" /></>}
  </svg>;
}

function Contents({preview, open}: {preview: Preview; open: (entry: BrowserEntry) => void}) {
  if (preview.kind === "image") return <img className="browser-image" src={preview.url!} alt={preview.name} />;
  if (preview.kind === "pdf") return <object className="browser-pdf" data={preview.url!} type="application/pdf" aria-label={preview.name}>
    <p>This PDF viewer is unavailable. <a href={preview.url!} download={preview.name}>Download a copy</a> to open it in your PDF reader.</p>
  </object>;
  if (preview.kind === "unsupported") return <p>{preview.message}</p>;
  if (preview.kind === "markdown") return <div className="browser-markdown"><Markdown remarkPlugins={[remarkGfm]} skipHtml
    components={{
      // Keep embedded images local. Remote images could contact a server just by opening a note.
      img: ({alt}) => <span className="browser-image-label">[Image: {alt || "embedded image"}]</span>,
      a: ({href, children}) => {
        if (!href) return <span>{children}</span>;
        if (/^https?:\/\//i.test(href)) return <a href={href} target="_blank" rel="noreferrer">{children}</a>;
        if (href.startsWith("#")) return <a href={href}>{children}</a>;
        if (/^[a-z][a-z\d+.-]*:/i.test(href) || href.startsWith("//")) return <span>{children}</span>;
        return <button className="browser-text-link" onClick={() => {
          try {
            const path = decodeURIComponent(href.split(/[?#]/)[0]);
            const parent = preview.path.slice(0, preview.path.lastIndexOf("/"));
            open({name: path.split("/").slice(-1)[0] || path, path: path.startsWith("/") ? path : `${parent}/${path}`, kind: "file", available: true});
          } catch { /* A malformed local link remains inert. */ }
        }}>{children}</button>;
      },
    }}>{preview.text}</Markdown></div>;
  return <>{preview.kind === "extracted" && <p className="browser-notice">Indexed text preview. Document layout and overlapping passages may differ from the original.</p>}
    <pre className="browser-text">{preview.text || "This file is empty."}</pre></>;
}

export function FileBrowserView({files, revision, searchRef, onSelect, requestedPath, findRequest, ignoreControl}: {
  ignoreControl: (entry: BrowserEntry) => ReactNode;
  files: IndexedFile[]; revision: number; findRequest: number; searchRef: RefObject<HTMLInputElement | null>;
  onSelect: (entry: BrowserEntry | null) => void; requestedPath?: string;
}) {
  const [path, setPath] = useState<string | null>(null);
  const [listing, setListing] = useState<Directory>();
  const [query, setQuery] = useState("");
  const [folderQuery, setFolderQuery] = useState("");
  const [opened, setOpened] = useState<BrowserEntry>();
  const [preview, setPreview] = useState<Preview>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [offset, setOffset] = useState(0);
  const [source, setSource] = useState(false);
  const heading = useRef<HTMLHeadingElement>(null);
  const focusHeading = useRef(false);
  const focusSearch = useRef(false);
  const open = (entry: BrowserEntry) => {
    setOpened(entry); onSelect(entry); setSource(false); setQuery("");
  };
  useEffect(() => {
    if (requestedPath) {
      setOpened({path: requestedPath, name: requestedPath.split("/").slice(-1)[0] || requestedPath, kind: "file", available: true});
      setSource(false);
    }
  }, [requestedPath]);
  useEffect(() => {
    if (findRequest > 0) {
      focusSearch.current = true;
      setOpened(undefined);
    }
  }, [findRequest]);
  useEffect(() => {
    if (!opened && focusSearch.current) {
      searchRef.current?.focus();
      focusSearch.current = false;
    }
  }, [opened, findRequest, searchRef]);
  // Folder queries are debounced so typing does not repeatedly scan a large directory.
  useEffect(() => { const timer = setTimeout(() => {setFolderQuery(query); setOffset(0);}, 180); return () => clearTimeout(timer); }, [query]);
  useEffect(() => {
    let current = true;
    setBusy(true); setError("");
    request<Directory>("files.browse", {path, offset, query: folderQuery}).then(result => {
      if (!current) return;
      setListing(previous => offset > 0 && previous?.path === result.path
        ? {...result, entries: [...previous.entries, ...result.entries]} : result);
      if (focusHeading.current) {heading.current?.focus(); focusHeading.current = false;}
    }).catch(cause => {if (current) {setError(toBackendError(cause).message); setListing(undefined);}})
      .finally(() => {if (current) setBusy(false);});
    return () => {current = false;};
  }, [path, offset, folderQuery, revision]);
  useEffect(() => {
    if (!opened) {setPreview(undefined); return;}
    let current = true;
    setPreview(undefined); setError("");
    request<Preview>("files.preview", {path: opened.path}).then(result => {
      if (current) {setPreview(result); heading.current?.focus();}
    }).catch(cause => {if (current) setError(toBackendError(cause).message);});
    return () => {current = false;};
  }, [opened, revision]);
  function navigate(next: string | null) {
    setOpened(undefined); setPreview(undefined); onSelect(null); setPath(next);
    setQuery(""); setFolderQuery(""); setOffset(0); focusHeading.current = true;
    requestAnimationFrame(() => heading.current?.focus());
  }
  const indexedPaths = new Map(files.map(file => [file.path, file.status]));
  const matches = query.trim() ? files.filter(file => file.name.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase())) : [];
  return <div className="file-browser">
    <nav aria-label="Folder breadcrumb" className="browser-breadcrumbs">
      <button onClick={() => navigate(null)} aria-current={!path && !opened ? "location" : undefined}>Watched locations</button>
      {listing?.breadcrumbs.map(crumb => <span key={crumb.path}><span aria-hidden="true">/</span><button onClick={() => navigate(crumb.path)} aria-current={path === crumb.path && !opened ? "location" : undefined}>{crumb.name}</button></span>)}
    </nav>
    {opened ? <section className="browser-preview" aria-label="File content">
      <div className="browser-preview-toolbar"><button className="btn-secondary btn-xs" onClick={() => navigate(listing?.path ?? null)}>Back to folder</button>
        {preview?.kind === "markdown" && <button className="btn-secondary btn-xs" aria-pressed={source} onClick={() => setSource(!source)}>{source ? "Formatted view" : "View Markdown source"}</button>}</div>
      <h2 ref={heading} tabIndex={-1}>{opened.name}</h2><p className="browser-file-path">{opened.path}</p>
      {!preview && !error && <p role="status">Loading file…</p>}
      {preview && <><p className="browser-file-meta">{new Intl.NumberFormat().format(preview.size)} bytes · Read only</p>
        {preview.truncated && <p role="status" className="browser-notice">Showing the first part of this file. The preview size is limited.</p>}
        {source ? <pre className="browser-text">{preview.text}</pre> : <Contents preview={preview} open={open} />}</>}
    </section> : <>
      <div className="browser-folder-toolbar"><h2 ref={heading} tabIndex={-1}>{path ? listing?.breadcrumbs.slice(-1)[0]?.name || "Folder" : "Watched locations"}</h2>
        {path && <button className="btn-secondary btn-xs" onClick={() => navigate(listing?.parent ?? null)}>Up one level</button>}</div>
      <label className="field-label" htmlFor="network-search">Find a file or folder · Ctrl+F</label>
      <input ref={searchRef} id="network-search" className="field-input" placeholder="Search names…" value={query} onChange={event => setQuery(event.target.value)} />
      <p className="browser-file-meta" role="status">{busy ? "Loading folder…" : `${listing?.total ?? 0} ${query ? "matching " : ""}${listing?.total === 1 ? "item" : "items"}${path ? " in this folder" : ""}`}</p>
      <ul className="network-file-list browser-entries" aria-label="Folder contents">{listing?.entries.map(entry => <li key={entry.path}>
        <button disabled={!entry.available || busy} onClick={() => entry.kind === "directory" ? navigate(entry.path) : open(entry)}>
          <EntryIcon directory={entry.kind === "directory"} /><span className="browser-entry-copy"><strong>{entry.name}</strong>
            <span>{!path && entry.path}{!entry.available ? " · Unavailable or outside watched locations" : entry.kind === "directory" ? (path ? "Folder" : " · Folder") : indexedPaths.has(entry.path) ? `${path ? "" : " · "}${indexedPaths.get(entry.path)}` : (path ? "Not indexed" : " · Not indexed")}{entry.symlink ? " · Shortcut" : ""}</span></span>
        </button>{path && ignoreControl(entry)}</li>)}</ul>
      {!busy && listing?.total === 0 && <p className="network-help">{query ? "No matching items in this folder." : path ? "This folder is empty." : "No watched locations. Use Add to choose a folder or file."}</p>}
      {listing?.nextOffset != null && <button className="btn-secondary" disabled={busy} onClick={() => setOffset(listing.nextOffset!)}>Show more items</button>}
      {query.trim() && <section className="browser-search-results" aria-label="Search across indexed files"><h3>Indexed files across all locations · {matches.length}</h3>
        <ul className="network-file-list">{matches.map(file => <li key={file.id}><button onClick={() => open({...file, kind: "file", available: true})}><strong>{file.name}</strong><span>{file.path}</span></button></li>)}</ul>
        {!matches.length && <p className="network-help">No indexed filenames match.</p>}</section>}
    </>}
    {error && <div role="alert" className="error-message"><p>{error}</p><button className="btn-secondary btn-xs" onClick={() => navigate(null)}>Return to watched locations</button></div>}
  </div>;
}
