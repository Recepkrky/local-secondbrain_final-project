import { useEffect, useMemo, useRef, useState } from "react";
import { useNoteCount } from "../notes";
import { EditIcon, MonitorIcon } from "../components/Icons";
import { Topbar, type TopbarSharedProps } from "../components/Topbar";
import {
  DEFAULT_PROFILE,
  getLocalWorkspaceStats,
  loadProfile,
  saveProfile,
  type AvatarTint,
  type CoreProfile,
} from "../storage";

const WORK_DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const TINTS: { value: AvatarTint; label: string }[] = [
  { value: "cobalt", label: "Cobalt" },
  { value: "sky", label: "Sky" },
  { value: "indigo", label: "Indigo" },
  { value: "slate", label: "Slate" },
];

function computeInitials(name: string): string {
  const parts = (name || "C").trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) {
    return "C";
  }
  if (parts.length === 1) {
    return parts[0].slice(0, 2).toUpperCase();
  }
  return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
}

function detectPlatformLabel(): string {
  const ua = navigator.userAgent;
  if (/Mac/i.test(ua)) {
    return "macOS";
  }
  if (/Win/i.test(ua)) {
    return "Windows";
  }
  if (/Linux/i.test(ua)) {
    return "Linux";
  }
  return "This device";
}

interface ProfilePageProps {
  topbar: TopbarSharedProps;
  onNotify: (message: string) => void;
}

