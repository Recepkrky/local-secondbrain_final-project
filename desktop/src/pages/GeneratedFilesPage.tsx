import { useEffect, useState } from "react";
import { request } from "../backend";
import { Topbar, type TopbarSharedProps } from "../components/Topbar";
import { toBackendError } from "../utils";

interface Draft {
  id: number;
  text: string;
  createdAt: string;
  sources: {text: string}[];
}

export function GeneratedFilesPage({topbar}: {topbar: TopbarSharedProps}) {
  const [drafts, setDrafts] = useState<Draft[]>([]);
  const [saved, setSaved] = useState<Record<number, string>>({});
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  async function run(id?: number) {
    setBusy(true);
    setError("");
    try {
      if (id !== undefined) {
        const {path} = await request<{path: string}>("assistance.save", {id});
        setSaved(prev => ({...prev, [id]: path}));
      } else {
        setDrafts((await request<{drafts: Draft[]}>("assistance.get")).drafts);
      }
    } catch (cause) {
      setError(toBackendError(cause).message);
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => { void run(); }, []);
  return <>
    <Topbar {...topbar} pageTitle="Generated files" actions={
      <button className="btn-secondary" disabled={busy} onClick={() => void run()}>Refresh</button>
    } />
    <main id="main" className="page-main">
      <p className="activity-intro">Review the ten latest AI drafts before saving Markdown in the watched folder’s generated directory. Look for indexed copies in Indexed files.</p>
      {error && <p role="alert" className="error-message">{error}</p>}
      {!drafts.length && !busy && !error && <div className="empty-state">
        <h3>No drafts yet</h3>
        <p>Enable Draft local recaps in Settings → Model &amp; memory. Core checks for new activity every two hours.</p>
      </div>}
      {drafts.map(d => <section key={d.id} className="settings-card">
        <div className="setting-row setting-row-column">
          <div className="setting-copy">
            <strong>AI recap · {new Date(d.createdAt).toLocaleString()}</strong>
            <p>{d.text}</p>
            <details><summary>Source activity</summary>{d.sources.map((s,i) => <p key={i}>{s.text}</p>)}</details>
            {saved[d.id] && <span role="status">Saved to {saved[d.id]}</span>}
          </div>
          <button className="btn-secondary btn-xs" disabled={busy || !!saved[d.id]}
            onClick={() => void run(d.id)}>Save Markdown</button>
        </div>
      </section>)}
    </main>
  </>;
}
