import { useEffect, useState } from "react";
import { request } from "../backend";
import { toBackendError } from "../utils";

interface Runtime {
  resources: {
    device: "unloaded" | "cpu" | "gpu-offload";
    rssMiB: number;
    availableMiB: number;
    estimatedKVMiB: number;
    reserveMiB: number;
    optionalAllowed: boolean;
    gpuFreeMiB: number | null;
    gpuMemoryMiB: number | null;
    gpuUtilization: number | null;
  };
  jobs: {id: string; key: string; state: string; progress: string; error?: string}[];
}

export function RuntimeSettings() {
  const [runtime, setRuntime] = useState<Runtime>();
  const [error, setError] = useState("");
  const memory = runtime?.resources;

  async function reload() {
    try {
      setRuntime(await request<Runtime>("jobs.status"));
      setError("");
    } catch (reason) {
      setError(toBackendError(reason).message);
    }
  }
  useEffect(() => { void reload(); }, []);

  return (
    <div className="settings-section">
      <div className="section-intro">
        <h2>Local processing</h2>
        <p>Chat runs first. A running model call finishes before another starts.</p>
        <p>Start a chat message with <code>/tools </code> to let Core check files and index status.
          Web searches ask for approval before sending a query.</p>
      </div>
      <div className="settings-card">
        <div className="setting-rows">
          <div className="setting-row">
            <div className="setting-copy">
              <strong>{!memory ? "Model resources" : memory.device === "unloaded"
                ? "Model loads on first use" : memory.device === "gpu-offload"
                  ? "GPU offload enabled" : "CPU inference"}</strong>
              {memory && <span>RAM · {memory.rssMiB} MiB in use · {memory.availableMiB} MiB available ·
                {" "}{memory.estimatedKVMiB} MiB estimated context cache · {memory.reserveMiB} MiB reserve.
                {!memory.optionalAllowed && " Background jobs deferred."}</span>}
              {memory?.gpuMemoryMiB != null && <span>NVIDIA · {memory.gpuFreeMiB} of {memory.gpuMemoryMiB} MiB
                VRAM free · {memory.gpuUtilization}% device utilization</span>}
            </div>
            <button type="button" className="btn-secondary btn-xs" onClick={reload}>Refresh</button>
          </div>
          {error && <p role="alert" className="error-message">{error}</p>}
          {runtime?.jobs.slice(0, 8).map(j => (
            <div key={j.id} className="setting-row">
              <div className="setting-copy">
                <strong>{j.key} · {j.state}</strong>
                <span>{j.error || j.progress}</span>
              </div>
              {["running","queued","deferred"].includes(j.state) &&
                <button className="btn-secondary btn-xs" onClick={() => request("jobs.cancel", {id:j.id})
                  .then(reload).catch(e => setError(toBackendError(e).message))}>Cancel</button>}
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
