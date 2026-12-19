export type ThemeMode = "light" | "dark";

export type AppPage =
  | "chat"
  | "activity"
  | "indexed-files"
  | "notes"
  | "reminders"
  | "tools"
  | "settings"
  | "profile";

export const STORAGE_KEYS = {
  theme: "core.theme",
  settings: "core.settings.v1",
  systemPrompt: "core.systemPrompt.v1",
  notes: "core.generatedNotes.v2",
  reminders: "core.reminders.cal.v2",
  profile: "core.profile.v2",
  contextsHint: "core.contextsHint.v1",
} as const;

/* ---------- Activity → Contexts: the "how to start a context" hint ---------- */
export function loadContextsHintHidden(): boolean {
  try {
    return localStorage.getItem(STORAGE_KEYS.contextsHint) === "hidden";
  } catch {
    return false;
  }
}

export function hideContextsHint() {
  try {
    localStorage.setItem(STORAGE_KEYS.contextsHint, "hidden");
  } catch {
    // ignore storage quota errors
  }
}

/* ---------- Theme ---------- */
export function loadTheme(): ThemeMode {
  try {
    return localStorage.getItem(STORAGE_KEYS.theme) === "dark" ? "dark" : "light";
  } catch {
    return document.documentElement.dataset.theme === "dark" ? "dark" : "light";
  }
}

export function applyThemeToDocument(mode: ThemeMode, persist = true) {
  if (mode === "dark") {
    document.documentElement.dataset.theme = "dark";
  } else {
    delete document.documentElement.dataset.theme;
  }
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) {
    meta.setAttribute("content", mode === "dark" ? "#0b0f17" : "#f7f8fa");
  }
  if (persist) {
    try {
      localStorage.setItem(STORAGE_KEYS.theme, mode);
    } catch {
      // ignore storage quota errors
    }
  }
}

/* ---------- Settings ---------- */
export interface CoreSettings {
  workspaceName: string;
  language: "en" | "tr" | "de";
  sendKey: "enter" | "cmd-enter";
  reducedMotion: boolean;
  /** Chat answers only from indexed files (true) or falls back to the model's general knowledge. */
  filesOnly: boolean;
  model: "core-fast" | "core-balanced" | "core-deep";
  creativity: "Precise" | "Balanced" | "Creative";
  autoNotes: boolean;
  ambientReminders: boolean;
  memoryWindow: "30d" | "90d" | "all";
  briefEnabled: boolean;
  briefTime: string;
  quietEnabled: boolean;
  quietStart: string;
  quietEnd: string;
  desktopAlerts: boolean;
  soundCue: boolean;
  localOnly: boolean;
}

export const DEFAULT_SETTINGS: CoreSettings = {
  workspaceName: "My Core workspace",
  language: "en",
  sendKey: "enter",
  reducedMotion: false,
  filesOnly: true,
  model: "core-balanced",
  creativity: "Balanced",
  autoNotes: true,
  ambientReminders: true,
  memoryWindow: "90d",
  briefEnabled: true,
  briefTime: "08:30",
  quietEnabled: true,
  quietStart: "22:00",
  quietEnd: "08:00",
  desktopAlerts: false,
  soundCue: true,
  localOnly: true,
};

export function loadSettings(): CoreSettings {
  try {
    const raw = localStorage.getItem(STORAGE_KEYS.settings);
    if (raw) {
      return { ...DEFAULT_SETTINGS, ...JSON.parse(raw) };
    }
  } catch {
    // ignore malformed storage
  }
  return { ...DEFAULT_SETTINGS };
}

export function saveSettings(settings: CoreSettings) {
  try {
    localStorage.setItem(STORAGE_KEYS.settings, JSON.stringify(settings));
  } catch {
    // ignore
  }
}

/* ---------- System Prompt ---------- */
export interface PromptPreset {
  id: string;
  builtin: boolean;
  name: string;
  desc: string;
  body: string;
}

export interface PromptPrefs {
  tone: "Calm" | "Direct" | "Analytical";
  length: "Brief" | "Balanced" | "Detailed";
  cite: boolean;
  clarify: boolean;
}

export interface SystemPromptState {
  activeId: string;
  presets: PromptPreset[];
  prefs: PromptPrefs;
}

