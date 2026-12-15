import { useState } from "react";
import { status, type BackendError, type Status } from "./backend";
import "./App.css";

function App() {
  const [result, setResult] = useState<Status | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  async function readStatus() {
    setLoading(true);
    setError("");
    try {
      setResult(await status());
    } catch (cause) {
      const failure = cause as BackendError;
      setError(`${failure.code ?? "error"}: ${failure.message ?? String(cause)}`);
    } finally {
      setLoading(false);
    }
  }

  return (
    <main className="container">
      <h1>Local Second Brain</h1>
      <p>Read the current database status from the Python backend.</p>
      <button onClick={readStatus} disabled={loading}>
        {loading ? "Loading…" : "Get backend status"}
      </button>
      {error && <p role="alert">{error}</p>}
      {result && <pre aria-live="polite">{JSON.stringify(result, null, 2)}</pre>}
    </main>
  );
}

export default App;
