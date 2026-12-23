import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import ForceGraph2D, { type ForceGraphMethods } from "react-force-graph-2d";
import { useFileIndex } from "./useFileIndex";
import { request } from "../backend";
import { Topbar, type TopbarSharedProps } from "../components/Topbar";
import { toBackendError } from "../utils";
import "./FilesPage.css";
import { FileBrowserView, type BrowserEntry } from "./FileBrowserView";

type FileNode = {id: number; name: string; path: string; status: string; x?: number; y?: number};
type Edge = {created_by: "User" | "AI"; passages: boolean; source: number | FileNode; target: number | FileNode; decision: string; explanation: string | null; versions: string[]};
type Snapshot = {files: FileNode[]; links: Edge[]; blocked: Edge[]};
const id = (value: number | FileNode) => typeof value === "number" ? value : value.id;

function Passages({edge}: {edge: Edge}) {
  const [text, setText] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  async function read() {
    setLoading(true);
    try {
      const result = await request<{passages: string[]}>("links.passages",
        {source: id(edge.source), target: id(edge.target), versions: edge.versions});
      setText(result.passages); setError("");
    } catch (e) { setError(toBackendError(e).message); }
    finally { setLoading(false); }
  }
  return <details onToggle={e => {if(e.currentTarget.open && !loading && !text.length) void read();}}>
    <summary>Supporting passages</summary>
    {loading && <p role="status">Loading passages…</p>}
    {error && <p role="alert">{error}</p>}
    {text.map((t,i) => <blockquote key={i}>{t}</blockquote>)}
  </details>;
}