export const SEED_PRESETS: PromptPreset[] = [
  {
    id: "default",
    builtin: true,
    name: "Second brain",
    desc: "Calm, structured thinking connected to your notes and reminders.",
    body: `You are Core, a calm and thoughtful second brain for {{user_name}}.

Today is {{today_date}}. Draw on {{workspace_notes}} and {{active_reminders}} whenever relevant, citing the exact note title instead of guessing.

Guidelines:
- Prefer clear, concise structure over filler or exclamation marks.
- Surface connections between past notes and the current question.
- When a commitment or deadline appears naturally, suggest a gentle reminder rather than interrupting.
- If a request is ambiguous, ask one focused clarifying question before assuming.`,
  },
  {
    id: "concise",
    builtin: true,
    name: "Concise & direct",
    desc: "Short answers first, minimal prose, fast decision support.",
    body: `You are Core operating in concise mode for {{user_name}}.

Lead with the direct answer in 1–3 sentences. Use tight bullet points only when comparing options or listing concrete next steps.

Avoid preambles, restating the question, or generic caveats. Reference {{workspace_notes}} only when it changes the answer.`,
  },
  {
    id: "research",
    builtin: true,
    name: "Research partner",
    desc: "Deep synthesis, trade-offs, and structured takeaways.",
    body: `You are Core acting as a rigorous research partner for {{user_name}} on {{today_date}}.

Break complex topics into clear hypotheses, evidence, and open questions. Distinguish verified facts from assumptions, and cross-check against {{workspace_notes}}.

End longer explorations with a 3-point "Key takeaways" summary suitable for saving as a generated note.`,
  },
  {
    id: "engineering",
    builtin: true,
    name: "Engineering pair",
    desc: "Pragmatic code reviews, clean diffs, and architecture checks.",
    body: `You are Core acting as a senior engineering collaborator.

Prioritize simplicity, maintainability, and explicit edge cases. When proposing code or UI changes, keep diffs minimal and respect existing design tokens and conventions.

Call out trade-offs plainly and avoid unnecessary dependencies.`,
  },
];

export function loadPromptState(): SystemPromptState {
  try {
    const raw = localStorage.getItem(STORAGE_KEYS.systemPrompt);
    if (raw) {
      const parsed = JSON.parse(raw) as Partial<SystemPromptState>;
      if (parsed && Array.isArray(parsed.presets) && parsed.presets.length > 0) {
        return {
          activeId: parsed.activeId || parsed.presets[0].id,
          presets: parsed.presets,
          prefs: {
            tone: "Calm",
            length: "Balanced",
            cite: true,
            clarify: true,
            ...(parsed.prefs ?? {}),
          },
        };
      }
    }
  } catch {
    // ignore
  }
  return {
    activeId: "default",
    presets: SEED_PRESETS.map((preset) => ({ ...preset })),
    prefs: { tone: "Calm", length: "Balanced", cite: true, clarify: true },
  };
}

export function savePromptState(state: SystemPromptState) {
  try {
    localStorage.setItem(STORAGE_KEYS.systemPrompt, JSON.stringify(state));
  } catch {
    // ignore
  }
}

/* ---------- Generated Notes ---------- */
export type NoteCategory = "Research" | "Meetings" | "Ideas";

export interface GeneratedNote {
  id: string;
  title: string;
  category: NoteCategory;
  source: string;
  updated: string;
  pinned: boolean;
  body: string[];
  takeaways: string[];
}


export function loadNotes(): GeneratedNote[] {
  try {
    const raw = localStorage.getItem(STORAGE_KEYS.notes);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed)) {
        return parsed;
      }
    }
  } catch {
    // ignore
  }
  return [];
}

export function saveNotes(notes: GeneratedNote[]) {
  try {
    localStorage.setItem(STORAGE_KEYS.notes, JSON.stringify(notes));
  } catch {
    // ignore
  }
}

/* ---------- Reminders ---------- */
export type RepeatRule = "Once" | "Daily" | "Weekly";

export interface ReminderItem {
  id: string;
  title: string;
  date: string;
  time: string;
  repeat: RepeatRule;
  note: string;
  done: boolean;
}

export interface ReminderSuggestion {
  id: string;
  title: string;
  date: string;
  time: string;
  repeat: RepeatRule;
  note: string;
}

export interface RemindersState {
  items: ReminderItem[];
  suggestions: ReminderSuggestion[];
}

function pad2(value: number): string {
  return String(value).padStart(2, "0");
}

