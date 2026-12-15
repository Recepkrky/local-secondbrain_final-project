import { useMemo, useRef, useState, type FormEvent } from "react";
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
import {
  loadNotes,
  saveNotes,
  type GeneratedNote,
  type NoteCategory,
} from "../storage";

type NoteFilter = "all" | NoteCategory | "pinned";

interface NotesPageProps {
  topbar: TopbarSharedProps;
  onNotify: (message: string) => void;
  onAskCoreWithDraft: (draftText: string) => void;
}

function formatNoteMarkdown(note: GeneratedNote): string {
  return [
    `# ${note.title}`,
    "",
    `_${note.category} · ${note.updated}_`,
    "",
    ...note.body.flatMap((paragraph) => [paragraph, ""]),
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
  const [notes, setNotes] = useState<GeneratedNote[]>(() => loadNotes());
  const [activeFilter, setActiveFilter] = useState<NoteFilter>("all");
  const [searchQuery, setSearchQuery] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(
    () => loadNotes()[0]?.id ?? null,
  );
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
          ...note.body,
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

  const selectedNote =
    notes.find((note) => note.id === effectiveSelectedId) ?? null;

  function persistNotes(nextNotes: GeneratedNote[]) {
    setNotes(nextNotes);
    saveNotes(nextNotes);
  }

  function startEditing(note: GeneratedNote) {
    setEditTitle(note.title);
    setEditCategory(note.category);
    setEditBody(note.body.join("\n\n"));
    setEditTakeaways(note.takeaways.join("\n"));
    setIsEditing(true);
    window.setTimeout(() => titleInputRef.current?.focus(), 0);
  }

  function handleSelectNote(note: GeneratedNote) {
    setSelectedId(note.id);
    setIsEditing(false);
  }

  function handleTogglePin() {
    if (!selectedNote) {
      return;
    }
    const nextPinned = !selectedNote.pinned;
    persistNotes(
      notes.map((note) =>
        note.id === selectedNote.id ? { ...note, pinned: nextPinned } : note,
      ),
    );
    onNotify(nextPinned ? "Note pinned to top." : "Note unpinned.");
  }

  function handleToggleEdit() {
    if (!selectedNote) {
      return;
    }
    if (isEditing) {
      setIsEditing(false);
    } else {
      startEditing(selectedNote);
    }
  }

  function handleSaveEdit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selectedNote) {
      return;
    }
    const updated: GeneratedNote = {
      ...selectedNote,
      title: editTitle.trim() || "Untitled note",
      category: editCategory,
      body: editBody
        .split(/\n\s*\n/)
        .map((p) => p.trim())
        .filter(Boolean),
      takeaways: editTakeaways
        .split("\n")
        .map((line) => line.trim())
        .filter(Boolean),
      updated: "Just now",
    };
    persistNotes(
      notes.map((note) => (note.id === selectedNote.id ? updated : note)),
    );
    setIsEditing(false);
    onNotify("Changes saved.");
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

  function handleDeleteNote() {
    if (!selectedNote) {
      return;
    }
    const removedTitle = selectedNote.title;
    const remaining = notes.filter((note) => note.id !== selectedNote.id);
    persistNotes(remaining);
    setIsEditing(false);
    setSelectedId(remaining[0]?.id ?? null);
    onNotify(`Deleted "${removedTitle}".`);
  }

  function handleNewNote() {
    const category: NoteCategory =
      activeFilter !== "all" && activeFilter !== "pinned"
        ? activeFilter
        : "Ideas";
    const created: GeneratedNote = {
      id: `note-${Date.now()}`,
      title: "Untitled note",
      category,
      source: "Manual capture · Workspace",
      updated: "Just now",
      pinned: false,
      body: [""],
      takeaways: [],
    };
    const nextNotes = [created, ...notes];
    persistNotes(nextNotes);
    setActiveFilter("all");
    setSearchQuery("");
    setSelectedId(created.id);
    startEditing(created);
    window.setTimeout(() => titleInputRef.current?.select(), 0);
    onNotify("New note created.");
  }

  const wordCount = selectedNote
    ? [...selectedNote.body, ...selectedNote.takeaways]
        .join(" ")
        .trim()
        .split(/\s+/)
        .filter(Boolean).length
    : 0;

  return (
    <>
      <Topbar
        {...topbar}
        pageTitle="Generated notes"
        actions={
          <button
            type="button"
            id="new-note-btn"
            className="btn-primary"
            onClick={handleNewNote}
          >
            <PlusIcon />
            <span>New note</span>
          </button>
        }
      />

      <main id="main" className="page-main">
        <section className="toolbar-row" aria-label="Filter notes">
          <div className="toolbar-left">
            <label className="search-field" htmlFor="notes-search">
              <SearchIcon />
              <input
                ref={searchInputRef}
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
                  aria-label="Clear search"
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
                  key={value}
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

          <span className="result-count" aria-live="polite">
            {filteredNotes.length}{" "}
            {filteredNotes.length === 1 ? "note" : "notes"}
          </span>
        </section>

        <section className="notes-layout" aria-label="Notes workspace">
          <div
            className="notes-rail"
            role="list"
            aria-label="Generated notes list"
          >
            {notes.length === 0 ? (
              <div className="empty-state">
                <SearchIcon />
                <h3>No notes yet</h3>
                <p>
                  Notes generated from your activity will appear here. Until
                  then, write one with New note.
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
                const excerpt = note.body[0] || note.takeaways[0] || "Empty note";
                return (
                  <button
                    key={note.id}
                    type="button"
                    role="listitem"
                    className={selected ? "note-card is-selected" : "note-card"}
                    aria-pressed={selected}
                    onClick={() => handleSelectNote(note)}
                  >
                    <div className="note-card-top">
                      <h3 className="note-card-title">{note.title}</h3>
                      {note.pinned && (
                        <span className="note-pin-mark" aria-label="Pinned">
                          <PinIcon />
                        </span>
                      )}
                    </div>
                    <p className="note-card-excerpt">{excerpt}</p>
                    <div className="note-card-meta">
                      <span className="badge badge-muted">{note.category}</span>
                      <span>{note.updated}</span>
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
              {selectedNote && (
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
                    onClick={handleTogglePin}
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
                    onClick={handleToggleEdit}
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
                    onClick={handleDeleteNote}
                  >
                    <TrashIcon />
                  </button>
                </div>
              )}
            </div>

            {!selectedNote ? (
              <div className="note-sheet-body">
                <div className="empty-state">
                  <WorkspaceIcon name="notes" />
                  <h3>No note selected</h3>
                  <p>
                    Choose a generated note from the list or create a fresh one
                    to capture a thought.
                  </p>
                </div>
              </div>
            ) : isEditing ? (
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
                    id="edit-title"
                    className="field-input field-input-title"
                    type="text"
                    required
                    maxLength={120}
                    placeholder="Note title"
                    value={editTitle}
                    onChange={(event) => setEditTitle(event.target.value)}
                  />
                </div>
                <div className="field-group" style={{ maxWidth: 220 }}>
                  <label className="field-label" htmlFor="edit-category">
                    Category
                  </label>
                  <select
                    id="edit-category"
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
                    id="edit-body"
                    className="field-textarea"
                    placeholder="Write or refine the generated summary…"
                    value={editBody}
                    onChange={(event) => setEditBody(event.target.value)}
                  />
                </div>
                <div className="field-group">
                  <label className="field-label" htmlFor="edit-takeaways">
                    Key takeaways (one per line)
                  </label>
                  <textarea
                    id="edit-takeaways"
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
                    onClick={() => setIsEditing(false)}
                  >
                    Cancel
                  </button>
                  <button type="submit" className="btn-primary">
                    Save changes
                  </button>
                </div>
              </form>
            ) : (
              <div className="note-sheet-body">
                <div className="note-doc-meta">
                  <span className="badge">{selectedNote.category}</span>
                  <span>Updated {selectedNote.updated}</span>
                </div>
                <h2 className="note-doc-title">{selectedNote.title}</h2>
                <div className="note-prose">
                  {(selectedNote.body.length > 0
                    ? selectedNote.body
                    : ["No body content yet. Click Edit to add notes."]
                  ).map((paragraph, index) => (
                    <p key={index}>{paragraph}</p>
                  ))}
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
                  {selectedNote
                    ? `${wordCount} ${wordCount === 1 ? "word" : "words"} · Saved in workspace`
                    : "0 words"}
                </span>
              </span>
              {selectedNote && (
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
