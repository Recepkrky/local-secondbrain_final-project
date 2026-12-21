import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type FormEvent,
} from "react";
import {
  acceptReminderSuggestion,
  completeReminder,
  createReminder,
  deleteReminder,
  dismissReminderSuggestion,
  getReminderSettings,
  importReminders,
  listReminders,
  listReminderSuggestions,
  setReminderSettings,
  updateReminder,
  type BackendError,
  type ReminderRecord,
  type ReminderRepeat,
  type ReminderSettings,
  type ReminderSourceKind,
  type ReminderSuggestionKind,
  type ReminderSuggestionRecord,
} from "../backend";
import {
  CheckIcon,
  ChevronLeftIcon,
  ChevronRightIcon,
  CloseIcon,
  PlusIcon,
  RefreshIcon,
  WorkspaceIcon,
} from "../components/Icons";
import { Topbar, type TopbarSharedProps } from "../components/Topbar";
import {
  addCalendarDays,
  clearLegacyRemindersStorage,
  fromISODate,
  loadRemindersState,
  startOfCalendarWeek,
  toISODate,
} from "../storage";
import { toBackendError } from "../utils";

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

function splitLocalDue(due: string | null): {
  dateISO: string | null;
  timeHHMM: string;
} {
  if (!due) {
    return { dateISO: null, timeHHMM: "" };
  }
  const parsed = new Date(due);
  if (Number.isNaN(parsed.getTime())) {
    return { dateISO: null, timeHHMM: "" };
  }
  return {
    dateISO: toISODate(parsed),
    timeHHMM: `${pad2(parsed.getHours())}:${pad2(parsed.getMinutes())}`,
  };
}

function buildLocalDue(
  dateISO: string,
  timeHHMM: string,
  allDay: boolean,
): string | null {
  const trimmedDate = dateISO.trim();
  if (!trimmedDate) {
    return null;
  }
  if (allDay || !timeHHMM.trim()) {
    return trimmedDate;
  }
  const [y, m, d] = trimmedDate.split("-").map(Number);
  const [hh, mm] = timeHHMM.trim().split(":").map(Number);
  const local = new Date(y, (m || 1) - 1, d || 1, hh || 0, mm || 0, 0);
  const offsetMin = -local.getTimezoneOffset();
  const sign = offsetMin >= 0 ? "+" : "-";
  const absOff = Math.abs(offsetMin);
  return `${trimmedDate}T${pad2(hh || 0)}:${pad2(mm || 0)}:00${sign}${pad2(Math.floor(absOff / 60))}:${pad2(absOff % 60)}`;
}

function formatDueSummary(due: string | null, allDay: boolean): string {
  const { dateISO, timeHHMM } = splitLocalDue(due);
  if (!dateISO) {
    return "No date";
  }
  const d = fromISODate(dateISO);
  const dayLabel = `${MONTHS_SHORT[d.getMonth()]} ${d.getDate()}`;
  return allDay ? `${dayLabel} · All day` : `${dayLabel} · ${timeHHMM}`;
}

function sourceChipLabel(kind: ReminderSourceKind): string | null {
  switch (kind) {
    case "email":
      return "Email";
    case "email_sent":
      return "Sent email";
    case "video":
      return "YouTube";
    case "calendar":
      return "Calendar";
    case "course":
      return "Course site";
    case "import":
      return "Imported";
    default:
      return null;
  }
}

function suggestionSourceLabel(suggestion: ReminderSuggestionRecord): string {
  const title = suggestion.sourceTitle.trim();
  if (suggestion.sourceKind === "email") {
    return title ? `From email: ${title}` : "From email";
  }
  if (suggestion.sourceKind === "email_sent") {
    return title ? `From sent email: ${title}` : "From sent email";
  }
  if (suggestion.sourceKind === "video") {
    return title ? `From YouTube: ${title}` : "From YouTube";
  }
  if (suggestion.sourceKind === "calendar") {
    return title ? `From Calendar: ${title}` : "From Calendar";
  }
  if (suggestion.sourceKind === "course") {
    return title ? `From course site: ${title}` : "From course site";
  }
  return title || "Suggested";
}

function kindLabel(kind: ReminderSuggestionKind): string {
  switch (kind) {
    case "deadline":
      return "Deadline";
    case "meeting":
      return "Meeting";
    case "todo":
      return "To-do";
    case "commitment":
      return "Commitment";
    case "watch_later":
      return "Watch later";
    case "continue":
      return "Continue";
  }
}

