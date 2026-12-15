export type ThemeMode = "light" | "dark";

export type AppPage =
  | "chat"
  | "directories"
  | "notes"
  | "reminders"
  | "tools"
  | "settings"
  | "profile";

export const STORAGE_KEYS = {
  theme: "core.theme",
  settings: "core.settings.v1",
  systemPrompt: "core.systemPrompt.v1",
  notes: "core.generatedNotes.v1",
  reminders: "core.reminders.cal.v1",
  profile: "core.profile.v1",
} as const;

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

export const SEED_NOTES: GeneratedNote[] = [
  {
    id: "note-1",
    title: "Core interface principles & visual restraint",
    category: "Research",
    source: "Synthesized from chat · Design review",
    updated: "Today · 11:40",
    pinned: true,
    body: [
      "Keep every surface quiet and legible. Primary interactions rely on clear spacing, hairline dividers, and a single cobalt blue accent rather than heavy elevation or competing chrome.",
      "Workspace panels use translucent glass over the paper canvas so context feels attached to the conversation instead of interrupting it.",
    ],
    takeaways: [
      "Use #f7f8fa paper canvas with subtle cobalt tint only for active focus and primary controls.",
      "Preserve generous breathing room around reading columns (max 65–72ch line measure).",
      "Avoid nested cards when a clean hairline rule communicates hierarchy better.",
    ],
  },
  {
    id: "note-2",
    title: "Weekly sync — Memory indexing latency",
    category: "Meetings",
    source: "Synthesized from meeting transcript",
    updated: "Today · 09:15",
    pinned: true,
    body: [
      "Reviewed retrieval speed across recent notes and virtual directory embeddings. Cold queries dropped from 420ms to 165ms after moving chunk summaries into an incremental background pass.",
      "Next milestone focuses on keeping follow-up citations transparent so users can inspect which note informed an answer.",
    ],
    takeaways: [
      "Incremental summarization runs after 30 seconds of idle chat time.",
      "Attach source timestamps to every generated note automatically.",
      "Target sub-150ms local search filtering on desktop and mobile.",
    ],
  },
  {
    id: "note-3",
    title: "Ambient reminders from natural chat phrasing",
    category: "Ideas",
    source: "Synthesized from chat · Quick capture",
    updated: "Yesterday · 19:05",
    pinned: false,
    body: [
      'Whenever a conversation contains a soft commitment ("follow up with Deniz on Friday" or "revisit API limits next week"), Core can propose a gentle reminder without forcing a calendar modal.',
      "Dismissed suggestions should fade quietly and never nag twice for the same thread.",
    ],
    takeaways: [
      "Detect date/time intent inline and surface a one-click confirmation chip.",
      "Link each reminder back to the generated note for full context.",
    ],
  },
  {
    id: "note-4",
    title: "Local-first storage & export format notes",
    category: "Research",
    source: "Synthesized from chat · Architecture",
    updated: "Dec 10 · 16:22",
    pinned: false,
    body: [
      "Storing generated notes as clean Markdown with YAML frontmatter guarantees portability. Users should always be able to copy or export any note with one click and zero proprietary lock-in.",
    ],
    takeaways: [
      "Standard Markdown headings and bullet lists map cleanly to external editors.",
      "Preserve creation metadata in lightweight frontmatter.",
    ],
  },
  {
    id: "note-5",
    title: "Onboarding copy refinement",
    category: "Meetings",
    source: "Synthesized from chat · Copywriting",
    updated: "Dec 9 · 14:48",
    pinned: false,
    body: [
      'Shortened empty-state headlines across the workspace to match the calm voice of the main screen ("A little space for everything on your mind."). Removed exclamation marks and generic AI clichés.',
    ],
    takeaways: [
      "Prefer calm, direct phrasing over promotional slogans.",
      "Keep helper captions under one line whenever possible.",
    ],
  },
  {
    id: "note-6",
    title: "Plugin permission boundaries draft",
    category: "Ideas",
    source: "Synthesized from chat · Security",
    updated: "Dec 8 · 10:12",
    pinned: false,
    body: [
      "Tools connected to Core should declare read vs. write scopes explicitly. Read-only context tools can stay seamless, while write actions (sending email, creating issues) require an explicit confirmation step.",
    ],
    takeaways: [
      "Separate read-only workspace retrieval from external side effects.",
      "Show active tool permissions clearly inside Plugins / tools.",
    ],
  },
];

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
  return SEED_NOTES.map((note) => ({
    ...note,
    body: [...note.body],
    takeaways: [...note.takeaways],
  }));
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

export function buildSeedReminders(): RemindersState {
  const today = new Date();
  return {
    items: [
      {
        id: "r-1",
        title: "Review Generated notes layout",
        date: toISODate(today),
        time: "14:00",
        repeat: "Once",
        note: "From chat · Design review",
        done: false,
      },
      {
        id: "r-2",
        title: "Weekly memory indexing sync",
        date: toISODate(today),
        time: "17:30",
        repeat: "Weekly",
        note: "From note · Weekly sync",
        done: false,
      },
      {
        id: "r-3",
        title: "Test Markdown export in Safari",
        date: toISODate(addCalendarDays(today, 1)),
        time: "10:00",
        repeat: "Once",
        note: "Workspace reminder",
        done: false,
      },
      {
        id: "r-4",
        title: "Draft System prompt presets",
        date: toISODate(addCalendarDays(today, 2)),
        time: "11:30",
        repeat: "Once",
        note: "Core UI milestone",
        done: false,
      },
      {
        id: "r-5",
        title: "Audit plugin permission scopes",
        date: toISODate(addCalendarDays(today, 4)),
        time: "15:00",
        repeat: "Once",
        note: "From chat · Security",
        done: false,
      },
      {
        id: "r-6",
        title: "Refine empty-state copy",
        date: toISODate(addCalendarDays(today, -1)),
        time: "13:00",
        repeat: "Once",
        note: "From chat · Copywriting",
        done: true,
      },
    ],
    suggestions: [
      {
        id: "s-1",
        title: "Follow up with Deniz on API limits",
        date: toISODate(addCalendarDays(today, 3)),
        time: "14:00",
        repeat: "Once",
        note: "Detected in chat",
      },
      {
        id: "s-2",
        title: "Revisit virtual directory sync rules",
        date: toISODate(addCalendarDays(today, 5)),
        time: "16:00",
        repeat: "Once",
        note: "Detected in chat",
      },
    ],
  };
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
  return buildSeedReminders();
}

export function saveRemindersState(state: RemindersState) {
  try {
    localStorage.setItem(STORAGE_KEYS.reminders, JSON.stringify(state));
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
  name: "Recep Karakaya",
  nickname: "Recep",
  email: "recep@core.local",
  role: "Product design & engineering",
  timezone: "Europe/Istanbul",
  bio: "Designing Core with a friend — focused on clean Swiss minimalism, fast local workflows, and calm everyday tools.",
  shareContext: true,
  workDays: ["Mon", "Tue", "Wed", "Thu", "Fri"],
  workStart: "09:30",
  workEnd: "18:30",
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
