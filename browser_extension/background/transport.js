export const DELIVERY_ALARM = "secondbrain-delivery";
// The backend refused this record itself (invalid, too large, or conflicting with a stored one):
// retrying cannot succeed, and a record stuck at the head of the FIFO would block every later
// capture, as one Outlook record did while the backend did not know its host yet. Other failures
// (offline, timeouts, 5xx, 403/404 from a misconfigured URL) affect every record and are retried.
export const PERMANENT_STATUSES = new Set([400, 409, 413, 422]);


export function createTransport(queue, getUrl, fetchRequest = globalThis.fetch) {
  let running;
  let requested = false;

  async function deliver() {
    while (requested) {
      requested = false;
      while (getUrl()) {
        const entry = await queue.peek();
        if (!entry) break;
        try {
          const response = await fetchRequest(getUrl(), {
            method: "POST",
            headers: { "Content-Type": "application/json", "X-Second-Brain": "browser-extension" },
            body: JSON.stringify(entry.event),
            credentials: "omit",
            redirect: "error",
            signal: AbortSignal.timeout(15_000),
          });
          if (!response.ok && PERMANENT_STATUSES.has(response.status)) {
            const detail = typeof response.text === "function" ? await response.text().catch(() => "") : "";
            await queue.reject(entry.event.id, `Backend refused the record: HTTP ${response.status} ${detail}`);
            continue;
          }
          if (!response.ok) throw new Error(`Backend returned HTTP ${response.status}`);
          const receipt = await response.json();
          if (receipt.ok !== true || receipt.id !== entry.event.id) {
            throw new Error("Backend did not acknowledge this event ID");
          }
          await queue.acknowledge(entry.event.id);
        } catch (error) {
          await queue.markFailure(entry.event.id, error.message);
          requested = false;
          return;
        }
      }
    }
  }

  function kick() {
    requested = true;
    running ??= deliver().finally(() => { running = undefined; });
    return running;
  }

  return { kick };
}
