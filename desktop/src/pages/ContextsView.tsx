import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import {
  request,
  confirmContext,
  contextSegments,
  listContexts,
  mergeContexts,
  moveSegment,
  onBackendEvent,
  refreshContexts,
  renameContext,
  type BackendError,
  type ContextList,
  type ContextSummary,
  type SegmentSummary,
} from "../backend";
import { hideContextsHint, loadContextsHintHidden } from "../storage";
import { toBackendError } from "../utils";
import { dayLabel, formatDuration } from "./activityFormat";

/** Which list of segments is open: a context's, or the ones not in a context yet. */
type ListKey = number | "unassigned";
type Segments = SegmentSummary[] | "loading" | BackendError;

const REFRESH_DELAY_MS = 800;

const METHOD_LABEL: Record<string, string> = {
  model: "AI goal match",
  rule: "Same resource",
  similarity: "Similar work",
  new: "Started it",
  user: "Moved by you",
};

const ANCHOR_LABEL: Record<string, string> = {
  folder: "Folder",
  repo: "Repository",
  doc: "Document",
  playlist: "Playlist",
};

function anchorLabel(anchor: string): string {
  const [kind, ...rest] = anchor.split(":");
  return `${ANCHOR_LABEL[kind] ?? kind}: ${rest.join(":")}`;
}

function clock(value: string | null): string {
  return value ? new Date(value).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" }) : "";
}

function plural(count: number, word: string): string {
  return `${count} ${word}${count === 1 ? "" : "s"}`;
}

interface ContextsViewProps {
  /** Incremented by the page's "Classify now" button. */
  refreshKey: number;
  onBusyChange: (busy: boolean) => void;
}

