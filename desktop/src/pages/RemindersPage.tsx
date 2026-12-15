import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import {
  CheckIcon,
  ChevronLeftIcon,
  ChevronRightIcon,
  CloseIcon,
  PlusIcon,
  WorkspaceIcon,
} from "../components/Icons";
import { Topbar, type TopbarSharedProps } from "../components/Topbar";
import {
  addCalendarDays,
  fromISODate,
  loadRemindersState,
  saveRemindersState,
  startOfCalendarWeek,
  toISODate,
  type ReminderItem,
  type RemindersState,
  type ReminderSuggestion,
  type RepeatRule,
} from "../storage";

const DOWS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const DOWS_SHORT = ["M", "T", "W", "T", "F", "S", "S"];
const MONTHS = [
  "January",
  "February",
  "March",
  "April",
  "May",
  "June",
  "July",
  "August",
  "September",
  "October",
  "November",
  "December",
];
const MONTHS_SHORT = [
  "Jan",
  "Feb",
  "Mar",
  "Apr",
  "May",
  "Jun",
  "Jul",
  "Aug",
  "Sep",
  "Oct",
  "Nov",
  "Dec",
];

type CalendarView = "month" | "week" | "agenda";

function pad2(n: number): string {
  return String(n).padStart(2, "0");
}

interface RemindersPageProps {
  topbar: TopbarSharedProps;
  onNotify: (message: string) => void;
}

