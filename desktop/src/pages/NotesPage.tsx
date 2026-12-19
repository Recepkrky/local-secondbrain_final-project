import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import {
  ArrowRightIcon,
  CloseIcon,
  ContextIcon,
  CopyIcon,
  EditIcon,
  PinIcon,
  PlusIcon,
  SearchIcon,
  TrashIcon,
  WorkspaceIcon,
} from "../components/Icons";
import { Topbar, type TopbarSharedProps } from "../components/Topbar";
import { request } from "../backend";
import { toBackendError } from "../utils";
import { legacyNotes, STORAGE_KEYS } from "../storage";
import type { Note, NoteCategory } from "../notes";

type NoteFilter = "all" | NoteCategory | "pinned";

interface NotesPageProps {
  topbar: TopbarSharedProps;
  onNotify: (message: string) => void;
  onAskCoreWithDraft: (draftText: string) => void;
}

function formatNoteMarkdown(note: Note): string {
  return [
    `# ${note.title}`,
    "",
    `_${note.category} · ${new Date(note.updated).toLocaleDateString()}_`,
    "",
    note.body, "",
    ...(note.takeaways.length
      ? [
          "## Key takeaways",
          ...note.takeaways.map((takeaway) => `- ${takeaway}`),
          "",
        ]
      : []),
  ]
    .join("\n")
    .trim();
}

