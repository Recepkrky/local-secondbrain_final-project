import { useEffect, useState } from "react";
import { request } from "../backend";

type Choice = { provider: string; model: string };
type Listing = { selection: Choice; models: {name: string; usable: boolean; reason: string}[]; ollamaError: string | null };

export function ModelSelector() {
  const [data, setData] = useState<Listing | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function reload() {
    setBusy(true);
    try { setData(await request<Listing>("models.list")); setError(""); }
    catch (e) { setError(String((e as Error).message || e)); }
    finally { setBusy(false); }
  }
  useEffect(() => { void reload(); }, []);
  async function select(value: string) {
    setBusy(true);
    try {
      const choice = value === "" ? {provider: "builtin", model: ""} : {provider: "ollama", model: value};
      await request("models.select", choice);
      setData(d => d ? {...d, selection: choice} : d);
      setError("");
    } catch (e) { setError(String((e as Error).message || e)); }
    finally { setBusy(false); }
  }
  return <div className="settings-section">
    <div className="section-intro"><h2>Generation model</h2><p>Gemma 4 E2B is the default. Pull a local model with Ollama, then refresh this list. Changes apply to subsequent generation requests.</p></div>
    <div className="section-body">
      <select aria-label="Generation model" className="field-select" disabled={busy || !data}
        value={data?.selection.provider === "ollama" ? data.selection.model : ""}
        onChange={e => void select(e.target.value)}>
        <option value="">Gemma 4 E2B · Built in</option>
        {data?.selection.provider === "ollama" && !data.models.some(m => m.name === data.selection.model) &&
          <option value={data.selection.model}>{data.selection.model} · Unavailable</option>}
        {data?.models.map(m => <option key={m.name} value={m.name} disabled={!m.usable}>{m.name}{m.usable ? "" : " · " + m.reason}</option>)}
      </select>
      <button className="btn-secondary" disabled={busy} onClick={() => void reload()}>{busy ? "Checking…" : "Refresh Ollama models"}</button>
      {(error || data?.ollamaError) && <p role="status">{error || data?.ollamaError}</p>}
    </div>
  </div>;
}