export function ProfilePage({ topbar, onNotify }: ProfilePageProps) {
  const [profile, setProfile] = useState<CoreProfile>(() => loadProfile());
  const [dirty, setDirty] = useState(false);

  const fileInputRef = useRef<HTMLInputElement>(null);
  const noteCount = useNoteCount();
  const pulse = useMemo(() => getLocalWorkspaceStats(), []);
  const platformLabel = useMemo(() => detectPlatformLabel(), []);

  function updateField<K extends keyof CoreProfile>(
    key: K,
    value: CoreProfile[K],
  ) {
    setProfile((prev) => ({ ...prev, [key]: value }));
    setDirty(true);
  }

  function handleSave() {
    const cleanedName = profile.name.trim() || DEFAULT_PROFILE.name;
    const next: CoreProfile = {
      ...profile,
      name: cleanedName,
      nickname: profile.nickname.trim() || cleanedName.split(/\s+/)[0],
      email: profile.email.trim(),
      role: profile.role.trim(),
      bio: profile.bio.trim(),
      workStart: profile.workStart || "09:30",
      workEnd: profile.workEnd || "18:30",
    };
    setProfile(next);
    saveProfile(next);
    setDirty(false);
    onNotify("Profile saved.");
  }

  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (
        (event.metaKey || event.ctrlKey) &&
        event.key.toLowerCase() === "s" &&
        dirty
      ) {
        event.preventDefault();
        handleSave();
      }
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  });

  function handleToggleDay(day: string) {
    const exists = profile.workDays.includes(day);
    const nextDays = exists
      ? profile.workDays.filter((item) => item !== day)
      : [...profile.workDays, day];
    updateField("workDays", nextDays);
  }

  function handleAvatarFileChange(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    if (!file) {
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      updateField("photo", String(reader.result || ""));
      onNotify("Photo loaded — click Save changes to keep it.");
    };
    reader.readAsDataURL(file);
    event.target.value = "";
  }

  const displayName = profile.name.trim() || "Core member";
  const displayRole = profile.role.trim() || "Core workspace";
  const displayEmail = profile.email.trim() || "local workspace";
  const indexedFiles = topbar.backendStatus?.files?.indexed;

  return (
    <>
      <Topbar
        {...topbar}
        pageTitle="Profile"
        actions={
          <button
            type="button"
            id="save-profile-btn"
            className="btn-primary"
            disabled={!dirty}
            onClick={handleSave}
          >
            Save changes
          </button>
        }
      />

      <main id="main" className="page-main">
        <div className="profile-shell">
          {/* Identity Hero */}
          <section className="profile-hero" aria-label="Account summary">
            <div className="profile-identity">
              <div className="avatar-wrap">
                <div className="avatar-circle" data-tint={profile.tint}>
                  {profile.photo ? (
                    <img src={profile.photo} alt={displayName} />
                  ) : (
                    computeInitials(displayName)
                  )}
                </div>
                <button
                  type="button"
                  className="avatar-edit-btn"
                  aria-label="Upload photo"
                  title="Upload photo"
                  onClick={() => fileInputRef.current?.click()}
                >
                  <EditIcon />
                </button>
                <input
                  ref={fileInputRef}
                  type="file"
                  accept="image/*"
                  hidden
                  onChange={handleAvatarFileChange}
                />
              </div>

              <div className="profile-hero-copy">
                <h2 className="profile-hero-name">{displayName}</h2>
                <p className="profile-hero-role">{displayRole}</p>
                <div className="profile-hero-meta">
                  <span>{displayEmail}</span>
                  <span className="active-pill">Workspace owner</span>
                </div>
              </div>
            </div>

            <div className="profile-pulse" aria-label="Workspace snapshot">
              {indexedFiles !== undefined && (
                <div className="pulse-tile">
                  <strong>{indexedFiles}</strong>
                  <span>Indexed files</span>
                </div>
              )}
              <div className="pulse-tile">
                <strong>{noteCount}</strong>
                <span>Notes</span>
              </div>
              <div className="pulse-tile">
                <strong>{pulse.upcomingReminderCount}</strong>
                <span>Upcoming</span>
              </div>
              <div className="pulse-tile">
                <strong>{pulse.activePresetName}</strong>
                <span>Active prompt</span>
              </div>
            </div>
          </section>

          {/* 1. Personal details */}
          <section
            className="settings-section"
            aria-labelledby="personal-heading"
          >
            <div className="section-intro">
              <h2 id="personal-heading">Personal details</h2>
              <p>
                How you appear across your Core workspace and inside exported
                notes.
              </p>
            </div>
            <div className="section-body">
              <div className="settings-card">
                <div className="avatar-controls">
                  <div className="setting-copy">
                    <strong>Avatar appearance</strong>
                    <span>Upload a photo or pick a calm monogram tint</span>
                  </div>
                  <div className="setting-control">
                    <div
                      className="swatch-row"
                      role="radiogroup"
                      aria-label="Avatar color"
                    >
                      {TINTS.map((tint) => (
                        <button
                          key={tint.value}
                          type="button"
                          role="radio"
                          aria-checked={profile.tint === tint.value}
                          className={
                            profile.tint === tint.value
                              ? "swatch-btn is-selected"
                              : "swatch-btn"
                          }
                          data-tint={tint.value}
                          aria-label={tint.label}
                          onClick={() => updateField("tint", tint.value)}
                        />
                      ))}
                    </div>
                    {profile.photo && (
                      <button
                        type="button"
                        className="btn-secondary btn-xs"
                        onClick={() => {
                          updateField("photo", "");
                          onNotify("Photo removed.");
                        }}
                      >
                        Remove photo
                      </button>
                    )}
                  </div>
                </div>

                <div className="form-grid-2">
                  <div className="field-group">
                    <label className="field-label" htmlFor="prof-name">
                      Full name
                    </label>
                    <input
                      id="prof-name"
                      className="modal-input"
                      type="text"
                      maxLength={80}
                      placeholder="Your full name"
                      value={profile.name}
                      onChange={(event) =>
                        updateField("name", event.target.value)
                      }
                    />
                  </div>
                  <div className="field-group">
                    <label className="field-label" htmlFor="prof-nickname">
                      Preferred name
                    </label>
                    <input
                      id="prof-nickname"
                      className="modal-input"
                      type="text"
                      maxLength={40}
                      placeholder="Used for {{user_name}}"
                      value={profile.nickname}
                      onChange={(event) =>
                        updateField("nickname", event.target.value)
                      }
                    />
                  </div>
                  <div className="field-group">
                    <label className="field-label" htmlFor="prof-email">
                      Email
                    </label>
                    <input
                      id="prof-email"
                      className="modal-input"
                      type="email"
                      maxLength={100}
                      placeholder="you@domain.com"
                      value={profile.email}
                      onChange={(event) =>
                        updateField("email", event.target.value)
                      }
                    />
                  </div>
                  <div className="field-group">
                    <label className="field-label" htmlFor="prof-role">
                      Role or focus
                    </label>
                    <input
                      id="prof-role"
                      className="modal-input"
                      type="text"
                      maxLength={80}
                      placeholder="e.g. Designer, Researcher"
                      value={profile.role}
                      onChange={(event) =>
                        updateField("role", event.target.value)
                      }
                    />
                  </div>
                  <div className="field-group form-grid-full">
                    <label className="field-label" htmlFor="prof-timezone">
                      Timezone
                    </label>
                    <select
                      id="prof-timezone"
                      className="modal-select"
                      value={profile.timezone}
                      onChange={(event) =>
                        updateField("timezone", event.target.value)
                      }
                    >
                      <option value="Europe/Istanbul">
                        Europe / Istanbul (UTC+3)
                      </option>
                      <option value="Europe/Berlin">
                        Europe / Berlin (UTC+1)
                      </option>
                      <option value="Europe/London">
                        Europe / London (UTC+0)
                      </option>
                      <option value="America/New_York">
                        America / New York (UTC-5)
                      </option>
                      <option value="America/Los_Angeles">
                        America / Los Angeles (UTC-8)
                      </option>
                      <option value="UTC">UTC</option>
                    </select>
                  </div>
                </div>
              </div>
            </div>
          </section>

          {/* 2. Personal Context for Core */}
          <section
            className="settings-section"
            aria-labelledby="context-heading"
          >
            <div className="section-intro">
              <h2 id="context-heading">Context for Core</h2>
              <p>
                Background notes Core keeps quietly in mind so answers fit your
                projects and schedule.
              </p>
            </div>
            <div className="section-body">
              <div className="settings-card">
                <div className="setting-rows">
                  <div className="setting-row setting-row-column">
                    <div className="setting-copy">
                      <strong>About you &amp; current focus</strong>
                      <span>
                        Mention active projects, preferred tools, or
                        communication habits
                      </span>
                    </div>
                    <textarea
                      id="prof-bio"
                      className="profile-textarea"
                      maxLength={600}
                      placeholder="e.g. Building Core with a friend — focused on clean Swiss interfaces, fast local workflows, and concise feedback."
                      value={profile.bio}
                      onChange={(event) =>
                        updateField("bio", event.target.value)
                      }
                    />
                  </div>
                  <div className="setting-row">
                    <div className="setting-copy">
                      <strong>Share context with Core</strong>
                      <span>
                        Attach this summary automatically to new conversations
                      </span>
                    </div>
                    <div className="setting-control">
                      <label className="switch">
                        <input
                          type="checkbox"
                          checked={profile.shareContext}
                          onChange={(event) =>
                            updateField("shareContext", event.target.checked)
                          }
                        />
                        <span className="switch-track" />
                      </label>
                    </div>
                  </div>
                </div>
              </div>

              <div className="settings-card">
                <div className="setting-rows">
                  <div className="setting-row">
                    <div className="setting-copy">
                      <strong>Working days</strong>
                      <span>Helps Core schedule follow-ups and reminders</span>
                    </div>
                    <div
                      className="weekday-pills"
                      role="group"
                      aria-label="Working days"
                    >
                      {WORK_DAYS.map((day) => {
                        const on = profile.workDays.includes(day);
                        return (
                          <button
                            key={day}
                            type="button"
                            className={on ? "day-toggle is-on" : "day-toggle"}
                            aria-pressed={on}
                            onClick={() => handleToggleDay(day)}
                          >
                            {day}
                          </button>
                        );
                      })}
                    </div>
                  </div>
                  <div className="setting-row">
                    <div className="setting-copy">
                      <strong>Focus hours</strong>
                      <span>Preferred window for work-related reminders</span>
                    </div>
                    <div className="setting-control">
                      <div className="time-range">
                        <input
                          className="modal-input"
                          type="time"
                          value={profile.workStart}
                          onChange={(event) =>
                            updateField("workStart", event.target.value)
                          }
                        />
                        <span>to</span>
                        <input
                          className="modal-input"
                          type="time"
                          value={profile.workEnd}
                          onChange={(event) =>
                            updateField("workEnd", event.target.value)
                          }
                        />
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </section>

          {/* 3. Session */}
          <section
            className="settings-section"
            aria-labelledby="session-heading"
          >
            <div className="section-intro">
              <h2 id="session-heading">Session</h2>
              <p>Active workspace access on this device.</p>
            </div>
            <div className="section-body">
              <div className="settings-card">
                <div className="session-row">
                  <div className="session-info">
                    <div className="session-icon">
                      <MonitorIcon />
                    </div>
                    <div className="setting-copy">
                      <strong>{platformLabel} · Local workspace</strong>
                      <span>
                        {topbar.connectionState === "connected"
                          ? "Connected to local Core backend · All data stored on this device"
                          : topbar.connectionState === "connecting"
                            ? "Connecting to local Core backend…"
                            : "Local backend offline · Preferences remain saved on this device"}
                      </span>
                    </div>
                  </div>
                  <span className="active-pill">
                    {topbar.connectionState === "connected"
                      ? "Active now"
                      : topbar.connectionState === "connecting"
                        ? "Connecting"
                        : "Offline"}
                  </span>
                </div>
                <div className="session-row">
                  <div className="setting-copy">
                    <strong>Local desktop session</strong>
                    <span>
                      Keeps your saved local notes, reminders, and file index
                      intact
                    </span>
                  </div>
                  <button
                    type="button"
                    className="btn-secondary"
                    onClick={() =>
                      onNotify(
                        "Local desktop mode — your workspace stays active on this device.",
                      )
                    }
                  >
                    Sign out
                  </button>
                </div>
              </div>
            </div>
          </section>
        </div>
      </main>
    </>
  );
}