export function ContextsView({ refreshKey, onBusyChange }: ContextsViewProps) {
  const [list, setList] = useState<ContextList | null>(null);
  const [error, setError] = useState<BackendError | null>(null);
  const [open, setOpen] = useState<ListKey[]>([]);
  const [segments, setSegments] = useState<Record<string, Segments>>({});
  const [renaming, setRenaming] = useState<{ id: number; name: string } | null>(null);
  const [merging, setMerging] = useState<{ id: number; into: number } | null>(null);
  const [reviewStatus, setReviewStatus] = useState("");
  const [acting, setActing] = useState(false);
  const [hintHidden, setHintHidden] = useState(loadContextsHintHidden);
  const lastRefresh = useRef(refreshKey);
  const openRef = useRef<ListKey[]>([]);
  const unassignedRef = useRef<HTMLElement | null>(null);
  const timer = useRef<number | null>(null);
  openRef.current = open;

  const loadSegments = useCallback(async (key: ListKey) => {
    setSegments((current) => ({ ...current, [key]: current[key] ?? "loading" }));
    try {
      const result = await contextSegments(key === "unassigned" ? null : key);
      setSegments((current) => ({ ...current, [key]: result.segments }));
    } catch (reason) {
      setSegments((current) => ({ ...current, [key]: toBackendError(reason) }));
    }
  }, []);

  const reload = useCallback(async () => {
    try {
      const next = await listContexts();
      setList(next);
      setError(null);
      const known = new Set<ListKey>(["unassigned", ...next.contexts.map((context) => context.id)]);
      const still = openRef.current.filter((key) => known.has(key));
      setOpen(still);
      await Promise.all(still.map((key) => loadSegments(key)));
    } catch (reason) {
      setError(toBackendError(reason));
    }
  }, [loadSegments]);

  useEffect(() => {
    void reload();
    const unlisten = onBackendEvent((message) => {
      if (message.event === "contexts.updated") {
        if (timer.current !== null) {
          window.clearTimeout(timer.current);
        }
        timer.current = window.setTimeout(() => void reload(), REFRESH_DELAY_MS);
      }
    });
    return () => {
      if (timer.current !== null) {
        window.clearTimeout(timer.current);
      }
      void unlisten.then((stop) => stop());
    };
  }, [reload]);

  useEffect(() => {
    if (lastRefresh.current === refreshKey) {
      return;
    }
    lastRefresh.current = refreshKey;
    let cancelled = false;
    onBusyChange(true);
    setReviewStatus("");
    refreshContexts()
      .then(result => {
        if (cancelled || !result.review) return;
        const { corrected, created, assigned, unassigned, failed } = result.review;
        setReviewStatus(corrected + created + assigned + unassigned + failed === 0
          ? "No finished segments are waiting. Manual review skips the latest segment."
          : `Split ${corrected} · New contexts ${created} · Joined existing ${assigned} · Left unassigned ${unassigned}` +
            (failed ? ` · ${failed} could not be reviewed and will retry.` : ""));
      })
      .catch((reason) => !cancelled && setError(toBackendError(reason)))
      .finally(() => {
        onBusyChange(false);
        if (!cancelled) {
          void reload();
        }
      });
    return () => {
      cancelled = true;
    };
  }, [refreshKey, onBusyChange, reload]);

  const [editing, setEditing] = useState<{id?: number; name: string; description: string; remove?: boolean} | null>(null);
  const editor = editing && (
    <form className="settings-card context-card" onSubmit={event => {
      event.preventDefault();
      const method = editing.remove ? "delete" : editing.id ? "describe" : "create";
      void act(async () => {
        await request("contexts." + method, { id: editing.id, name: editing.name, description: editing.description });
        setEditing(null);
      });
    }}>
      <h3>{editing.remove ? "Delete " + editing.name + "?" : editing.id ? editing.name : "Create context"}</h3>
      {editing.remove ? <p>Activities and segments will be kept without a context.</p> : <>
        {!editing.id && <input className="field-input" aria-label="Context name" placeholder="Context name" required
          maxLength={120} value={editing.name} onChange={e => setEditing({...editing, name:e.target.value})} />}
        <textarea className="field-input" aria-label="Goal description" placeholder="What are you working towards?"
          rows={3} maxLength={500} value={editing.description} onChange={e => setEditing({...editing, description:e.target.value})} />
      </>}
      <div className="context-hint-actions">
        <button className="btn-secondary btn-xs" disabled={acting}>{editing.remove ? "Delete context" : "Save"}</button>
        <button className="btn-secondary btn-xs" type="button" disabled={acting} onClick={() => setEditing(null)}>Cancel</button>
      </div>
    </form>
  );

  const act = async (action: () => Promise<unknown>) => {
    setActing(true);
    try {
      await action();
      setError(null);
    } catch (reason) {
      setError(toBackendError(reason));
    } finally {
      setActing(false);
      await reload();
    }
  };

  const toggle = (key: ListKey) => {
    if (open.includes(key)) {
      setOpen(open.filter((other) => other !== key));
    } else {
      setOpen([...open, key]);
      void loadSegments(key);
    }
  };

  const submitRename = (event: FormEvent) => {
    event.preventDefault();
    if (renaming && renaming.name.trim()) {
      const { id, name } = renaming;
      setRenaming(null);
      void act(() => renameContext(id, name));
    }
  };

  const contexts = list?.contexts ?? [];
  const nameOf = (id: number) => contexts.find((context) => context.id === id)?.name ?? "this context";

  const segmentList = (key: ListKey) => {
    const value = segments[key];
    if (value === undefined || value === "loading") {
      return <p className="contexts-note">Loading segments…</p>;
    }
    if (!Array.isArray(value)) {
      return <p className="contexts-note is-error">{value.message}</p>;
    }
    if (value.length === 0) {
      return <p className="contexts-note">No segments.</p>;
    }
    return (
      <ol className="context-segments">
        {value.map((segment) => (
          <li key={segment.id} className="context-segment">
            <div className="context-segment-head">
              <time dateTime={segment.startedAt}>
                {dayLabel(new Date(segment.startedAt))} · {clock(segment.startedAt)}–{clock(segment.endedAt)}
              </time>
              <span className="activity-duration">{formatDuration(segment.seconds)}</span>
              {segment.status === "active" && <span className="badge badge-muted">In progress</span>}
              {segment.assignment.method && (
                <span className="activity-kind" title={segment.assignment.reason ?? undefined}>
                  {METHOD_LABEL[segment.assignment.method] ?? segment.assignment.method}
                </span>
              )}
              <select
                className="field-select context-segment-move"
                aria-label="Move this segment"
                value=""
                disabled={acting}
                onChange={(event) => {
                  const target = event.target.value;
                  if (target) {
                    void act(() => moveSegment(segment.id, target === "new" ? null : Number(target)));
                  }
                }}
              >
                <option value="">Move to…</option>
                {contexts
                  .filter((context) => context.id !== segment.contextId)
                  .map((context) => (
                    <option key={context.id} value={context.id}>
                      {context.name}
                    </option>
                  ))}
                <option value="new">A new context</option>
              </select>
            </div>
            <ul className="context-segment-items">
              {segment.items.map((item, index) => (
                <li key={index}>
                  <span className="context-segment-text" title={item.text}>
                    {item.text.split("\nKeywords: ")[0]}
                    {item.text.includes("\nKeywords: ") && <small style={{display:"block",whiteSpace:"normal",overflowWrap:"anywhere"}}>
                      Important words · {item.text.split("\nKeywords: ")[1]}
                    </small>}
                  </span>
                  {item.label && <span className="context-segment-label">{item.label}</span>}
                  <span className="activity-duration">{formatDuration(item.seconds)}</span>
                </li>
              ))}
            </ul>
            {segment.music.length > 0 && (
              <p className="context-segment-music" title={segment.music.join(", ")}>
                ♪ {segment.music.join(", ")}
              </p>
            )}
          </li>
        ))}
      </ol>
    );
  };

  const card = (context: ContextSummary) => {
    const isOpen = open.includes(context.id);
    return (
      <section key={context.id} className="settings-card context-card" aria-label={context.name}>
        <div className="context-head">
          {renaming?.id === context.id ? (
            <form className="context-rename" onSubmit={submitRename}>
              <input
                className="field-input"
                aria-label="Context name"
                value={renaming.name}
                maxLength={120}
                autoFocus
                onChange={(event) => setRenaming({ id: context.id, name: event.target.value })}
                onKeyDown={(event) => event.key === "Escape" && setRenaming(null)}
              />
              <button type="submit" className="btn-primary btn-xs" disabled={!renaming.name.trim()}>
                Save
              </button>
              <button type="button" className="btn-secondary btn-xs" onClick={() => setRenaming(null)}>
                Cancel
              </button>
            </form>
          ) : (
            <h3 className="context-name" title={context.name}>
              {context.name}
            </h3>
          )}
          <span className={context.status === "provisional" ? "badge badge-muted" : "badge"}>
            {context.status === "provisional" ? "Suggested" : "Confirmed"}
          </span>
          {context.inProgress && <span className="badge badge-muted">In progress</span>}
        </div>
        <p className="context-meta">
          {formatDuration(context.seconds) ?? "0 min"} · {plural(context.segments, "segment")} ·{" "}
          {plural(context.days, "day")}
          {context.lastAt && ` · last ${dayLabel(new Date(context.lastAt)).toLowerCase()} ${clock(context.lastAt)}`}
        </p>
        {context.description && <p>{context.description}</p>}
        {context.anchors.length > 0 && (
          <div className="context-anchors">
            {context.anchors.map((anchor) => (
              <span key={anchor} className="activity-kind">
                {anchorLabel(anchor)}
              </span>
            ))}
          </div>
        )}
        {merging?.id === context.id ? (
          <div className="context-actions" role="group" aria-label="Confirm merge">
            <span className="context-confirm-text">
              Merge “{context.name}” into “{nameOf(merging.into)}”? Its segments move there and this context is removed.
            </span>
            <button
              type="button"
              className="btn-primary btn-xs"
              disabled={acting}
              onClick={() => {
                const { id, into } = merging;
                setMerging(null);
                void act(() => mergeContexts(id, into));
              }}
            >
              Merge
            </button>
            <button type="button" className="btn-secondary btn-xs" onClick={() => setMerging(null)}>
              Cancel
            </button>
          </div>
        ) : (
          <div className="context-actions">
            {context.status === "provisional" && (
              <button
                type="button"
                className="btn-primary btn-xs"
                disabled={acting}
                onClick={() => void act(() => confirmContext(context.id))}
              >
                Confirm
              </button>
            )}
            <button
              type="button"
              className="btn-secondary btn-xs"
              disabled={acting}
              onClick={() => setRenaming({ id: context.id, name: context.name })}
            >
              Rename
            </button>
            <button type="button" className="btn-secondary btn-xs" onClick={() => setEditing(context)}>Edit description</button>
            <button type="button" className="btn-secondary btn-xs" onClick={() => setEditing({...context, remove:true})}>Delete</button>
            {contexts.length > 1 && (
              <select
                className="field-select context-merge"
                aria-label={`Merge ${context.name} into another context`}
                value=""
                disabled={acting}
                onChange={(event) => event.target.value && setMerging({ id: context.id, into: Number(event.target.value) })}
              >
                <option value="">Merge into…</option>
                {contexts
                  .filter((other) => other.id !== context.id)
                  .map((other) => (
                    <option key={other.id} value={other.id}>
                      {other.name}
                    </option>
                  ))}
              </select>
            )}
            <button type="button" className="btn-secondary btn-xs" aria-expanded={isOpen} onClick={() => toggle(context.id)}>
              {isOpen ? "Hide segments" : "Show segments"}
            </button>
          </div>
        )}
        {editing?.id === context.id && editor}
        {isOpen && segmentList(context.id)}
      </section>
    );
  };

  const job = list?.job;
  const waiting = list?.unassigned;

  const showUnassigned = () => {
    if (!open.includes("unassigned")) {
      toggle("unassigned");
    }
    window.requestAnimationFrame(() => unassignedRef.current?.scrollIntoView({ behavior: "smooth", block: "start" }));
  };

  return (
    <>
      <p className="activity-intro">
        A segment groups related work, also across a break of up to 45 minutes. Every hour, the local model checks for misplaced activities and groups finished segments by long-term goal.
        Work can stay unassigned.
        You can confirm, rename or merge suggestions; your changes are kept.
        {job?.state === "off" &&
          " The recording backend handles processing."}
        {job?.lastRun && ` Last updated ${clock(job.lastRun)}.`}
      </p>

      {reviewStatus && <p className="context-meta" role="status">{reviewStatus}</p>}
      {!hintHidden && (
        <div className="context-hint" role="note">
          <p>
            Create a context and describe its goal to help Core recognize related work. Use <em>Show segments</em> to move work between contexts.
          </p>
          <div className="context-hint-actions">
            {Boolean(waiting?.segments) && (
              <button type="button" className="btn-secondary btn-xs" onClick={showUnassigned}>
                Go to “Not in a context yet”
              </button>
            )}
            <button
              type="button"
              className="btn-secondary btn-xs"
              onClick={() => {
                hideContextsHint();
                setHintHidden(true);
              }}
            >
              Got it
            </button>
          </div>
        </div>
      )}

      {error && (
        <div className="error-box" role="alert">
          <div className="error-box-header">
            <span className="error-code">{error.code}</span>
          </div>
          <p className="error-message">{error.message}</p>
        </div>
      )}
      {job?.error && (
        <div className="error-box" role="alert">
          <div className="error-box-header">
            <span className="error-code">contexts</span>
          </div>
          <p className="error-message">{job.error}</p>
        </div>
      )}

      <button className="btn-secondary" onClick={() => setEditing({name:"", description:""})}>Create context</button>
      {!editing?.id && editor}
      {list && contexts.length === 0 && !waiting?.segments && (
        <div className="empty-state">
          <h3>No contexts yet</h3>
          <p>Segments update in batches. Contexts are assigned hourly, or press Classify now to review sooner. The latest segment is left out of manual classification.</p>
        </div>
      )}

      <div className="contexts-list">{contexts.map(card)}</div>

      {waiting && waiting.segments > 0 && (
        <section ref={unassignedRef} className="settings-card context-card is-unassigned" aria-label="Not in a context yet">
          <div className="context-head">
            <h3 className="context-name">Not in a context yet</h3>
          </div>
          <p className="context-meta">
            {formatDuration(waiting.seconds)} · {plural(waiting.segments, "segment")}. Includes unfinished work and segments without a clear goal. You can move them yourself.
          </p>
          <div className="context-actions">
            <button
              type="button"
              className="btn-secondary btn-xs"
              aria-expanded={open.includes("unassigned")}
              onClick={() => toggle("unassigned")}
            >
              {open.includes("unassigned") ? "Hide segments" : "Show segments"}
            </button>
          </div>
          {open.includes("unassigned") && segmentList("unassigned")}
        </section>
      )}
    </>
  );
}
