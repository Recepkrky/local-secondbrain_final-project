// University-specific Moodle course site origin. Change this (together with manifest.json
// host_permissions and MOODLE_HOST in backend/activity/browser/schema.py) for another university.
export const MOODLE_ORIGIN = "https://obs.yildiz.edu.tr";

export const ADAPTERS = Object.freeze([
  Object.freeze({
    id: "gmail",
    name: "Gmail",
    origins: ["https://mail.google.com"],
    matches: ["https://mail.google.com/*"],
    scripts: ["adapters/gmail/selectors.js", "adapters/gmail/content.js"],
  }),
  Object.freeze({
    id: "outlook",
    name: "Outlook",
    origins: [
      "https://outlook.office.com",
      "https://outlook.office365.com",
      "https://outlook.live.com",
    ],
    matches: [
      "https://outlook.office.com/mail/*",
      "https://outlook.office365.com/mail/*",
      "https://outlook.live.com/mail/*",
    ],
    scripts: ["adapters/outlook/selectors.js", "adapters/outlook/content.js"],
  }),
  Object.freeze({
    id: "google_calendar",
    name: "Google Calendar",
    origins: ["https://calendar.google.com"],
    matches: ["https://calendar.google.com/calendar/*"],
    scripts: ["adapters/google_calendar/selectors.js", "adapters/google_calendar/content.js"],
  }),
  Object.freeze({
    id: "moodle",
    name: "Course site (Moodle)",
    origins: [MOODLE_ORIGIN],
    matches: [`${MOODLE_ORIGIN}/*`],
    scripts: ["adapters/moodle/selectors.js", "adapters/moodle/content.js"],
  }),
  Object.freeze({
    id: "youtube",
    name: "YouTube",
    origins: ["https://www.youtube.com", "https://youtube.com"],
    matches: ["https://www.youtube.com/*", "https://youtube.com/*"],
    scripts: ["adapters/youtube/selectors.js", "adapters/youtube/content.js", "adapters/youtube/watch.js"],
  }),
  Object.freeze({
    id: "google_docs",
    name: "Google Docs",
    origins: ["https://docs.google.com"],
    matches: ["https://docs.google.com/document/*"],
    scripts: ["adapters/google_docs/selectors.js", "adapters/google_docs/content.js"],
  }),
  Object.freeze({
    id: "medium",
    name: "Medium",
    origins: ["https://medium.com", "https://www.medium.com"],
    matches: ["https://medium.com/*", "https://www.medium.com/*"],
    scripts: ["adapters/medium/selectors.js", "adapters/medium/content.js"],
  }),
  Object.freeze({
    id: "arxiv",
    name: "arXiv",
    origins: ["https://arxiv.org", "https://www.arxiv.org"],
    matches: ["https://arxiv.org/abs/*", "https://www.arxiv.org/abs/*"],
    scripts: ["adapters/arxiv/selectors.js", "adapters/arxiv/content.js"],
  }),
  Object.freeze({
    id: "trello",
    name: "Trello",
    origins: ["https://trello.com"],
    matches: ["https://trello.com/b/*"],
    scripts: ["adapters/trello/selectors.js", "adapters/trello/content.js"],
  }),
  Object.freeze({
    id: "github",
    name: "GitHub",
    origins: ["https://github.com"],
    matches: ["https://github.com/*"],
    scripts: ["adapters/github/selectors.js", "adapters/github/content.js"],
  }),
]);


export function getAdapter(id) {
  return ADAPTERS.find((adapter) => adapter.id === id);
}


export function adapterMatchesUrl(adapter, url) {
  try {
    return adapter.origins.includes(new URL(url).origin);
  } catch {
    return false;
  }
}
