(() => {
  if (globalThis.SecondBrainMoodle) return;

  const selectors = SecondBrainMoodleSelectors;
  const MAX_ITEMS = 200;
  const MAX_TEXT = 500;
  const DEBOUNCE_MS = 250;

  const MONTHS = Object.freeze({
    january: 1, jan: 1, ocak: 1, oca: 1,
    february: 2, feb: 2, "şubat": 2, subat: 2, "şub": 2, sub: 2,
    march: 3, mar: 3, mart: 3,
    april: 4, apr: 4, nisan: 4, nis: 4,
    may: 5, "mayıs": 5, mayis: 5,
    june: 6, jun: 6, haziran: 6, haz: 6,
    july: 7, jul: 7, temmuz: 7, tem: 7,
    august: 8, aug: 8, "ağustos": 8, agustos: 8, "ağu": 8, agu: 8,
    september: 9, sep: 9, sept: 9, "eylül": 9, eylul: 9, eyl: 9,
    october: 10, oct: 10, ekim: 10, eki: 10,
    november: 11, nov: 11, "kasım": 11, kasim: 11, kas: 11,
    december: 12, dec: 12, "aralık": 12, aralik: 12, ara: 12,
  });

  const clean = (text) => (text ?? "").replace(/\s+/g, " ").trim();
  const clip = (text, max = MAX_TEXT) => clean(text).slice(0, max);
  const lowerTr = (text) => clean(text).replace(/İ/g, "i").replace(/I/g, "i").toLowerCase();

  let scanTimer = null;
  let scanning = false;
  let scanAgain = false;
  let lastDeadlinesSignature = null;
  let lastActivitySignature = null;
  let lastRoute = location.pathname + location.search;


  function toLocalIso(date) {
    if (!(date instanceof Date) || Number.isNaN(date.getTime())) return null;
    const pad = (n) => String(n).padStart(2, "0");
    const offsetMin = -date.getTimezoneOffset();
    const sign = offsetMin >= 0 ? "+" : "-";
    const abs = Math.abs(offsetMin);
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
      + `T${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
      + `${sign}${pad(Math.floor(abs / 60))}:${pad(abs % 60)}`;
  }


  function parseClockFromText(text) {
    const match = clean(text).match(/\b(\d{1,2}):(\d{2})(?:\s*(am|pm|a\.m\.|p\.m\.))?\b/i);
    if (!match) return null;
    let hour = Number(match[1]);
    const minute = Number(match[2]);
    const mer = (match[3] ?? "").replace(/\./g, "").toLowerCase();
    if (minute < 0 || minute > 59) return null;
    if (mer) {
      if (hour < 1 || hour > 12) return null;
      if (mer === "pm" && hour !== 12) hour += 12;
      if (mer === "am" && hour === 12) hour = 0;
    } else if (hour < 0 || hour > 23) {
      return null;
    }
    return { hour, minute };
  }


  function parseDateText(text) {
    const raw = clean(text);
    if (!raw) return null;

    // 1. ISO string inside text
    const isoMatch = raw.match(/\b(\d{4}-\d{2}-\d{2}(?:[T\s]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?)?)\b/);
    if (isoMatch) {
      const candidate = isoMatch[1].replace(" ", "T");
      const dateOnly = candidate.match(/^(\d{4})-(\d{2})-(\d{2})$/);
      if (dateOnly) {
        return toLocalIso(new Date(Number(dateOnly[1]), Number(dateOnly[2]) - 1, Number(dateOnly[3]), 0, 0, 0));
      }
      const d = new Date(candidate);
      if (!Number.isNaN(d.getTime())) return toLocalIso(d);
    }

    const clock = parseClockFromText(raw) ?? { hour: 23, minute: 59 };
    const monthNames = Object.keys(MONTHS).join("|");

    // 2. DD Month YYYY (e.g., "Friday, 25 December 2026, 11:59 PM" or "25 Şubat 2026, Çarşamba, 23:59")
    const dmy = raw.match(new RegExp(`(?<!\\d)(\\d{1,2})\\s+(${monthNames})\\.?\\s*,?\\s*(\\d{4})(?!\\d)`, "iu"));
    if (dmy) {
      const month = MONTHS[lowerTr(dmy[2]).replace(/\.$/, "")];
      if (month) {
        return toLocalIso(new Date(Number(dmy[3]), month - 1, Number(dmy[1]), clock.hour, clock.minute, 0));
      }
    }

    // 3. Month DD, YYYY (e.g., "December 25, 2026, 11:59 PM" or "Şubat 25, 2026, 23:59")
    const mdy = raw.match(new RegExp(`(?<!\\p{L})(${monthNames})\\.?\\s+(\\d{1,2}),?\\s+(\\d{4})(?!\\d)`, "iu"));
    if (mdy) {
      const month = MONTHS[lowerTr(mdy[1]).replace(/\.$/, "")];
      if (month) {
        return toLocalIso(new Date(Number(mdy[3]), month - 1, Number(mdy[2]), clock.hour, clock.minute, 0));
      }
    }

    // 4. DD.MM.YYYY or DD/MM/YYYY (common in Turkish Moodle locales)
    const numeric = raw.match(/\b(\d{1,2})[./](\d{1,2})[./](\d{4})\b/);
    if (numeric) {
      return toLocalIso(new Date(Number(numeric[3]), Number(numeric[2]) - 1, Number(numeric[1]), clock.hour, clock.minute, 0));
    }

    return null;
  }


  function parseTimestampAttr(raw) {
    if (raw == null) return null;
    const text = String(raw).trim();
    if (!/^\d{9,13}$/.test(text)) return null;
    const ms = text.length <= 10 ? Number(text) * 1000 : Number(text);
    const d = new Date(ms);
    return Number.isNaN(d.getTime()) ? null : d;
  }


  function extractDueFromElement(container, fallbackDayTimestamp = null) {
    // 1. Prefer <time datetime="...">
    const timeEl = container.querySelector("time[datetime]");
    if (timeEl) {
      const dt = timeEl.getAttribute("datetime");
      const parsed = parseDateText(dt);
      if (parsed) return parsed;
    }

    // 2. Prefer data-timestamp (Unix seconds in Moodle)
    const tsNode = container.matches("[data-timestamp]") ? container : container.querySelector("[data-timestamp]");
    if (tsNode) {
      const d = parseTimestampAttr(tsNode.getAttribute("data-timestamp"));
      if (d) {
        const clock = parseClockFromText(tsNode.textContent);
        if (clock && d.getHours() === 0 && d.getMinutes() === 0) {
          d.setHours(clock.hour, clock.minute, 0, 0);
        }
        return toLocalIso(d);
      }
    }

    // 3. Moodle calendar day link query param (?view=day&time=<unix>) + clock time in row text
    const timeLink = container.querySelector("a[href*='time=']");
    if (timeLink) {
      try {
        const linkUrl = new URL(timeLink.getAttribute("href"), location.href);
        const d = parseTimestampAttr(linkUrl.searchParams.get("time"));
        if (d) {
          const clock = parseClockFromText(container.textContent);
          if (clock) d.setHours(clock.hour, clock.minute, 0, 0);
          return toLocalIso(d);
        }
      } catch {
        // fall through to text parsing
      }
    }

    // 4. Timeline day group timestamp + item clock time
    if (fallbackDayTimestamp) {
      const dayDate = parseTimestampAttr(fallbackDayTimestamp);
      if (dayDate) {
        const clock = parseClockFromText(container.textContent);
        if (clock) dayDate.setHours(clock.hour, clock.minute, 0, 0);
        return toLocalIso(dayDate);
      }
    }

    // 5. Fallback: parse EN/TR date string
    return parseDateText(container.textContent);
  }


  function absoluteUrl(href) {
    if (!href) return "";
    try {
      const resolved = new URL(href, location.href);
      return resolved.protocol === "https:" ? resolved.href : "";
    } catch {
      return "";
    }
  }


  function classifyActivityType(element, url) {
    const comp = lowerTr(
      element.getAttribute("data-event-component")
      ?? element.getAttribute("data-modulename")
      ?? ""
    );
    if (comp.includes("assign")) return "assignment";
    if (comp.includes("quiz")) return "quiz";
    if (/\/mod\/assign\//i.test(url)) return "assignment";
    if (/\/mod\/quiz\//i.test(url)) return "quiz";
    const icon = element.querySelector("img.icon, img[src*='/mod/'], [class*='mod_']");
    const hint = lowerTr(
      `${icon?.getAttribute("src") ?? ""} ${icon?.getAttribute("alt") ?? ""} ${icon?.getAttribute("title") ?? ""} ${element.className ?? ""}`
    );
    if (/(?<!\p{L})(?:assign|assignment|[öo]dev)(?!\p{L})/iu.test(hint)) return "assignment";
    if (/(?<!\p{L})(?:quiz|s[ıi]nav)(?!\p{L})/iu.test(hint)) return "quiz";
    return "other";
  }


  function normalizeDeadlineTitle(raw) {
    let title = clip(raw, MAX_TEXT);
    // Strip Moodle's localized trailing deadline suffixes when present.
    title = title.replace(/\s+(?:is due|closes|teslim tarihi|kapan[ıi]yor|s[üu]resi doluyor)$/i, "").trim();
    return title;
  }


  function readUpcomingDeadlines() {
    const items = [];
    const seen = new Set();
    const cards = document.querySelectorAll(selectors.upcomingEvent);
    for (const card of cards) {
      if (items.length >= MAX_ITEMS) break;
      const activityLink = card.querySelector(selectors.upcomingActivityLink);
      const url = absoluteUrl(activityLink?.getAttribute("href") ?? "");
      const titleNode = card.querySelector(selectors.upcomingTitle);
      const title = normalizeDeadlineTitle(titleNode?.textContent ?? activityLink?.textContent ?? "");
      const due = extractDueFromElement(card);
      if (!title || !due) continue;

      let eventId = clean(card.getAttribute("data-event-id") ?? card.getAttribute("data-id") ?? "");
      if (!eventId && url) {
        try {
          eventId = new URL(url).searchParams.get("id") ?? "";
        } catch {
          eventId = "";
        }
      }
      if (!eventId) eventId = `${lowerTr(title)}:${due.slice(0, 10)}`;
      if (seen.has(eventId)) continue;
      seen.add(eventId);

      const courseNode = card.querySelector(selectors.upcomingCourse);
      const course = clip(courseNode?.textContent ?? card.getAttribute("data-course-name") ?? "", 200);
      const type = classifyActivityType(card, url);

      items.push({ eventId, title, course, type, due, url });
    }
    return items;
  }


  function findTimelineDayTimestamp(item) {
    // Moodle Timeline groups items under a sibling or ancestor [data-region='event-list-content-date'].
    const ancestor = item.closest("[data-region='event-list-group-content']");
    const prevHeader = ancestor?.previousElementSibling;
    if (prevHeader?.hasAttribute?.("data-timestamp")) {
      return prevHeader.getAttribute("data-timestamp");
    }
    let cursor = item.previousElementSibling;
    while (cursor) {
      if (cursor.matches?.("[data-region='event-list-content-date'], [data-timestamp]") && cursor.getAttribute("data-timestamp")) {
        return cursor.getAttribute("data-timestamp");
      }
      const inner = cursor.querySelector?.("[data-timestamp]");
      if (inner) return inner.getAttribute("data-timestamp");
      cursor = cursor.previousElementSibling;
    }
    return item.closest("[data-timestamp]")?.getAttribute("data-timestamp") ?? null;
  }


  function readTimelineDeadlines() {
    const container = document.querySelector(selectors.timelineContainer);
    if (!container) return [];
    const items = [];
    const seen = new Set();
    for (const row of container.querySelectorAll(selectors.timelineItem)) {
      if (items.length >= MAX_ITEMS) break;
      const link = row.querySelector("a[href*='/mod/']") ?? row.querySelector("a[href]");
      const url = absoluteUrl(link?.getAttribute("href") ?? "");
      const titleNode = row.querySelector(".event-name-container a, h6 a, [data-event-title]") ?? link;
      const title = normalizeDeadlineTitle(titleNode?.textContent ?? "");
      const due = extractDueFromElement(row, findTimelineDayTimestamp(row));
      if (!title || !due) continue;

      let eventId = clean(row.getAttribute("data-event-id") ?? row.getAttribute("data-id") ?? "");
      if (!eventId && url) {
        try {
          eventId = new URL(url).searchParams.get("id") ?? "";
        } catch {
          eventId = "";
        }
      }
      if (!eventId) eventId = `${lowerTr(title)}:${due.slice(0, 10)}`;
      if (seen.has(eventId)) continue;
      seen.add(eventId);

      const courseNode = row.querySelector("a[href*='/course/view.php'], [data-course-name], small.mb-0, .event-name-container + small, .text-muted");
      let course = clip(courseNode?.textContent ?? "", 200);
      // Avoid picking up a bare clock time (e.g. "23:59") as course name.
      if (/^\d{1,2}:\d{2}(?:\s*(?:am|pm))?$/i.test(course)) course = "";
      if (course.includes("·")) course = clean(course.split("·").pop());
      const type = classifyActivityType(row, url);

      items.push({ eventId, title, course, type, due, url });
    }
    return items;
  }


  function isUpcomingPage() {
    if (!/\/calendar\/view\.php$/i.test(location.pathname)) return false;
    const view = (new URLSearchParams(location.search).get("view") ?? "").toLowerCase();
    return view === "upcoming" || Boolean(document.querySelector(".eventlist [data-event-id], .eventlist [data-type='event']"));
  }


  function readDeadlinesSnapshot() {
    if (isUpcomingPage()) {
      const items = readUpcomingDeadlines();
      return items.length > 0 ? { source: "upcoming", items } : null;
    }
    if (document.querySelector(selectors.timelineContainer)) {
      const items = readTimelineDeadlines();
      return items.length > 0 ? { source: "timeline", items } : null;
    }
    return null;
  }


  function activityPageKind() {
    const params = new URLSearchParams(location.search);
    const action = (params.get("action") ?? "").toLowerCase();
    // Never capture grading lists or other students' submissions.
    if (["grading", "grader", "viewpluginassignsubmission", "downloadall"].includes(action)) {
      return null;
    }
    const cmid = clean(params.get("id") ?? "");
    if (!/^\d+$/.test(cmid)) return null;
    if (/\/mod\/assign\/view\.php$/i.test(location.pathname)) return { kind: "assignment", cmid };
    if (/\/mod\/quiz\/view\.php$/i.test(location.pathname)) return { kind: "quiz", cmid };
    return null;
  }


  function classifyDateLabel(label) {
    const low = lowerTr(label);
    if (/^(?:opened|opens|open\s+the\s+quiz|allow\s+submissions\s+from|a[çc][ıi]l[ıi][şs]|a[çc][ıi]ld[ıi]|a[çc][ıi]lma|s[ıi]nav\s+a[çc][ıi]l[ıi][şs]|g[öo]nderimlere\s+izin)/.test(low)) {
      return "opened";
    }
    if (/^(?:cut[\s-]?off|kesin\s+teslim|son\s+kabul)/.test(low)) {
      return "cutoff";
    }
    if (/^(?:closes|closed|close\s+the\s+quiz|kapan[ıi][şs]|kapand[ıi]|s[ıi]nav\s+kapan[ıi][şs])/.test(low)) {
      return "closes";
    }
    if (/^(?:due|due\s+date|son\s+teslim|teslim\s+tarihi)/.test(low)) {
      return "due";
    }
    return null;
  }


  function parseDateRowValue(row, labelText) {
    const fromAttr = extractDueFromElement(row);
    if (fromAttr) return fromAttr;
    const full = clean(row.textContent);
    const remainder = labelText ? clean(full.slice(labelText.length).replace(/^[:\-\s]+/, "")) : full;
    return parseDateText(remainder);
  }


  function readActivityPage() {
    const page = activityPageKind();
    if (!page) return null;

    const titleNode = document.querySelector(selectors.activityTitle);
    const title = clip(titleNode?.textContent ?? document.title ?? "", MAX_TEXT);
    if (!title) return null;

    const courseLinks = document.querySelectorAll(selectors.breadcrumbCourse);
    const courseNode = courseLinks.length ? courseLinks[courseLinks.length - 1] : null;
    const course = clip(courseNode?.textContent ?? "", 200);

    const dates = { opened: null, due: null, cutoff: null, closes: null };

    // 1. Standard Moodle activity-dates block (Moodle 3.11 / 4.x)
    const datesBlock = document.querySelector(selectors.activityDates);
    if (datesBlock) {
      const rows = datesBlock.querySelectorAll("div, li, p");
      const targets = rows.length ? rows : [datesBlock];
      for (const row of targets) {
        if (row.querySelector("div, li")) continue;
        const strong = row.querySelector("strong, b, dt, .font-weight-bold");
        const label = clean(strong?.textContent ?? clean(row.textContent).split(":")[0] ?? "");
        const key = classifyDateLabel(label);
        if (!key || dates[key]) continue;
        const parsed = parseDateRowValue(row, strong?.textContent ?? "");
        if (parsed) dates[key] = parsed;
      }
    }

    // 2. Assignment submission/grading status table (never read grading lists or submission contents)
    let submissionStatus = "";
    let gradingStatus = "";
    if (page.kind === "assignment") {
      const statusRoot = document.querySelector(".submissionstatustable") ?? document;
      for (const table of statusRoot.querySelectorAll("table")) {
        if (table.classList.contains("gradingtable") || table.closest(".gradingtable")) continue;
        for (const tr of table.querySelectorAll("tr")) {
          const cells = tr.querySelectorAll("th, td");
          if (cells.length < 2) continue;
          const label = lowerTr(cells[0].textContent);
          const valueCell = cells[1];
          // Privacy: skip rows containing submission text, uploaded files, or form inputs.
          if (valueCell.querySelector("input, textarea, .assignsubmission_onlinetext, .fileuploadsubmission")) {
            continue;
          }
          if (/^(?:submission\s+status|g[öo]nderim\s+durumu|[öo]dev\s+g[öo]nderim\s+durumu|teslim\s+durumu)$/.test(label)) {
            submissionStatus = clip(valueCell.textContent, 200);
          } else if (/^(?:grading\s+status|notland[ıi]rma\s+durumu|de[ğg]erlendirme\s+durumu|puanlama\s+durumu)$/.test(label)) {
            gradingStatus = clip(valueCell.textContent, 200);
          } else {
            const dateKey = classifyDateLabel(label);
            if (dateKey && !dates[dateKey]) {
              const parsed = parseDateRowValue(valueCell, "");
              if (parsed) dates[dateKey] = parsed;
            }
          }
        }
      }
    }

    // 3. Quiz info dates & user's own attempt summary table
    if (page.kind === "quiz") {
      const quizInfo = document.querySelector(selectors.quizInfo);
      if (quizInfo) {
        for (const p of quizInfo.querySelectorAll("p, div, li")) {
          const text = clean(p.textContent);
          const low = lowerTr(text);
          if (!dates.opened && /(?:opened|opens|open\s+the\s+quiz|a[çc][ıi]l[ıi][şs]|a[çc][ıi]ld[ıi])/.test(low)) {
            dates.opened = extractDueFromElement(p);
          } else if (!dates.closes && /(?:closes|closed|close\s+the\s+quiz|kapan[ıi][şs]|kapand[ıi])/.test(low)) {
            dates.closes = extractDueFromElement(p);
          }
        }
      }
      const attemptsTable = document.querySelector(selectors.quizAttemptsTable);
      if (attemptsTable) {
        const headers = [...attemptsTable.querySelectorAll("thead th, tr:first-child th")].map((th) => lowerTr(th.textContent));
        const stateIdx = headers.findIndex((h) => /\b(?:state|status|durum)\b/.test(h));
        const bodyRows = [...attemptsTable.querySelectorAll("tbody tr")];
        const lastRow = bodyRows[bodyRows.length - 1];
        if (lastRow) {
          const cells = lastRow.querySelectorAll("td, th");
          const cell = stateIdx >= 0 ? cells[stateIdx] : cells[1] ?? cells[0];
          if (cell) submissionStatus = clip(cell.textContent, 200);
        }
      }
    }

    return {
      cmid: page.cmid,
      activityType: page.kind,
      title,
      course,
      opened: dates.opened,
      due: dates.due,
      cutoff: dates.cutoff,
      closes: dates.closes,
      submissionStatus,
      gradingStatus,
    };
  }


  function scheduleScan() {
    if (scanTimer !== null) clearTimeout(scanTimer);
    scanTimer = setTimeout(() => {
      scanTimer = null;
      void scan();
    }, DEBOUNCE_MS);
  }


  async function scan() {
    if (scanning) { scanAgain = true; return; }
    scanning = true;
    try {
      const route = location.pathname + location.search;
      if (route !== lastRoute) {
        lastRoute = route;
        lastDeadlinesSignature = null;
        lastActivitySignature = null;
      }
      if (document.hidden) return;
      const settings = await SecondBrainEvents.getSettings();
      if (!settings.adapters.moodle || document.hidden) return;

      // 1. Deadlines view (Upcoming events page or Dashboard Timeline block)
      const deadlines = readDeadlinesSnapshot();
      if (deadlines) {
        const sig = JSON.stringify([
          deadlines.source,
          deadlines.items.map((item) => [item.eventId, item.title, item.course, item.type, item.due, item.url]),
        ]);
        if (sig !== lastDeadlinesSignature) {
          const record = SecondBrainEvents.createEvent({
            mainType: "event",
            adapter: "moodle",
            type: "deadlines_viewed",
            data: deadlines,
          });
          if (document.hidden) return;
          console.log("[Second Brain][Moodle] Deadlines viewed", record);
          await SecondBrainEvents.sendEvent(record);
          lastDeadlinesSignature = sig;
        }
      }

      // 2. Assignment / Quiz page
      const activity = readActivityPage();
      if (activity) {
        const sig = JSON.stringify([
          activity.cmid, activity.title, activity.course, activity.opened, activity.due,
          activity.cutoff, activity.closes, activity.submissionStatus, activity.gradingStatus,
        ]);
        if (sig !== lastActivitySignature) {
          const record = await SecondBrainEvents.createItem({
            adapter: "moodle",
            sourceId: activity.cmid,
            type: "activity_viewed",
            data: activity,
          });
          if (document.hidden) return;
          console.log("[Second Brain][Moodle] Activity viewed", record);
          await SecondBrainEvents.sendEvent(record);
          lastActivitySignature = sig;
        }
      }
    } catch (error) {
      SecondBrainLogger.warn("[Moodle] Cannot capture course activity.", error.message);
    } finally {
      scanning = false;
      if (scanAgain) { scanAgain = false; scheduleScan(); }
    }
  }


  const observer = new MutationObserver(scheduleScan);
  observer.observe(document.body, {
    subtree: true,
    childList: true,
    characterData: true,
  });
  window.addEventListener("popstate", scheduleScan);
  document.addEventListener("visibilitychange", scheduleScan);

  globalThis.SecondBrainMoodle = Object.freeze({
    readUpcomingDeadlines,
    readTimelineDeadlines,
    readDeadlinesSnapshot,
    readActivityPage,
    parseDateText,
  });
  console.info("[Second Brain][Moodle] Adapter loaded.");
  SecondBrainEvents.getSettings().then((settings) => {
    console.info(`[Second Brain][Moodle] Adapter ${settings.adapters.moodle ? "enabled" : "disabled"}.`);
  }).catch((error) => SecondBrainLogger.warn("[Moodle] Cannot connect to extension.", error.message));
  scheduleScan();
})();