export function RemindersPage({ topbar, onNotify }: RemindersPageProps) {
  const today = useMemo(() => new Date(), []);
  const todayISO = useMemo(() => toISODate(today), [today]);

  const [state, setState] = useState<RemindersState>(() => loadRemindersState());
  const [viewMode, setViewMode] = useState<CalendarView>("month");
  const [cursorDate, setCursorDate] = useState(
    () => new Date(today.getFullYear(), today.getMonth(), today.getDate()),
  );
  const [miniCursor, setMiniCursor] = useState(
    () => new Date(today.getFullYear(), today.getMonth(), 1),
  );
  const [selectedISO, setSelectedISO] = useState(todayISO);

  // Modal state
  const [modalOpen, setModalOpen] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [formTitle, setFormTitle] = useState("");
  const [formDate, setFormDate] = useState(todayISO);
  const [formTime, setFormTime] = useState("15:00");
  const [formRepeat, setFormRepeat] = useState<RepeatRule>("Once");
  const [formNote, setFormNote] = useState("");

  const modalRef = useRef<HTMLDialogElement>(null);
  const titleInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const dialog = modalRef.current;
    if (!dialog) {
      return;
    }
    if (modalOpen) {
      if (!dialog.open) {
        dialog.showModal();
      }
      window.setTimeout(() => titleInputRef.current?.focus(), 0);
    } else if (dialog.open) {
      dialog.close();
    }
  }, [modalOpen]);

  function updateState(next: RemindersState) {
    setState(next);
    saveRemindersState(next);
  }

  function itemsForDate(iso: string): ReminderItem[] {
    return state.items
      .filter((item) => item.date === iso)
      .sort(
        (a, b) =>
          Number(a.done) - Number(b.done) || a.time.localeCompare(b.time),
      );
  }

  function openCreateModal(dateISO = selectedISO, time = "15:00") {
    setEditingId(null);
    setFormTitle("");
    setFormDate(dateISO || todayISO);
    setFormTime(time);
    setFormRepeat("Once");
    setFormNote("");
    setModalOpen(true);
  }

  function openEditModal(item: ReminderItem) {
    setEditingId(item.id);
    setFormTitle(item.title);
    setFormDate(item.date);
    setFormTime(item.time);
    setFormRepeat(item.repeat || "Once");
    setFormNote(item.note || "");
    setModalOpen(true);
  }

  function handleToggleDone(id: string) {
    const target = state.items.find((item) => item.id === id);
    if (!target) {
      return;
    }
    const nextDone = !target.done;
    updateState({
      ...state,
      items: state.items.map((item) =>
        item.id === id ? { ...item, done: nextDone } : item,
      ),
    });
    onNotify(nextDone ? "Reminder completed." : "Reminder reopened.");
  }

  function handleDeleteEditing() {
    if (!editingId) {
      return;
    }
    updateState({
      ...state,
      items: state.items.filter((item) => item.id !== editingId),
    });
    setModalOpen(false);
    onNotify("Reminder deleted.");
  }

  function handleSubmitModal(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const title = formTitle.trim();
    if (!title) {
      return;
    }
    const payload = {
      title,
      date: formDate || todayISO,
      time: formTime || "15:00",
      repeat: formRepeat,
      note: formNote.trim() || "Workspace reminder",
    };
    if (editingId) {
      updateState({
        ...state,
        items: state.items.map((item) =>
          item.id === editingId ? { ...item, ...payload } : item,
        ),
      });
      onNotify("Reminder updated.");
    } else {
      updateState({
        ...state,
        items: [
          ...state.items,
          { id: `r-${Date.now()}`, ...payload, done: false },
        ],
      });
      onNotify("Reminder added.");
    }
    const nextCursor = fromISODate(payload.date);
    setSelectedISO(payload.date);
    setCursorDate(nextCursor);
    setMiniCursor(new Date(nextCursor.getFullYear(), nextCursor.getMonth(), 1));
    setModalOpen(false);
  }

  function handleAcceptSuggestion(suggestion: ReminderSuggestion) {
    updateState({
      items: [
        ...state.items,
        { ...suggestion, id: `r-${Date.now()}`, done: false },
      ],
      suggestions: state.suggestions.filter((s) => s.id !== suggestion.id),
    });
    setSelectedISO(suggestion.date);
    onNotify("Added to calendar.");
  }

  function handleDismissSuggestion(id: string) {
    updateState({
      ...state,
      suggestions: state.suggestions.filter((s) => s.id !== id),
    });
    onNotify("Suggestion dismissed.");
  }

  function handleToday() {
    setCursorDate(
      new Date(today.getFullYear(), today.getMonth(), today.getDate()),
    );
    setMiniCursor(new Date(today.getFullYear(), today.getMonth(), 1));
    setSelectedISO(todayISO);
  }

  function handlePrevPeriod() {
    const next =
      viewMode === "week"
        ? addCalendarDays(cursorDate, -7)
        : new Date(cursorDate.getFullYear(), cursorDate.getMonth() - 1, 1);
    setCursorDate(next);
    setMiniCursor(new Date(next.getFullYear(), next.getMonth(), 1));
  }

  function handleNextPeriod() {
    const next =
      viewMode === "week"
        ? addCalendarDays(cursorDate, 7)
        : new Date(cursorDate.getFullYear(), cursorDate.getMonth() + 1, 1);
    setCursorDate(next);
    setMiniCursor(new Date(next.getFullYear(), next.getMonth(), 1));
  }

  function handleModalBackdropClick(event: React.MouseEvent<HTMLDialogElement>) {
    const dialog = modalRef.current;
    if (!dialog || event.target !== dialog) {
      return;
    }
    const rect = dialog.getBoundingClientRect();
    if (
      event.clientX < rect.left ||
      event.clientX > rect.right ||
      event.clientY < rect.top ||
      event.clientY > rect.bottom
    ) {
      setModalOpen(false);
    }
  }

  const editingItem = editingId
    ? state.items.find((item) => item.id === editingId) ?? null
    : null;

  // Mini calendar dates
  const datesWithPending = useMemo(
    () =>
      new Set(state.items.filter((item) => !item.done).map((item) => item.date)),
    [state.items],
  );

  const miniDays = useMemo(() => {
    const first = new Date(
      miniCursor.getFullYear(),
      miniCursor.getMonth(),
      1,
    );
    const start = startOfCalendarWeek(first);
    return Array.from({ length: 42 }, (_, index) => {
      const date = addCalendarDays(start, index);
      return { date, iso: toISODate(date) };
    });
  }, [miniCursor]);

  // Selected day sidebar
  const selectedDate = fromISODate(selectedISO);
  const selectedDayTitle =
    selectedISO === todayISO
      ? `Today · ${MONTHS_SHORT[selectedDate.getMonth()]} ${selectedDate.getDate()}`
      : `${DOWS[(selectedDate.getDay() + 6) % 7]} · ${MONTHS_SHORT[selectedDate.getMonth()]} ${selectedDate.getDate()}`;
  const selectedDayItems = itemsForDate(selectedISO);

  // Period header text
  const periodTitle = useMemo(() => {
    if (viewMode === "week") {
      const weekStart = startOfCalendarWeek(cursorDate);
      const weekEnd = addCalendarDays(weekStart, 6);
      if (weekStart.getMonth() === weekEnd.getMonth()) {
        return `${MONTHS_SHORT[weekStart.getMonth()]} ${weekStart.getDate()} – ${weekEnd.getDate()}, ${weekEnd.getFullYear()}`;
      }
      return `${MONTHS_SHORT[weekStart.getMonth()]} ${weekStart.getDate()} – ${MONTHS_SHORT[weekEnd.getMonth()]} ${weekEnd.getDate()}, ${weekEnd.getFullYear()}`;
    }
    return `${MONTHS[cursorDate.getMonth()]} ${cursorDate.getFullYear()}`;
  }, [cursorDate, viewMode]);

  // Month cells
  const monthCells = useMemo(() => {
    const year = cursorDate.getFullYear();
    const month = cursorDate.getMonth();
    const first = new Date(year, month, 1);
    const start = startOfCalendarWeek(first);
    const last = new Date(year, month + 1, 0);
    const totalCells =
      Math.ceil((((first.getDay() + 6) % 7) + last.getDate()) / 7) * 7;
    return Array.from({ length: totalCells }, (_, index) => {
      const date = addCalendarDays(start, index);
      return { date, iso: toISODate(date) };
    });
  }, [cursorDate]);

  // Week days
  const weekDays = useMemo(() => {
    const weekStart = startOfCalendarWeek(cursorDate);
    return Array.from({ length: 7 }, (_, index) => {
      const date = addCalendarDays(weekStart, index);
      return { date, iso: toISODate(date) };
    });
  }, [cursorDate]);

  // Agenda groups
  const agendaGroups = useMemo(() => {
    const map = new Map<string, ReminderItem[]>();
    [...state.items]
      .sort(
        (a, b) => a.date.localeCompare(b.date) || a.time.localeCompare(b.time),
      )
      .forEach((item) => {
        const list = map.get(item.date) ?? [];
        list.push(item);
        map.set(item.date, list);
      });
    return Array.from(map.entries());
  }, [state.items]);

  const startHour = 7;
  const endHour = 22;
  const hourHeight = 56;
  const hours = useMemo(
    () => Array.from({ length: endHour - startHour + 1 }, (_, i) => startHour + i),
    [],
  );
  const nowMinutes = today.getHours() * 60 + today.getMinutes();

  return (
    <>
      <Topbar
        {...topbar}
        pageTitle="Reminders"
        actions={
          <button
            type="button"
            id="new-reminder-btn"
            className="btn-primary"
            onClick={() => openCreateModal(selectedISO)}
          >
            <PlusIcon />
            <span>New reminder</span>
          </button>
        }
      />

      <main id="main" className="page-main">
        <section className="cal-toolbar" aria-label="Calendar controls">
          <div className="cal-nav-group">
            <button
              type="button"
              className="btn-secondary"
              onClick={handleToday}
            >
              Today
            </button>
            <div className="cal-arrows">
              <button
                type="button"
                className="icon-button"
                aria-label="Previous period"
                onClick={handlePrevPeriod}
              >
                <ChevronLeftIcon />
              </button>
              <button
                type="button"
                className="icon-button"
                aria-label="Next period"
                onClick={handleNextPeriod}
              >
                <ChevronRightIcon />
              </button>
            </div>
            <h2 className="cal-period">{periodTitle}</h2>
          </div>

          <div
            className="view-switch"
            role="tablist"
            aria-label="Calendar view"
          >
            {(
              [
                ["month", "Month"],
                ["week", "Week"],
                ["agenda", "Agenda"],
              ] as [CalendarView, string][]
            ).map(([mode, label]) => (
              <button
                key={mode}
                type="button"
                role="tab"
                aria-selected={viewMode === mode}
                className={viewMode === mode ? "pill is-active" : "pill"}
                onClick={() => setViewMode(mode)}
              >
                {label}
              </button>
            ))}
          </div>
        </section>

        <section className="cal-shell" aria-label="Reminders calendar">
          <aside className="cal-sidebar">
            <section className="mini-cal" aria-label="Mini calendar">
              <div className="mini-cal-head">
                <span className="mini-cal-title">
                  {MONTHS[miniCursor.getMonth()]} {miniCursor.getFullYear()}
                </span>
                <div className="mini-cal-nav">
                  <button
                    type="button"
                    className="icon-button"
                    aria-label="Previous month"
                    onClick={() =>
                      setMiniCursor(
                        new Date(
                          miniCursor.getFullYear(),
                          miniCursor.getMonth() - 1,
                          1,
                        ),
                      )
                    }
                  >
                    <ChevronLeftIcon />
                  </button>
                  <button
                    type="button"
                    className="icon-button"
                    aria-label="Next month"
                    onClick={() =>
                      setMiniCursor(
                        new Date(
                          miniCursor.getFullYear(),
                          miniCursor.getMonth() + 1,
                          1,
                        ),
                      )
                    }
                  >
                    <ChevronRightIcon />
                  </button>
                </div>
              </div>
              <div className="mini-cal-grid">
                {DOWS_SHORT.map((letter, idx) => (
                  <span key={idx} className="mini-cal-dow">
                    {letter}
                  </span>
                ))}
                {miniDays.map(({ date, iso }) => {
                  const classes = ["mini-day"];
                  if (date.getMonth() !== miniCursor.getMonth()) {
                    classes.push("is-out");
                  }
                  if (iso === todayISO) {
                    classes.push("is-today");
                  } else if (iso === selectedISO) {
                    classes.push("is-selected");
                  }
                  if (datesWithPending.has(iso)) {
                    classes.push("has-items");
                  }
                  return (
                    <button
                      key={iso}
                      type="button"
                      className={classes.join(" ")}
                      onClick={() => {
                        setSelectedISO(iso);
                        setCursorDate(
                          new Date(
                            date.getFullYear(),
                            date.getMonth(),
                            date.getDate(),
                          ),
                        );
                        setMiniCursor(
                          new Date(date.getFullYear(), date.getMonth(), 1),
                        );
                      }}
                    >
                      {date.getDate()}
                    </button>
                  );
                })}
              </div>
            </section>

            <section
              className="aside-card"
              aria-labelledby="selected-day-title"
            >
              <div className="aside-card-head">
                <h3 id="selected-day-title" className="aside-card-title">
                  {selectedDayTitle}
                </h3>
                <span className="badge">{selectedDayItems.length}</span>
              </div>
              <div className="side-day-list">
                {selectedDayItems.length === 0 ? (
                  <p className="side-empty">No reminders on this day.</p>
                ) : (
                  selectedDayItems.map((item) => (
                    <div
                      key={item.id}
                      className={
                        item.done ? "side-item is-done" : "side-item"
                      }
                    >
                      <button
                        type="button"
                        className={
                          item.done
                            ? "check-circle is-checked"
                            : "check-circle"
                        }
                        aria-label={
                          item.done ? "Mark incomplete" : "Mark complete"
                        }
                        onClick={() => handleToggleDone(item.id)}
                      >
                        <CheckIcon />
                      </button>
                      <div
                        className="side-item-body"
                        onClick={() => openEditModal(item)}
                      >
                        <span className="side-item-title">{item.title}</span>
                        <span className="side-item-meta">
                          {[item.time, item.repeat !== "Once" ? item.repeat : ""]
                            .filter(Boolean)
                            .join(" · ")}
                        </span>
                      </div>
                    </div>
                  ))
                )}
              </div>
            </section>

            {state.suggestions.length > 0 && (
              <section
                className="suggestion-card"
                aria-label="Detected from chat"
              >
                <div className="aside-card-head">
                  <h3
                    className="aside-card-title"
                    style={{ color: "var(--blue-sub)" }}
                  >
                    From chat
                  </h3>
                  <span className="badge">{state.suggestions.length}</span>
                </div>
                <div className="side-day-list">
                  {state.suggestions.map((suggestion) => {
                    const date = fromISODate(suggestion.date);
                    return (
                      <div key={suggestion.id} className="suggestion-mini">
                        <div>
                          <strong>{suggestion.title}</strong>
                          <br />
                          <span>
                            {MONTHS_SHORT[date.getMonth()]} {date.getDate()} ·{" "}
                            {suggestion.time}
                          </span>
                        </div>
                        <div className="suggestion-mini-actions">
                          <button
                            type="button"
                            className="btn-primary btn-xs"
                            onClick={() => handleAcceptSuggestion(suggestion)}
                          >
                            Add
                          </button>
                          <button
                            type="button"
                            className="btn-secondary btn-xs"
                            onClick={() =>
                              handleDismissSuggestion(suggestion.id)
                            }
                          >
                            Dismiss
                          </button>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </section>
            )}
          </aside>

          <div className="cal-surface" aria-live="polite">
            {viewMode === "month" && (
              <>
                <div className="month-dows">
                  {DOWS.map((dow) => (
                    <div key={dow} className="month-dow">
                      {dow}
                    </div>
                  ))}
                </div>
                <div className="month-grid">
                  {monthCells.map(({ date, iso }) => {
                    const dayItems = itemsForDate(iso);
                    const classes = ["day-cell"];
                    if (date.getMonth() !== cursorDate.getMonth()) {
                      classes.push("is-out");
                    }
                    if (iso === todayISO) {
                      classes.push("is-today");
                    }
                    if (iso === selectedISO) {
                      classes.push("is-selected");
                    }
                    return (
                      <div
                        key={iso}
                        className={classes.join(" ")}
                        onClick={() => setSelectedISO(iso)}
                        onDoubleClick={() => {
                          setSelectedISO(iso);
                          openCreateModal(iso);
                        }}
                      >
                        <div className="day-cell-top">
                          <span className="day-num">{date.getDate()}</span>
                          <button
                            type="button"
                            className="day-add-btn"
                            aria-label={`Add reminder on ${iso}`}
                            title="Add reminder"
                            onClick={(event) => {
                              event.stopPropagation();
                              setSelectedISO(iso);
                              openCreateModal(iso);
                            }}
                          >
                            <PlusIcon />
                          </button>
                        </div>
                        <div className="day-events">
                          {dayItems.slice(0, 3).map((item) => (
                            <button
                              key={item.id}
                              type="button"
                              className={
                                item.done ? "cal-chip is-done" : "cal-chip"
                              }
                              onClick={(event) => {
                                event.stopPropagation();
                                setSelectedISO(iso);
                                openEditModal(item);
                              }}
                            >
                              <span className="cal-chip-time">{item.time}</span>
                              <span className="cal-chip-text">{item.title}</span>
                            </button>
                          ))}
                          {dayItems.length > 3 && (
                            <span className="cal-more">
                              +{dayItems.length - 3} more
                            </span>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              </>
            )}

            {viewMode === "week" && (
              <div className="week-wrap">
                <div className="week-header">
                  <div className="week-gutter-head" />
                  {weekDays.map(({ date, iso }, index) => (
                    <div
                      key={iso}
                      className={
                        iso === todayISO
                          ? "week-col-head is-today"
                          : "week-col-head"
                      }
                    >
                      <span className="week-col-dow">{DOWS[index]}</span>
                      <span className="week-col-num">{date.getDate()}</span>
                    </div>
                  ))}
                </div>
                <div className="week-scroll">
                  <div className="week-body">
                    <div className="week-hours">
                      {hours.map((hour) => (
                        <div key={hour} className="week-hour-label">
                          {pad2(hour)}:00
                        </div>
                      ))}
                    </div>
                    {weekDays.map(({ iso }) => (
                      <div key={iso} className="week-day-col">
                        {hours.map((hour) => (
                          <div
                            key={hour}
                            className="week-slot"
                            title={`Add reminder at ${pad2(hour)}:00`}
                            onClick={() => {
                              setSelectedISO(iso);
                              openCreateModal(iso, `${pad2(hour)}:00`);
                            }}
                          />
                        ))}
                        {iso === todayISO &&
                          nowMinutes >= startHour * 60 &&
                          nowMinutes <= (endHour + 1) * 60 && (
                            <div
                              className="week-now-line"
                              style={{
                                top: `${((nowMinutes - startHour * 60) / 60) * hourHeight}px`,
                              }}
                            />
                          )}
                        {itemsForDate(iso).map((item) => {
                          const [hh, mm] = (item.time || "09:00")
                            .split(":")
                            .map(Number);
                          const mins = Math.max(
                            startHour * 60,
                            Math.min(
                              (endHour + 0.5) * 60,
                              (hh || 0) * 60 + (mm || 0),
                            ),
                          );
                          const top =
                            ((mins - startHour * 60) / 60) * hourHeight + 2;
                          return (
                            <button
                              key={item.id}
                              type="button"
                              className={
                                item.done ? "week-event is-done" : "week-event"
                              }
                              style={{
                                top: `${top}px`,
                                height: `${hourHeight - 6}px`,
                              }}
                              onClick={(event) => {
                                event.stopPropagation();
                                setSelectedISO(iso);
                                openEditModal(item);
                              }}
                            >
                              <strong>{item.title}</strong>
                              <span>{item.time}</span>
                            </button>
                          );
                        })}
                      </div>
                    ))}
                  </div>
                </div>
              </div>
            )}

            {viewMode === "agenda" &&
              (agendaGroups.length === 0 ? (
                <div className="empty-state" style={{ margin: 24 }}>
                  <WorkspaceIcon name="reminders" />
                  <h3>No scheduled reminders</h3>
                  <p>Click New reminder to schedule your first item.</p>
                </div>
              ) : (
                <div className="agenda-list">
                  {agendaGroups.map(([iso, items]) => {
                    const date = fromISODate(iso);
                    return (
                      <div
                        key={iso}
                        className={
                          iso === todayISO
                            ? "agenda-day is-today"
                            : "agenda-day"
                        }
                      >
                        <div className="agenda-date">
                          <span className="agenda-day-num">
                            {date.getDate()}
                          </span>
                          <span className="agenda-day-label">
                            {MONTHS_SHORT[date.getMonth()]},{" "}
                            {DOWS[(date.getDay() + 6) % 7]}
                          </span>
                        </div>
                        <div className="agenda-events">
                          {items.map((item) => (
                            <div
                              key={item.id}
                              className={
                                item.done ? "agenda-row is-done" : "agenda-row"
                              }
                            >
                              <button
                                type="button"
                                className={
                                  item.done
                                    ? "check-circle is-checked"
                                    : "check-circle"
                                }
                                aria-label={
                                  item.done
                                    ? "Mark incomplete"
                                    : "Mark complete"
                                }
                                onClick={() => handleToggleDone(item.id)}
                              >
                                <CheckIcon />
                              </button>
                              <span className="agenda-row-time">
                                {item.time}
                              </span>
                              <div
                                className="agenda-row-copy"
                                onClick={() => openEditModal(item)}
                              >
                                <p className="agenda-row-title">{item.title}</p>
                                <p className="agenda-row-sub">
                                  {[
                                    item.note,
                                    item.repeat !== "Once"
                                      ? `Repeats ${item.repeat.toLowerCase()}`
                                      : "",
                                  ]
                                    .filter(Boolean)
                                    .join(" · ") || "Workspace reminder"}
                                </p>
                              </div>
                            </div>
                          ))}
                        </div>
                      </div>
                    );
                  })}
                </div>
              ))}
          </div>
        </section>
      </main>

      <dialog
        ref={modalRef}
        id="reminder-modal"
        className="core-modal"
        aria-labelledby="modal-title"
        onClick={handleModalBackdropClick}
        onClose={() => setModalOpen(false)}
      >
        <div className="modal-head">
          <h2 id="modal-title">
            {editingId ? "Edit reminder" : "New reminder"}
          </h2>
          <button
            type="button"
            className="icon-button"
            aria-label="Close"
            onClick={() => setModalOpen(false)}
          >
            <CloseIcon />
          </button>
        </div>
        <form className="modal-body" onSubmit={handleSubmitModal}>
          <div className="field-group">
            <label className="field-label" htmlFor="rem-title">
              Title
            </label>
            <input
              ref={titleInputRef}
              id="rem-title"
              className="modal-input"
              type="text"
              required
              maxLength={160}
              placeholder="Remind me to…"
              value={formTitle}
              onChange={(event) => setFormTitle(event.target.value)}
            />
          </div>
          <div className="modal-grid-2">
            <div className="field-group">
              <label className="field-label" htmlFor="rem-date">
                Date
              </label>
              <input
                id="rem-date"
                className="modal-input"
                type="date"
                required
                value={formDate}
                onChange={(event) => setFormDate(event.target.value)}
              />
            </div>
            <div className="field-group">
              <label className="field-label" htmlFor="rem-time">
                Time
              </label>
              <input
                id="rem-time"
                className="modal-input"
                type="time"
                required
                value={formTime}
                onChange={(event) => setFormTime(event.target.value)}
              />
            </div>
          </div>
          <div className="modal-grid-2">
            <div className="field-group">
              <label className="field-label" htmlFor="rem-repeat">
                Repeat
              </label>
              <select
                id="rem-repeat"
                className="modal-select"
                value={formRepeat}
                onChange={(event) =>
                  setFormRepeat(event.target.value as RepeatRule)
                }
              >
                <option value="Once">Does not repeat</option>
                <option value="Daily">Daily</option>
                <option value="Weekly">Weekly</option>
              </select>
            </div>
            <div className="field-group">
              <label className="field-label" htmlFor="rem-note">
                Context (optional)
              </label>
              <input
                id="rem-note"
                className="modal-input"
                type="text"
                maxLength={120}
                placeholder="e.g. From chat"
                value={formNote}
                onChange={(event) => setFormNote(event.target.value)}
              />
            </div>
          </div>
          <div className="modal-footer">
            {editingId && (
              <button
                type="button"
                className="btn-danger-ghost"
                onClick={handleDeleteEditing}
              >
                Delete
              </button>
            )}
            <div className="modal-footer-right">
              {editingItem && (
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={() => {
                    handleToggleDone(editingItem.id);
                    setModalOpen(false);
                  }}
                >
                  {editingItem.done ? "Mark incomplete" : "Mark complete"}
                </button>
              )}
              <button
                type="button"
                className="btn-secondary"
                onClick={() => setModalOpen(false)}
              >
                Cancel
              </button>
              <button type="submit" className="btn-primary">
                {editingId ? "Save changes" : "Add reminder"}
              </button>
            </div>
          </div>
        </form>
      </dialog>
    </>
  );
}