export function FilesPage({initialFile, topbar, nodeSize, gravity, onNotify, fileEventVersion}: {
  initialFile?: {id: number; path: string}; onNotify: (message: string) => void; fileEventVersion: number; topbar: TopbarSharedProps; nodeSize: number; gravity: number}) {
  const [data, setData] = useState<Snapshot>({files: [], links: [], blocked: []});
  const [view, setView] = useState<"graph" | "list">("list");
  const [revision, setRevision] = useState(0);
  const [findRequest, setFindRequest] = useState(0);
  const [requestedPath, setRequestedPath] = useState<string | undefined>(initialFile?.path);
  const [picked, setPicked] = useState<BrowserEntry | null>(null);
  const [selected, setSelected] = useState<number | undefined>(initialFile?.id);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [width, setWidth] = useState(600);
  const host = useRef<HTMLDivElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const graph = useRef<ForceGraphMethods<FileNode, Edge> | undefined>(undefined);
  const refresh = useCallback(async () => {
    setBusy(true);
    try { setData(await request<Snapshot>("files.graph")); setRevision(value => value + 1); setError(""); }
    catch (e) { setError(toBackendError(e).message); }
    finally { setBusy(false); }
  }, []);
  useEffect(() => { void refresh(); }, [refresh, fileEventVersion]);
  const index = useFileIndex({
    topbar, fileEventVersion, onNotify, indexing: false,
    onChange: () => { void refresh(); void topbar.onRefreshStatus(); },
  });
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "f") {
        e.preventDefault(); setView("list"); setRequestedPath(undefined); setFindRequest(value => value + 1);
      }
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, []);
  useEffect(() => {
    if (!host.current) return;
    const observer = new ResizeObserver(entries => setWidth(Math.max(240, entries[0].contentRect.width)));
    observer.observe(host.current);
    return () => observer.disconnect();
  }, [view]);
  const nodes = useMemo(() => data.files.map(f => ({...f})), [data.files]);
  const graphData = useMemo(() => ({nodes, links: data.links.map(l => ({...l}))}), [nodes, data.links]);
  useEffect(() => {
    if (view !== "graph" || !graph.current) return;
    graph.current.d3Force("center", null);
    for (const [axis, coordinate] of [["x", "x"], ["y", "y"]] as const) {
      // Custom d3-compatible force attracts nodes toward the center.
      let particles: FileNode[] = [];
      const force = (alpha: number) => {
        for (const particle of particles) {
          const n = particle as FileNode & {vx: number; vy: number};
          if (coordinate === "x") n.vx = (n.vx || 0) - (n.x || 0) * gravity * .002 * alpha;
          else n.vy = (n.vy || 0) - (n.y || 0) * gravity * .002 * alpha;
        }
      };
      force.initialize = (next: FileNode[]) => { particles = next; };
      graph.current.d3Force(axis, force);
    }
    graph.current.d3ReheatSimulation();
  }, [gravity, view, graphData]);
  const names = new Map(data.files.map(f => [f.id, f]));
  const file = names.get(selected!) || picked;
  const selectEntry = useCallback((entry: BrowserEntry | null) => {
    setPicked(entry); setSelected(data.files.find(file => file.path === entry?.path)?.id);
  }, [data.files]);
  const connected = data.links.filter(l => id(l.source) === selected || id(l.target) === selected);
  const blocked = data.blocked.filter(l => id(l.source) === selected || id(l.target) === selected);
  const unavailable = new Set([...connected, ...blocked].flatMap(l => [id(l.source), id(l.target)]));
  async function create(target: number) {
    setBusy(true);
    try { await request("links.create", {source:selected, target}); await refresh(); }
    catch (e) { setError(toBackendError(e).message); }
    finally { setBusy(false); }
  }
  async function decide(edge: Edge, decision: string) {
    setBusy(true);
    try { await request("links.decide", {source:id(edge.source), target:id(edge.target), versions:edge.versions, decision}); await refresh(); }
    catch (e) { setError(toBackendError(e).message); }
    finally { setBusy(false); }
  }
  return <><Topbar {...topbar} /><main id="main" className="file-network">
    <header className="network-header"><div>
      <h1>Files</h1><p>{data.files.filter(f => f.status === "indexed").length} indexed files · {data.links.length} {data.links.length === 1 ? "relationship" : "relationships"}</p></div>
      <div className="network-controls">
        <button className="btn-secondary" disabled={busy} onClick={() => {
          void refresh(); index.refreshIndex(); void topbar.onRefreshStatus();
        }}>{busy ? "Loading…" : "Refresh"}</button>
        <button className="btn-secondary" aria-expanded={index.managing}
          onClick={() => index.setManaging(open => !open)}>{index.managing ? "Close management" : "Manage"}</button>
        <details className="files-add" onBlur={e => {
          if (!e.currentTarget.contains(e.relatedTarget)) e.currentTarget.open = false;
        }} onKeyDown={e => { if (e.key === "Escape") e.currentTarget.open = false; }}>
          <summary className="btn-primary">+ Add</summary>
          <div onClick={e => { e.currentTarget.parentElement?.removeAttribute("open"); }}>
            <button disabled={!index.canAdd} onClick={index.addFolder}>Add folder</button>
            <button disabled={!index.canAdd} onClick={index.addFile}>Add file</button>
            {!index.canAdd && <small>Check watcher status in Manage.</small>}
          </div>
        </details>
      </div>
    </header>
    {index.management}
    <div className="files-views" role="group" aria-label="File view">
      {(["list", "graph"] as const).map(mode =>
        <button key={mode} aria-pressed={view === mode} onClick={() => {
          setFindRequest(0); setView(mode);
        }}>{mode === "list" ? "List" : "Graph"}</button>)}
    </div>
    {error && <p role="alert" className="error-message">{error}</p>}
    <div className="network-layout"><section className="network-content" aria-label="Files">
      {view === "graph" ? <>
        <div className="network-legend"><span>Blue · Linked by you</span><span>Gray · Linked by AI</span>
          <button className="btn-secondary btn-xs" onClick={() => graph.current?.zoomToFit(400, 45)}>Fit all files</button></div>
        <div ref={host} className="network-canvas" role="img" aria-label="Interactive file graph. Switch to List for keyboard access to every file and relationship.">
          {data.files.length > 0 && <ForceGraph2D<FileNode, Edge> ref={graph} width={width} height={560}
            graphData={graphData} nodeRelSize={nodeSize} nodeLabel={n => n.name.replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]!))} nodeColor={n => n.id === selected ? "#123faa" : "#2563eb"}
            nodeVal={n => n.id === selected ? 7 : 3} linkColor={l => l.created_by === "User" ? "#2563eb" : "#8b98ab"}
            linkLineDash={l => l.created_by === "AI" ? [3, 3] : []} linkWidth={1}
            cooldownTicks={80} onEngineStop={() => graph.current?.zoomToFit(400, 45)}
            onNodeClick={n => {setPicked(null); setSelected(n.id);}} onLinkClick={l => {setPicked(null); setSelected(id(l.source));}}
            nodeCanvasObjectMode={() => "after"} nodeCanvasObject={(n, ctx, scale) => {
              if (scale < 1.2 && n.id !== selected) return;
              ctx.font = `${11 / scale}px sans-serif`; ctx.fillStyle = "#64748b";
              ctx.fillText(n.name, (n.x || 0) + 5, (n.y || 0) + 3);
            }} />}
        </div>
        <p className="network-help">Select a file to inspect its connections. Drag to move files, scroll to zoom. List view supports keyboard navigation and Ctrl+F.</p>
      </> : <FileBrowserView files={data.files} revision={revision} searchRef={search} requestedPath={requestedPath}
        ignoreControl={index.ignoreControl} findRequest={findRequest} onSelect={selectEntry} />}
      {view === "graph" && !busy && data.files.length === 0 && <p>No indexed files yet. List view shows your watched folders and files.</p>}
    </section><aside className="network-detail" aria-label="Selected file details">
      {file ? <><h2>{file.name}</h2><p className="network-path">{file.path}</p><p>{"status" in file ? file.status : "Not indexed"}</p>
        {view === "graph" && <button className="btn-secondary" onClick={() => {setRequestedPath(file.path); setView("list");}}>Open file</button>}
        <h3>Connections · {connected.length}</h3>
        {selected && names.get(selected)?.status === "indexed" && <form key={selected} onSubmit={event => {
          event.preventDefault();
          void create(Number(new FormData(event.currentTarget).get("target")));
        }}>
          <select className="modal-input" name="target" aria-label="File to link" required defaultValue="">
            <option value="" disabled>Choose another file…</option>
            {data.files.filter(f => f.status === "indexed" && f.id !== selected && !unavailable.has(f.id))
              .map(f => <option key={f.id} value={f.id}>{f.name} · {f.path}</option>)}
          </select>
          <button className="btn-secondary btn-xs" disabled={busy}>Link files</button>
        </form>}
        {blocked.map(l => <article key={id(l.source)+"-"+id(l.target)}>
          <p>Blocked · {names.get(id(l.source) === selected ? id(l.target) : id(l.source))?.path}</p>
          <button className="btn-secondary btn-xs" disabled={busy} onClick={() => void decide(l,"unblock")}>Allow linking again</button>
        </article>)}
        {connected.length === 0 && <p>No validated relationships yet. This file stays visible in the graph.</p>}
        {connected.map(l => <article key={id(l.source)+"-"+id(l.target)}><button className="btn-secondary" onClick={() => {
          const next = names.get(id(l.source) === selected ? id(l.target) : id(l.source));
          if (next) {setPicked(null); setSelected(next.id); setRequestedPath(next.path); setView("list");}
        }}>
          {names.get(id(l.source) === selected ? id(l.target) : id(l.source))?.name}</button>
          <p>{l.explanation || "No explanation recorded."}</p><small>{l.created_by === "User" ? "Linked by you" : "Linked by AI"}</small>
          {l.passages && <Passages key={l.versions.join("-")} edge={l} />}
          <div className="network-controls">
            <button disabled={busy} className="btn-secondary btn-xs" onClick={() => void decide(l, "unlink")}>Unlink</button>
            <button disabled={busy} className="btn-secondary btn-xs" onClick={() => void decide(l, "rejected")}>Never link these files</button>
          </div>
        </article>)}</> : <><h2>Explore your files</h2><p>Open a folder to browse its contents. Select a file to read it and inspect its connections.</p><p>Every indexed file appears, including files with no connections.</p></>}
    </aside></div>
  </main></>;
}