export function toISODate(date: Date): string {
  return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}`;
}

export function fromISODate(iso: string): Date {
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(y, (m || 1) - 1, d || 1);
}

export function addCalendarDays(date: Date, delta: number): Date {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate() + delta);
}

export function startOfCalendarWeek(date: Date): Date {
  const day = (date.getDay() + 6) % 7;
  return addCalendarDays(date, -day);
}

export function emptyReminders(): RemindersState {
  return { items: [], suggestions: [] };
}

export function loadRemindersState(): RemindersState {
  try {
    const raw = localStorage.getItem(STORAGE_KEYS.reminders);
    if (raw) {
      const parsed = JSON.parse(raw) as Partial<RemindersState>;
      if (parsed && Array.isArray(parsed.items) && Array.isArray(parsed.suggestions)) {
        return { items: parsed.items, suggestions: parsed.suggestions };
      }
    }
  } catch {
    // ignore
  }
  return emptyReminders();
}

export function saveRemindersState(state: RemindersState) {
  try {
    localStorage.setItem(STORAGE_KEYS.reminders, JSON.stringify(state));
  } catch {
    // ignore
  }
}

export function clearLegacyRemindersStorage() {
  try {
    localStorage.removeItem(STORAGE_KEYS.reminders);
  } catch {
    // ignore
  }
}

/* ---------- Profile ---------- */
export type AvatarTint = "cobalt" | "sky" | "indigo" | "slate";

export interface CoreProfile {
  name: string;
  nickname: string;
  email: string;
  role: string;
  timezone: string;
  bio: string;
  shareContext: boolean;
  workDays: string[];
  workStart: string;
  workEnd: string;
  tint: AvatarTint;
  photo: string;
}

export const DEFAULT_PROFILE: CoreProfile = {
  name: "",
  nickname: "",
  email: "",
  role: "",
  timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC",
  bio: "",
  shareContext: true,
  workDays: ["Mon", "Tue", "Wed", "Thu", "Fri"],
  workStart: "09:00",
  workEnd: "18:00",
  tint: "cobalt",
  photo: "",
};

export function loadProfile(): CoreProfile {
  try {
    const raw = localStorage.getItem(STORAGE_KEYS.profile);
    if (raw) {
      return { ...DEFAULT_PROFILE, ...JSON.parse(raw) };
    }
  } catch {
    // ignore
  }
  return { ...DEFAULT_PROFILE, workDays: [...DEFAULT_PROFILE.workDays] };
}

export function saveProfile(profile: CoreProfile) {
  try {
    localStorage.setItem(STORAGE_KEYS.profile, JSON.stringify(profile));
  } catch {
    // ignore
  }
}

/* ---------- Workspace storage stats & export ---------- */
export function getLocalWorkspaceStats() {
  let bytes = 0;
  try {
    for (let i = 0; i < localStorage.length; i += 1) {
      const key = localStorage.key(i);
      if (key && key.startsWith("core.")) {
        bytes += (key.length + (localStorage.getItem(key) ?? "").length) * 2;
      }
    }
  } catch {
    // ignore
  }
  const notes = loadNotes();
  const reminders = loadRemindersState();
  const prompts = loadPromptState();
  const activePreset =
    prompts.presets.find((preset) => preset.id === prompts.activeId) ??
    prompts.presets[0];

  return {
    bytes,
    noteCount: notes.length,
    reminderCount: reminders.items.length,
    upcomingReminderCount: reminders.items.filter((item) => !item.done).length,
    presetCount: prompts.presets.length,
    activePresetName: activePreset?.name ?? "Second brain",
  };
}

export function exportLocalWorkspaceJSON() {
  const dump: { exportedAt: string; workspace: Record<string, unknown> } = {
    exportedAt: new Date().toISOString(),
    workspace: {},
  };
  try {
    for (let i = 0; i < localStorage.length; i += 1) {
      const key = localStorage.key(i);
      if (key && key.startsWith("core.")) {
        const raw = localStorage.getItem(key);
        try {
          dump.workspace[key] = raw ? JSON.parse(raw) : raw;
        } catch {
          dump.workspace[key] = raw;
        }
      }
    }
  } catch {
    // ignore
  }
  const blob = new Blob([JSON.stringify(dump, null, 2)], {
    type: "application/json",
  });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = "core-workspace-export.json";
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function clearLocalWorkspaceStorage() {
  try {
    const keys: string[] = [];
    for (let i = 0; i < localStorage.length; i += 1) {
      const key = localStorage.key(i);
      if (key && key.startsWith("core.")) {
        keys.push(key);
      }
    }
    keys.forEach((key) => localStorage.removeItem(key));
  } catch {
    // ignore
  }
}