function repeatLabel(repeat: ReminderRepeat): string {
  if (repeat === "daily") return "Daily";
  if (repeat === "weekly") return "Weekly";
  return "";
}

interface InlineSuggestionDraft {
  id: number;
  title: string;
  date: string;
  time: string;
  allDay: boolean;
  repeat: ReminderRepeat;
}

interface RemindersPageProps {
  topbar: TopbarSharedProps;
  remindersVersion: number;
  onNotify: (message: string) => void;
}

export function RemindersPage({
  topbar,
  remindersVersion,
  onNotify,
}: RemindersPageProps) {
  const today = useMemo(() => new Date(), []);
  const todayISO = useMemo(() => toISODate(today), [today]);

  const [reminders, setReminders] = useState<ReminderRecord[]>([]);
  const [suggestions, setSuggestions] = useState<ReminderSuggestionRecord[]>([]);
  const [reminderSettings, setReminderSettingsState] =
    useState<ReminderSettings | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<BackendError | null>(null);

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
  const [editingId, setEditingId] = useState<number | null>(null);
  const [formTitle, setFormTitle] = useState("");
  const [formDate, setFormDate] = useState(todayISO);
  const [formTime, setFormTime] = useState("15:00");
  const [formAllDay, setFormAllDay] = useState(false);
  const [formRepeat, setFormRepeat] = useState<ReminderRepeat>("once");
  const [formNote, setFormNote] = useState("");

  // Inline suggestion edit state
  const [editingSuggestion, setEditingSuggestion] =
    useState<InlineSuggestionDraft | null>(null);

  const modalRef = useRef<HTMLDialogElement>(null);
  const titleInputRef = useRef<HTMLInputElement>(null);
  const importedOnceRef = useRef(false);
  const loadSerialRef = useRef(0);

  const loadAll = useCallback(async () => {
    const serial = ++loadSerialRef.current;
    setLoading(true);
    setError(null);
    try {
      if (!importedOnceRef.current) {
        importedOnceRef.current = true;
        const legacy = loadRemindersState();
        if (legacy.items.length > 0) {
          const result = await importReminders(legacy.items);
          clearLegacyRemindersStorage();
          if (result.imported > 0) {
            onNotify(
              `Imported ${result.imported} ${result.imported === 1 ? "reminder" : "reminders"} from local storage.`,
            );
          } else {
            onNotify("Cleared legacy local reminder storage.");
          }
        }
      }
      const [remRes, sugRes, setRes] = await Promise.all([
        listReminders({ includeDone: true }),
        listReminderSuggestions(),
        getReminderSettings(),
      ]);
      if (serial !== loadSerialRef.current) {
        return;
      }
      setReminders(remRes.reminders);
      setSuggestions(sugRes.suggestions);
      setReminderSettingsState(setRes);
    } catch (cause) {
      if (serial === loadSerialRef.current) {
        setError(toBackendError(cause));
      }
    } finally {
      if (serial === loadSerialRef.current) {
        setLoading(false);
      }
    }
  }, [onNotify]);

  useEffect(() => {
    void loadAll();
  }, [remindersVersion, loadAll]);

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

  const enrichedReminders = useMemo(
    () =>
      reminders.map((item) => {
        const { dateISO, timeHHMM } = splitLocalDue(item.due);
        return {
          ...item,
          done: item.status === "done",
          dateISO,
          timeLabel: dateISO ? (item.allDay ? "All day" : timeHHMM) : "No date",
          timeHHMM,
        };
      }),
    [reminders],
  );

  function itemsForDate(iso: string) {
    return enrichedReminders
      .filter((item) => item.dateISO === iso)
      .sort(
        (a, b) =>
          Number(a.done) - Number(b.done) ||
          Number(b.allDay) - Number(a.allDay) ||
          a.timeHHMM.localeCompare(b.timeHHMM),
      );
  }

  const undatedItems = useMemo(
    () =>
      enrichedReminders
        .filter((item) => item.dateISO === null)
        .sort((a, b) => Number(a.done) - Number(b.done) || a.id - b.id),
    [enrichedReminders],
  );

  function openCreateModal(dateISO = selectedISO, time = "15:00") {
    setEditingId(null);
    setFormTitle("");
    setFormDate(dateISO || todayISO);
    setFormTime(time);
    setFormAllDay(false);
    setFormRepeat("once");
    setFormNote("");
    setModalOpen(true);
  }

  function openEditModal(item: (typeof enrichedReminders)[number]) {
    setEditingId(item.id);
    setFormTitle(item.title);
    setFormDate(item.dateISO ?? "");
    setFormTime(item.timeHHMM || "15:00");
    setFormAllDay(item.allDay);
    setFormRepeat(item.repeat || "once");
    setFormNote(item.note || "");
    setModalOpen(true);
  }

  async function handleToggleDone(item: (typeof enrichedReminders)[number]) {
    if (busy) {
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const nextDone = !item.done;
      await completeReminder(item.id, nextDone);
      await loadAll();
      if (nextDone && item.repeat !== "once") {
        onNotify("Moved to next occurrence.");
      } else {
        onNotify(nextDone ? "Reminder completed." : "Reminder reopened.");
      }
    } catch (cause) {
      setError(toBackendError(cause));
    } finally {
      setBusy(false);
    }
  }

  async function handleDeleteEditing() {
    if (!editingId || busy) {
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await deleteReminder(editingId);
      setModalOpen(false);
      await loadAll();
      onNotify("Reminder deleted.");
    } catch (cause) {
      setError(toBackendError(cause));
    } finally {
      setBusy(false);
    }
  }

  async function handleSubmitModal(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const title = formTitle.trim();
    if (!title || busy) {
      return;
    }
    const due = buildLocalDue(formDate, formTime, formAllDay);
    const payload = {
      title,
      due,
      allDay: formDate.trim() ? formAllDay : false,
      repeat: formRepeat,
      note: formNote.trim(),
    };
    setBusy(true);
    setError(null);
    try {
      if (editingId) {
        await updateReminder({ id: editingId, ...payload });
        onNotify("Reminder updated.");
      } else {
        await createReminder(payload);
        onNotify("Reminder added.");
      }
      if (formDate.trim()) {
        const nextCursor = fromISODate(formDate.trim());
        setSelectedISO(formDate.trim());
        setCursorDate(nextCursor);
        setMiniCursor(
          new Date(nextCursor.getFullYear(), nextCursor.getMonth(), 1),
        );
      }
      setModalOpen(false);
      await loadAll();
    } catch (cause) {
      setError(toBackendError(cause));
    } finally {
      setBusy(false);
    }
  }

  async function handleAcceptSuggestion(
    suggestion: ReminderSuggestionRecord,
    overrides?: InlineSuggestionDraft,
  ) {
    if (busy) {
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const params = overrides
        ? {
            id: suggestion.id,
            title: overrides.title.trim() || suggestion.title,
            due: buildLocalDue(overrides.date, overrides.time, overrides.allDay),
            allDay: overrides.date.trim() ? overrides.allDay : false,
            repeat: overrides.repeat,
          }
        : { id: suggestion.id };
      const res = await acceptReminderSuggestion(params);
      setEditingSuggestion(null);
      const { dateISO } = splitLocalDue(res.reminder.due);
      if (dateISO) {
        const nextCursor = fromISODate(dateISO);
        setSelectedISO(dateISO);
        setCursorDate(nextCursor);
        setMiniCursor(
          new Date(nextCursor.getFullYear(), nextCursor.getMonth(), 1),
        );
      }
      await loadAll();
      onNotify("Added to calendar.");
    } catch (cause) {
      setError(toBackendError(cause));
    } finally {
      setBusy(false);
    }
  }

  function startEditSuggestion(suggestion: ReminderSuggestionRecord) {
    const { dateISO, timeHHMM } = splitLocalDue(suggestion.due);
    setEditingSuggestion({
      id: suggestion.id,
      title: suggestion.title,
      date: dateISO ?? selectedISO,
      time: timeHHMM || "10:00",
      allDay: dateISO ? suggestion.allDay : false,
      repeat: suggestion.repeat,
    });
  }

  async function handleDismissSuggestion(id: number) {
    if (busy) {
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await dismissReminderSuggestion(id);
      if (editingSuggestion?.id === id) {
        setEditingSuggestion(null);
      }
      await loadAll();
      onNotify("Suggestion dismissed.");
    } catch (cause) {
      setError(toBackendError(cause));
    } finally {
      setBusy(false);
    }
  }

  async function handleToggleSetting(key: keyof ReminderSettings) {
    if (!reminderSettings || busy) {
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const next = await setReminderSettings({ [key]: !reminderSettings[key] });
      setReminderSettingsState(next);
      onNotify("Reminder suggestion settings updated.");
    } catch (cause) {
      setError(toBackendError(cause));
    } finally {
      setBusy(false);
    }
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

  function handleModalBackdropClick(
    event: React.MouseEvent<HTMLDialogElement>,
  ) {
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
    ? (enrichedReminders.find((item) => item.id === editingId) ?? null)
    : null;

  // Mini calendar dates
  const datesWithPending = useMemo(
    () =>
      new Set(
        enrichedReminders
          .filter((item) => !item.done && item.dateISO !== null)
          .map((item) => item.dateISO as string),
      ),
    [enrichedReminders],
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
    const map = new Map<string, (typeof enrichedReminders)[number][]>();
    enrichedReminders
      .filter((item) => item.dateISO !== null)
      .sort(
        (a, b) =>
          (a.dateISO ?? "").localeCompare(b.dateISO ?? "") ||
          a.timeHHMM.localeCompare(b.timeHHMM),
      )
      .forEach((item) => {
        const key = item.dateISO as string;
        const list = map.get(key) ?? [];
        list.push(item);
        map.set(key, list);
      });
    return Array.from(map.entries());
  }, [enrichedReminders]);

  const startHour = 7;
  const endHour = 22;
  const hourHeight = 56;
  const hours = useMemo(
    () =>
      Array.from({ length: endHour - startHour + 1 }, (_, i) => startHour + i),
    [],
  );
  const nowMinutes = today.getHours() * 60 + today.getMinutes();

  return (
    <>
      <Topbar
        {...topbar}
        pageTitle="Reminders"
        actions={
          <div style={{ display: "flex", gap: 8 }}>
            <button
              type="button"
              className="btn-secondary"
              disabled={loading}
              onClick={() => void loadAll()}
            >
              <RefreshIcon />
              <span>{loading ? "Refreshing…" : "Refresh"}</span>
            </button>
            <button
              type="button"
              id="new-reminder-btn"
              className="btn-primary"
              onClick={() => openCreateModal(selectedISO)}
            >
              <PlusIcon />
              <span>New reminder</span>
            </button>
          </div>
        }
      />

      <main id="main" className="page-main">
        {error && (
          <div className="error-box" role="alert">
            <div className="error-box-header">
              <span className="error-code">{error.code}</span>
            </div>
            <p className="error-message">{error.message}</p>
            <div style={{ marginTop: 10 }}>
              <button
                type="button"
                className="btn-secondary btn-xs"
                onClick={() => void loadAll()}
              >
                Retry
              </button>
            </div>
          </div>
        )}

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
                {loading && reminders.length === 0 ? (
                  <p className="side-empty">Loading reminders…</p>
                ) : selectedDayItems.length === 0 ? (
                  <p className="side-empty">No reminders on this day.</p>
                ) : (
                  selectedDayItems.map((item) => {
                    const chip = sourceChipLabel(item.sourceKind);
                    return (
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
                          disabled={busy}
                          onClick={() => void handleToggleDone(item)}
                        >
                          <CheckIcon />
                        </button>
                        <div
                          className="side-item-body"
                          onClick={() => openEditModal(item)}
                        >
                          <span className="side-item-title">{item.title}</span>
                          <span className="side-item-meta">
                            {[item.timeLabel, repeatLabel(item.repeat)]
                              .filter(Boolean)
                              .join(" · ")}
                            {chip && (
                              <span className="reminder-source-chip">
                                {chip}
                              </span>
                            )}
                          </span>
                        </div>
                      </div>
                    );
                  })
                )}
              </div>
            </section>

            {undatedItems.length > 0 && (
              <section className="aside-card" aria-label="Unscheduled reminders">
                <div className="aside-card-head">
                  <h3 className="aside-card-title">Unscheduled</h3>
                  <span className="badge badge-muted">
                    {undatedItems.length}
                  </span>
                </div>
                <div className="side-day-list">
                  {undatedItems.map((item) => {
                    const chip = sourceChipLabel(item.sourceKind);
                    return (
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
                          disabled={busy}
                          onClick={() => void handleToggleDone(item)}
                        >
                          <CheckIcon />
                        </button>
                        <div
                          className="side-item-body"
                          onClick={() => openEditModal(item)}
                        >
                          <span className="side-item-title">{item.title}</span>
                          <span className="side-item-meta">
                            No date
                            {chip && (
                              <span className="reminder-source-chip">
                                {chip}
                              </span>
                            )}
                          </span>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </section>
            )}

            <section
              className="suggestion-card"
              aria-label="Reminder suggestions"
            >
              <div className="aside-card-head">
                <h3
                  className="aside-card-title"
                  style={{ color: "var(--blue-sub)" }}
                >
                  Suggestions
                </h3>
                <span className="badge">{suggestions.length}</span>
              </div>
              <div className="side-day-list">
                {loading && suggestions.length === 0 ? (
                  <p className="side-empty">Checking suggestions…</p>
                ) : suggestions.length === 0 ? (
                  <p className="side-empty">
                    No pending suggestions from emails, calendar, courses, or
                    videos.
                  </p>
                ) : (
                  suggestions.map((suggestion) => {
                    const isEditing = editingSuggestion?.id === suggestion.id;
                    return (
                      <div key={suggestion.id} className="suggestion-mini">
                        {isEditing && editingSuggestion ? (
                          <form
                            className="suggestion-edit-form"
                            onSubmit={(event) => {
                              event.preventDefault();
                              void handleAcceptSuggestion(
                                suggestion,
                                editingSuggestion,
                              );
                            }}
                          >
                            <input
                              type="text"
                              className="modal-input suggestion-edit-input"
                              aria-label="Suggestion title"
                              required
                              maxLength={200}
                              value={editingSuggestion.title}
                              onChange={(event) =>
                                setEditingSuggestion({
                                  ...editingSuggestion,
                                  title: event.target.value,
                                })
                              }
                            />
                            <div className="suggestion-edit-row">
                              <input
                                type="date"
                                className="modal-input suggestion-edit-input"
                                aria-label="Suggestion date"
                                value={editingSuggestion.date}
                                onChange={(event) =>
                                  setEditingSuggestion({
                                    ...editingSuggestion,
                                    date: event.target.value,
                                  })
                                }
                              />
                              {!editingSuggestion.allDay && (
                                <input
                                  type="time"
                                  className="modal-input suggestion-edit-input"
                                  aria-label="Suggestion time"
                                  value={editingSuggestion.time}
                                  onChange={(event) =>
                                    setEditingSuggestion({
                                      ...editingSuggestion,
                                      time: event.target.value,
                                    })
                                  }
                                />
                              )}
                            </div>
                            <div className="suggestion-edit-row">
                              <label className="suggestion-allday-check">
                                <input
                                  type="checkbox"
                                  checked={editingSuggestion.allDay}
                                  onChange={(event) =>
                                    setEditingSuggestion({
                                      ...editingSuggestion,
                                      allDay: event.target.checked,
                                    })
                                  }
                                />
                                <span>All day</span>
                              </label>
                              <select
                                className="modal-select suggestion-edit-input"
                                aria-label="Suggestion repeat"
                                value={editingSuggestion.repeat}
                                onChange={(event) =>
                                  setEditingSuggestion({
                                    ...editingSuggestion,
                                    repeat: event.target
                                      .value as ReminderRepeat,
                                  })
                                }
                              >
                                <option value="once">Once</option>
                                <option value="daily">Daily</option>
                                <option value="weekly">Weekly</option>
                              </select>
                            </div>
                            <div className="suggestion-mini-actions">
                              <button
                                type="submit"
                                className="btn-primary btn-xs"
                                disabled={busy}
                              >
                                Save &amp; accept
                              </button>
                              <button
                                type="button"
                                className="btn-secondary btn-xs"
                                disabled={busy}
                                onClick={() => setEditingSuggestion(null)}
                              >
                                Cancel
                              </button>
                            </div>
                          </form>
                        ) : (
                          <>
                            <div className="suggestion-mini-head">
                              <strong>{suggestion.title}</strong>
                              <span className="badge badge-muted">
                                {kindLabel(suggestion.kind)}
                              </span>
                            </div>
                            <span className="suggestion-meta">
                              {formatDueSummary(
                                suggestion.due,
                                suggestion.allDay,
                              )}
                            </span>
                            <span className="suggestion-source">
                              {suggestionSourceLabel(suggestion)}
                            </span>
                            {suggestion.sourceQuote && (
                              <blockquote className="suggestion-quote">
                                “{suggestion.sourceQuote}”
                              </blockquote>
                            )}
                            <div className="suggestion-mini-actions">
                              <button
                                type="button"
                                className="btn-primary btn-xs"
                                disabled={busy}
                                onClick={() =>
                                  void handleAcceptSuggestion(suggestion)
                                }
                              >
                                Accept
                              </button>
                              <button
                                type="button"
                                className="btn-secondary btn-xs"
                                disabled={busy}
                                onClick={() => startEditSuggestion(suggestion)}
                              >
                                Edit &amp; accept
                              </button>
                              <button
                                type="button"
                                className="btn-secondary btn-xs"
                                disabled={busy}
                                onClick={() =>
                                  void handleDismissSuggestion(suggestion.id)
                                }
                              >
                                Dismiss
                              </button>
                            </div>
                          </>
                        )}
                      </div>
                    );
                  })
                )}
              </div>
            </section>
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
                              <span className="cal-chip-time">
                                {item.allDay ? "All day" : item.timeHHMM}
                              </span>
                              <span className="cal-chip-text">
                                {item.title}
                              </span>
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
                          const [hh, mm] = (
                            item.allDay ? "07:00" : item.timeHHMM || "09:00"
                          )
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
                              <span>{item.timeLabel}</span>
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
              (agendaGroups.length === 0 && undatedItems.length === 0 ? (
                <div className="empty-state" style={{ margin: 24 }}>
                  <WorkspaceIcon name="reminders" />
                  <h3>
                    {loading ? "Loading reminders…" : "No scheduled reminders"}
                  </h3>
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
                          {items.map((item) => {
                            const chip = sourceChipLabel(item.sourceKind);
                            return (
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
                                  disabled={busy}
                                  onClick={() => void handleToggleDone(item)}
                                >
                                  <CheckIcon />
                                </button>
                                <span className="agenda-row-time">
                                  {item.timeLabel}
                                </span>
                                <div
                                  className="agenda-row-copy"
                                  onClick={() => openEditModal(item)}
                                >
                                  <p className="agenda-row-title">
                                    {item.title}
                                    {chip && (
                                      <span className="reminder-source-chip">
                                        {chip}
                                      </span>
                                    )}
                                  </p>
                                  <p className="agenda-row-sub">
                                    {[
                                      item.note,
                                      item.repeat !== "once"
                                        ? `Repeats ${item.repeat}`
                                        : "",
                                    ]
                                      .filter(Boolean)
                                      .join(" · ") || "Workspace reminder"}
                                  </p>
                                </div>
                              </div>
                            );
                          })}
                        </div>
                      </div>
                    );
                  })}

                  {undatedItems.length > 0 && (
                    <div className="agenda-day">
                      <div className="agenda-date">
                        <span className="agenda-day-num">—</span>
                        <span className="agenda-day-label">Unscheduled</span>
                      </div>
                      <div className="agenda-events">
                        {undatedItems.map((item) => {
                          const chip = sourceChipLabel(item.sourceKind);
                          return (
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
                                disabled={busy}
                                onClick={() => void handleToggleDone(item)}
                              >
                                <CheckIcon />
                              </button>
                              <span className="agenda-row-time">No date</span>
                              <div
                                className="agenda-row-copy"
                                onClick={() => openEditModal(item)}
                              >
                                <p className="agenda-row-title">
                                  {item.title}
                                  {chip && (
                                    <span className="reminder-source-chip">
                                      {chip}
                                    </span>
                                  )}
                                </p>
                                <p className="agenda-row-sub">
                                  {item.note || "Workspace reminder"}
                                </p>
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  )}
                </div>
              ))}
          </div>
        </section>

        <section
          className="settings-card reminder-settings-card"
          aria-label="Reminder suggestion settings"
        >
          <div className="setting-rows">
            <div className="setting-row">
              <div className="setting-copy">
                <strong>Automatic suggestions</strong>
                <span>
                  Suggestions are made on this computer by the local model;
                  nothing leaves it.
                </span>
              </div>
              <div className="reminder-settings-toggles">
                <label className="reminder-toggle-item">
                  <span>From emails</span>
                  <span className="switch">
                    <input
                      type="checkbox"
                      aria-label="Suggest reminders from emails"
                      checked={Boolean(reminderSettings?.fromEmail)}
                      disabled={!reminderSettings || busy}
                      onChange={() => void handleToggleSetting("fromEmail")}
                    />
                    <span className="switch-track" />
                  </span>
                </label>
                <label className="reminder-toggle-item">
                  <span>From YouTube videos</span>
                  <span className="switch">
                    <input
                      type="checkbox"
                      aria-label="Suggest reminders from YouTube videos"
                      checked={Boolean(reminderSettings?.fromVideos)}
                      disabled={!reminderSettings || busy}
                      onChange={() => void handleToggleSetting("fromVideos")}
                    />
                    <span className="switch-track" />
                  </span>
                </label>
                <label className="reminder-toggle-item">
                  <span>From Google Calendar</span>
                  <span className="switch">
                    <input
                      type="checkbox"
                      aria-label="Suggest reminders from Google Calendar"
                      checked={Boolean(reminderSettings?.fromCalendar)}
                      disabled={!reminderSettings || busy}
                      onChange={() => void handleToggleSetting("fromCalendar")}
                    />
                    <span className="switch-track" />
                  </span>
                </label>
                <label className="reminder-toggle-item">
                  <span>From course site</span>
                  <span className="switch">
                    <input
                      type="checkbox"
                      aria-label="Suggest reminders from course site"
                      checked={Boolean(reminderSettings?.fromCourses)}
                      disabled={!reminderSettings || busy}
                      onChange={() => void handleToggleSetting("fromCourses")}
                    />
                    <span className="switch-track" />
                  </span>
                </label>
              </div>
            </div>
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
        <form
          className="modal-body"
          onSubmit={(event) => void handleSubmitModal(event)}
        >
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
              maxLength={200}
              placeholder="Remind me to…"
              value={formTitle}
              onChange={(event) => setFormTitle(event.target.value)}
            />
          </div>
          <div className="modal-grid-2">
            <div className="field-group">
              <label className="field-label" htmlFor="rem-date">
                Date (optional)
              </label>
              <input
                id="rem-date"
                className="modal-input"
                type="date"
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
                disabled={formAllDay || !formDate}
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
                  setFormRepeat(event.target.value as ReminderRepeat)
                }
              >
                <option value="once">Does not repeat</option>
                <option value="daily">Daily</option>
                <option value="weekly">Weekly</option>
              </select>
            </div>
            <div className="field-group" style={{ justifyContent: "flex-end" }}>
              <label className="suggestion-allday-check">
                <input
                  type="checkbox"
                  checked={formAllDay}
                  disabled={!formDate}
                  onChange={(event) => setFormAllDay(event.target.checked)}
                />
                <span>All-day reminder</span>
              </label>
            </div>
          </div>
          <div className="field-group">
            <label className="field-label" htmlFor="rem-note">
              Note (optional)
            </label>
            <textarea
              id="rem-note"
              className="modal-input"
              rows={2}
              maxLength={2000}
              placeholder="Details or context…"
              value={formNote}
              onChange={(event) => setFormNote(event.target.value)}
            />
          </div>
          {editingItem && editingItem.sourceQuote && (
            <div className="field-group">
              <span className="field-label">
                Source ({sourceChipLabel(editingItem.sourceKind) ?? "Captured"})
              </span>
              <blockquote className="suggestion-quote">
                “{editingItem.sourceQuote}”
              </blockquote>
            </div>
          )}
          <div className="modal-footer">
            {editingId && (
              <button
                type="button"
                className="btn-danger-ghost"
                disabled={busy}
                onClick={() => void handleDeleteEditing()}
              >
                Delete
              </button>
            )}
            <div className="modal-footer-right">
              {editingItem && (
                <button
                  type="button"
                  className="btn-secondary"
                  disabled={busy}
                  onClick={() => {
                    void handleToggleDone(editingItem);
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
              <button type="submit" className="btn-primary" disabled={busy}>
                {editingId ? "Save changes" : "Add reminder"}
              </button>
            </div>
          </div>
        </form>
      </dialog>
    </>
  );
}