export function NotesPage({
  topbar,
  onNotify,
  onAskCoreWithDraft,
}: NotesPageProps) {
  const [notes, setNotes] = useState<Note[]>([]);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState("");
  const [oldCount, setOldCount] = useState(0);
  const [creating, setCreating] = useState(false);
  const [format, setFormat] = useState<Note["format"]>("md");
  const [deleting, setDeleting] = useState<string | null>(null);
  async function reload() {
    setBusy(true);
    try {
      const result = await request<{notes: Note[]; warnings: string[]}>("notes.list");
      setNotes(result.notes);
      setError(result.warnings.join(" "));
      setOldCount(legacyNotes().length);
    } catch (cause) {
      setError(toBackendError(cause).message);
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => { void reload(); }, []);
  const [activeFilter, setActiveFilter] = useState<NoteFilter>("all");
  const [searchQuery, setSearchQuery] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [isEditing, setIsEditing] = useState(false);

  const [editTitle, setEditTitle] = useState("");
  const [editCategory, setEditCategory] = useState<NoteCategory>("Research");
  const [editBody, setEditBody] = useState("");
  const [editTakeaways, setEditTakeaways] = useState("");

  const searchInputRef = useRef<HTMLInputElement>(null);
  const titleInputRef = useRef<HTMLInputElement>(null);

  const filteredNotes = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return notes
      .filter((note) => {
        if (activeFilter === "pinned" && !note.pinned) {
          return false;
        }
        if (
          activeFilter !== "all" &&
          activeFilter !== "pinned" &&
          note.category !== activeFilter
        ) {
          return false;
        }
        if (!q) {
          return true;
        }
        const hay = [
          note.title,
          note.category,
          note.source,
          note.body,
          ...note.takeaways,
        ]
          .join(" ")
          .toLowerCase();
        return hay.includes(q);
      })
      .sort((a, b) => Number(b.pinned) - Number(a.pinned));
  }, [notes, activeFilter, searchQuery]);

  const effectiveSelectedId = filteredNotes.some((n) => n.id === selectedId)
    ? selectedId
    : filteredNotes[0]?.id ?? null;

  const selectedNote = creating ? null : notes.find(n => n.id === effectiveSelectedId) ?? null;

  async function save(fields: Record<string, unknown>, previous: Note | null) {
    setBusy(true);
    setError("");
    try {
      const note = await request<Note>("notes.save", {id: previous?.id, version: previous?.version, ...fields});
      setNotes(prev => [note, ...prev.filter(n => n.id !== previous?.id)]);
      setSelectedId(note.id);
      setActiveFilter("all");
      setSearchQuery("");
      setIsEditing(false);
      setCreating(false);
      setDeleting(null);
      onNotify(`Saved ${note.id}`);
    } catch (cause) {
      setError(toBackendError(cause).message);
    } finally {
      setBusy(false);
    }
  }

  async function importOld() {
    setBusy(true);
    try {
      const old = legacyNotes();
      for (const note of old) {
        const title = (note.title + " - " + note.id).replace(/[/\\\x00-\x1f]/g, "-").trim().replace(/^[.#~]+/, "-");
        const body = note.body.join("\n\n");
        const existing = notes.find(n => n.id === title + ".note.md");
        if (existing && existing.body === body &&
            JSON.stringify(existing.takeaways) === JSON.stringify(note.takeaways)) continue;
        await request("notes.save", {
          title, body, format: "md", pinned: note.pinned,
          category: note.category, takeaways: note.takeaways,
        });
      }
      if (JSON.stringify(legacyNotes()) === JSON.stringify(old)) {
        localStorage.removeItem(STORAGE_KEYS.legacyNotes);
      }
      await reload();
    } catch (cause) {
      await reload();
      setError(toBackendError(cause).message);
    }
  }

  function edit(note: Note | null) {
    setCreating(!note);
    setDeleting(null);
    setEditTitle(note?.title ?? "");
    setFormat(note?.format ?? "md");
    setEditCategory(note?.category ?? "Ideas");
    setEditBody(note?.body ?? "");
    setEditTakeaways(note?.takeaways.join("\n") ?? "");
    setIsEditing(true);
    window.setTimeout(() => titleInputRef.current?.focus(), 0);
  }

  function handleSaveEdit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void save({
      title: editTitle, format, category: editCategory, body: editBody,
      pinned: selectedNote?.pinned ?? false,
      takeaways: editTakeaways.split("\n").map(line => line.trim()).filter(Boolean),
    }, selectedNote);
  }

  async function handleCopyMarkdown() {
    if (!selectedNote) {
      return;
    }
    try {
      await navigator.clipboard.writeText(formatNoteMarkdown(selectedNote));
      onNotify("Copied note as Markdown.");
    } catch {
      onNotify("Clipboard unavailable in this context.");
    }
  }

  async function handleAskCore() {
    if (!selectedNote) {
      return;
    }
    const markdown = formatNoteMarkdown(selectedNote);
    try {
      await navigator.clipboard.writeText(markdown);
    } catch {
      // clipboard optional
    }
    onAskCoreWithDraft(markdown);
  }

  async function handleDeleteNote() {
    if (!selectedNote) return;
    const {id, version} = selectedNote;
    setBusy(true);
    try {
      await request("notes.delete", {id, version});
      setNotes(prev => prev.filter(n => n.id !== id));
      setDeleting(null);
      setError("");
      onNotify(`Deleted ${id}`);
    } catch (cause) {
      setError(toBackendError(cause).message);
    } finally {
      setBusy(false);
    }
  }

  const wordCount = [isEditing ? editBody : selectedNote?.body,
    isEditing ? editTakeaways : selectedNote?.takeaways.join(" ")].join(" ").split(/\s+/).filter(Boolean).length;
  const frozen = busy || isEditing;

  return (
    <>
      <Topbar
        {...topbar}
        pageTitle="Notes"
        actions={
          <button
            type="button"
            id="new-note-btn"
            className="btn-primary"
            disabled={frozen} onClick={() => edit(null)}
          >
            <PlusIcon />
            <span>New note</span>
          </button>
        }
      />

      <main id="main" className="page-main">
        {error && <div className="error-box" role="alert">{error}</div>}
        {oldCount > 0 && <button className="btn-secondary" disabled={frozen} onClick={importOld}>
          Import {oldCount} previous notes as Markdown into the notes folder
        </button>}
        <section className="toolbar-row" aria-label="Filter notes">
          <div className="toolbar-left">
            <label className="search-field" htmlFor="notes-search">
              <SearchIcon />
              <input
                disabled={frozen} ref={searchInputRef}
                id="notes-search"
                type="search"
                placeholder="Search notes or takeaways…"
                autoComplete="off"
                value={searchQuery}
                onChange={(event) => setSearchQuery(event.target.value)}
              />
              {searchQuery && (
                <button
                  type="button"
                  className="search-clear"
                  disabled={frozen} aria-label="Clear search"
                  onClick={() => {
                    setSearchQuery("");
                    searchInputRef.current?.focus();
                  }}
                >
                  <CloseIcon />
                </button>
              )}
            </label>

            <div
              className="filter-pills"
              role="tablist"
              aria-label="Note categories"
            >
              {(
                [
                  ["all", "All"],
                  ["Research", "Research"],
                  ["Meetings", "Meetings"],
                  ["Ideas", "Ideas"],
                  ["pinned", "Pinned"],
                ] as [NoteFilter, string][]
              ).map(([value, label]) => (
                <button
                  disabled={frozen} key={value}
                  type="button"
                  role="tab"
                  aria-selected={activeFilter === value}
                  className={activeFilter === value ? "pill is-active" : "pill"}
                  onClick={() => {
                    setActiveFilter(value);
                    setIsEditing(false);
                  }}
                >
                  {label}
                </button>
              ))}
            </div>
          </div>

          <button className="btn-secondary btn-xs" disabled={frozen} onClick={() => void reload()}>Refresh</button>
          <span className="result-count" aria-live="polite">
            {filteredNotes.length}{" "}
            {filteredNotes.length === 1 ? "note" : "notes"}
          </span>
        </section>

        <section className="notes-layout" aria-label="Notes workspace">
          <div
            className="notes-rail"
            role="list"
            aria-label="Notes list"
          >
            {notes.length === 0 ? (
              <div className="empty-state">
                <SearchIcon />
                <h3>No notes yet</h3>
                <p>
                  Use New note to write a note. Choose Markdown or plain text and save it in the notes folder (Documents/Core/Notes), where Core indexes it like your other files.
                </p>
              </div>
            ) : filteredNotes.length === 0 ? (
              <div className="empty-state">
                <SearchIcon />
                <h3>No matching notes</h3>
                <p>Try a different keyword or switch back to All notes.</p>
              </div>
            ) : (
              filteredNotes.map((note) => {
                const selected = note.id === effectiveSelectedId;
                const excerpt = note.body.slice(0, 140) || note.takeaways[0] || "Empty note";
                return (
                  <button
                    key={note.id}
                    type="button"
                    role="listitem"
                    className={selected ? "note-card is-selected" : "note-card"}
                    aria-pressed={selected}
                    disabled={frozen} onClick={() => { setSelectedId(note.id); setDeleting(null); }}
                  >
                    <div className="note-card-top">
                      <h3 className="note-card-title">{note.title}.{note.format}</h3>
                      {note.pinned && (
                        <span className="note-pin-mark" aria-label="Pinned">
                          <PinIcon />
                        </span>
                      )}
                    </div>
                    <p className="note-card-excerpt">{excerpt}</p>
                    <div className="note-card-meta">
                      <span className="badge badge-muted">{note.category}</span>
                      <span>{new Date(note.updated).toLocaleDateString()}</span>
                    </div>
                  </button>
                );
              })
            )}
          </div>

          <article className="note-sheet" aria-live="polite">
            <div className="note-sheet-bar">
              <div className="note-source-meta">
                <ContextIcon />
                <span>
                  {selectedNote ? selectedNote.source : "Workspace notes"}
                </span>
              </div>
              {selectedNote && !frozen && (
                <div className="note-sheet-actions">
                  <button
                    type="button"
                    className={
                      selectedNote.pinned
                        ? "icon-button is-active"
                        : "icon-button"
                    }
                    aria-label={selectedNote.pinned ? "Unpin note" : "Pin note"}
                    title={selectedNote.pinned ? "Unpin note" : "Pin note"}
                    onClick={() => void save({...selectedNote, pinned: !selectedNote.pinned}, selectedNote)}
                  >
                    <PinIcon />
                  </button>
                  <button
                    type="button"
                    className={
                      isEditing ? "icon-button is-active" : "icon-button"
                    }
                    aria-label="Edit note"
                    title="Edit note"
                    onClick={() => edit(selectedNote)}
                  >
                    <EditIcon />
                  </button>
                  <button
                    type="button"
                    className="icon-button"
                    aria-label="Copy as Markdown"
                    title="Copy as Markdown"
                    onClick={() => void handleCopyMarkdown()}
                  >
                    <CopyIcon />
                  </button>
                  <button
                    type="button"
                    className="icon-button is-danger"
                    aria-label="Delete note"
                    title="Delete note"
                    onClick={() => setDeleting(selectedNote.id)}
                  >
                    <TrashIcon />
                  </button>
                </div>
              )}
            </div>

            {selectedNote && deleting === selectedNote.id && (
              <div className="error-box" role="alert">
                Delete {selectedNote.id} from disk? This permanently deletes the file.
                <div className="editor-actions">
                  <button className="btn-secondary" disabled={busy} onClick={() => setDeleting(null)}>Cancel</button>
                  <button className="btn-danger-ghost" disabled={busy} onClick={handleDeleteNote}>Delete file</button>
                </div>
              </div>
            )}
            {!selectedNote && !isEditing ? (
              <div className="note-sheet-body">
                <div className="empty-state">
                  <WorkspaceIcon name="notes" />
                  <h3>No note selected</h3>
                  <p>
                    Choose a note from the list or create a fresh one
                    to capture a thought.
                  </p>
                </div>
              </div>
            ) : isEditing || !selectedNote ? (
              <form
                className="note-sheet-body note-editor"
                onSubmit={handleSaveEdit}
              >
                <div className="field-group">
                  <label className="field-label" htmlFor="edit-title">
                    Title
                  </label>
                  <input
                    ref={titleInputRef}
                    id="edit-title" disabled={busy}
                    className="field-input field-input-title"
                    type="text"
                    required
                    maxLength={120}
                    placeholder="Note title"
                    value={editTitle}
                    onChange={(event) => setEditTitle(event.target.value)}
                  />
                </div>
                <div className="field-group">
                  <label className="field-label" htmlFor="note-format">File format</label>
                  <select id="note-format" disabled={busy} className="field-select" value={format}
                    onChange={event => setFormat(event.target.value as Note["format"])}>
                    <option value="md">Markdown (.md)</option>
                    <option value="txt">Plain text (.txt)</option>
                  </select>
                  <small>{editTitle.trim() || "Title"}.note.{format}</small>
                </div>
                <div className="field-group" style={{ maxWidth: 220 }}>
                  <label className="field-label" htmlFor="edit-category">
                    Category
                  </label>
                  <select
                    id="edit-category" disabled={busy}
                    className="field-select"
                    value={editCategory}
                    onChange={(event) =>
                      setEditCategory(event.target.value as NoteCategory)
                    }
                  >
                    <option value="Research">Research</option>
                    <option value="Meetings">Meetings</option>
                    <option value="Ideas">Ideas</option>
                  </select>
                </div>
                <div className="field-group">
                  <label className="field-label" htmlFor="edit-body">
                    Body
                  </label>
                  <textarea
                    id="edit-body" disabled={busy}
                    className="field-textarea"
                    placeholder={format === "md" ? "# Heading" : "Write plain text…"}
                    value={editBody}
                    onChange={(event) => setEditBody(event.target.value)}
                  />
                </div>
                <div className="field-group">
                  <label className="field-label" htmlFor="edit-takeaways">
                    Key takeaways (one per line)
                  </label>
                  <textarea
                    id="edit-takeaways" disabled={busy}
                    className="field-textarea field-textarea-sm"
                    placeholder={"First key takeaway\nSecond key takeaway"}
                    value={editTakeaways}
                    onChange={(event) => setEditTakeaways(event.target.value)}
                  />
                </div>
                <div className="editor-actions">
                  <button
                    type="button"
                    className="btn-secondary"
                    disabled={busy} onClick={() => { setCreating(false); setIsEditing(false); }}
                  >
                    Cancel
                  </button>
                  <button type="submit" className="btn-primary" disabled={busy || !editTitle.trim()}>
                    {busy ? "Saving…" : "Save file"}
                  </button>
                </div>
              </form>
            ) : (
              <div className="note-sheet-body">
                <div className="note-doc-meta">
                  <span className="badge">{selectedNote.category}</span>
                  <span>Updated {new Date(selectedNote.updated).toLocaleString()}</span>
                </div>
                <h2 className="note-doc-title">{selectedNote.title}</h2>
                <div className="note-prose">
                  <p style={{whiteSpace:"pre-wrap", overflowWrap:"anywhere"}}>{selectedNote.body || "Empty note"}</p>
                </div>
                {selectedNote.takeaways.length > 0 && (
                  <div className="takeaways-box">
                    <span className="takeaways-label">Key takeaways</span>
                    <ul className="takeaways-list">
                      {selectedNote.takeaways.map((takeaway, index) => (
                        <li key={index}>{takeaway}</li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            )}

            <footer className="note-sheet-footer">
              <span className="footer-status">
                <span className="status-dot" aria-hidden="true" />
                <span>
                  {isEditing ? `${wordCount} words · Unsaved draft` : selectedNote
                    ? `${wordCount} ${wordCount === 1 ? "word" : "words"} · Saved on disk`
                    : "0 words"}
                </span>
              </span>
              {selectedNote && !frozen && (
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={() => void handleAskCore()}
                >
                  <span>Ask Core about this note</span>
                  <ArrowRightIcon />
                </button>
              )}
            </footer>
          </article>
        </section>
      </main>
    </>
  );
}
