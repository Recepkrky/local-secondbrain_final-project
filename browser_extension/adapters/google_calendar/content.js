(() => {
  if (globalThis.SecondBrainGoogleCalendar) return;

  const selectors = SecondBrainGoogleCalendarSelectors;
  const MAX_EVENTS = 200;
  const MAX_TITLE = 500;
  const MAX_LOCATION = 500;
  const MAX_ORGANIZER = 300;
  const MAX_DESCRIPTION = 4000;
  const DEBOUNCE_MS = 300;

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
  const clip = (text, max) => clean(text).slice(0, max);
  const clipMultiline = (text, max) => (text ?? "").replace(/\r\n?/g, "\n").trim().slice(0, max);
  const lowerTr = (text) => clean(text).replace(/İ/g, "i").replace(/I/g, "i").toLowerCase();

  let scanTimer = null;
  let scanning = false;
  let scanAgain = false;
  let lastEventsSignature = null;
  let lastDetailSignature = null;
  let lastRoute = location.pathname + location.search + location.hash;


  function isCalendarPath() {
    return /^\/calendar(\/|$)/i.test(location.pathname);
  }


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


  function parseIsoOrTimestamp(raw, allDayHint = false) {
    if (raw == null) return null;
    const text = String(raw).trim();
    if (!text) return null;
    const dateOnly = text.match(/^(\d{4})-(\d{2})-(\d{2})$/);
    if (dateOnly) {
      const d = new Date(Number(dateOnly[1]), Number(dateOnly[2]) - 1, Number(dateOnly[3]), 0, 0, 0);
      return { iso: toLocalIso(d), date: d, allDay: true };
    }
    if (/^\d{10,13}$/.test(text)) {
      const ms = text.length === 10 ? Number(text) * 1000 : Number(text);
      const d = new Date(ms);
      return Number.isNaN(d.getTime()) ? null : { iso: toLocalIso(d), date: d, allDay: Boolean(allDayHint) };
    }
    const parsed = new Date(text);
    if (Number.isNaN(parsed.getTime())) return null;
    return { iso: toLocalIso(parsed), date: parsed, allDay: Boolean(allDayHint) };
  }


  function parseDateKey(raw) {
    if (!raw) return null;
    const text = String(raw).trim();
    let match = text.match(/^(\d{4})-?(\d{2})-?(\d{2})$/);
    if (match) {
      return { year: Number(match[1]), month: Number(match[2]), day: Number(match[3]) };
    }
    if (/^\d{4,6}$/.test(text)) {
      const n = Number(text);
      const year = (n >> 9) + 1970;
      const month = (n >> 5) & 0x0f;
      const day = n & 0x1f;
      if (year >= 1970 && year <= 2100 && month >= 1 && month <= 12 && day >= 1 && day <= 31) {
        return { year, month, day };
      }
    }
    return null;
  }


  function parseMonthName(token) {
    const key = lowerTr(token).replace(/\.$/, "");
    return MONTHS[key] ?? null;
  }


  function extractDates(text) {
    const dates = [];
    let rest = text;

    // 1. YYYY-MM-DD
    rest = rest.replace(/\b(\d{4})-(\d{2})-(\d{2})\b/g, (full, y, m, d) => {
      dates.push({ year: Number(y), month: Number(m), day: Number(d) });
      return " ";
    });

    // 2. Month DD, YYYY (e.g., "December 22, 2026" or "Şubat 22, 2026")
    const monthNames = Object.keys(MONTHS).join("|");
    const mdyRe = new RegExp(`(?<!\\p{L})(${monthNames})\\.?\\s+(\\d{1,2})(?:st|nd|rd|th)?(?:,?\\s*(\\d{4}))(?!\\d)`, "giu");
    rest = rest.replace(mdyRe, (full, mon, day, year) => {
      const m = parseMonthName(mon);
      if (m) dates.push({ year: Number(year), month: m, day: Number(day) });
      return " ";
    });

    // 3. DD Month YYYY (e.g., "22 December 2026" or "22 Şubat 2026")
    const dmyRe = new RegExp(`(?<!\\d)(\\d{1,2})\\s+(${monthNames})\\.?\\s+(\\d{4})(?!\\d)`, "giu");
    rest = rest.replace(dmyRe, (full, day, mon, year) => {
      const m = parseMonthName(mon);
      if (m) dates.push({ year: Number(year), month: m, day: Number(day) });
      return " ";
    });

    return { dates, rest };
  }


  function parseClock(raw, fallbackMeridiem = null) {
    const match = clean(raw).match(/^(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?$/i);
    if (!match) return null;
    let hour = Number(match[1]);
    const minute = Number(match[2] ?? "0");
    const mer = (match[3] ?? fallbackMeridiem ?? "").replace(/\./g, "").toLowerCase();
    if (minute < 0 || minute > 59) return null;
    if (mer) {
      if (hour < 1 || hour > 12) return null;
      if (mer === "pm" && hour !== 12) hour += 12;
      if (mer === "am" && hour === 12) hour = 0;
    } else if (hour < 0 || hour > 23) {
      return null;
    }
    return { hour, minute, meridiem: mer || null };
  }


  function parseTimeRange(segment) {
    // Turkish UI: "18:30 ile 19:30 arası" (between 18:30 and 19:30).
    const text = clean(segment).replace(/\s+ile\s+/i, " - ").replace(/\s+aras[ıi]$/i, "");
    const rangeMatch = text.match(
      /^(\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)?)\s*(?:to|–|—|-)\s*(\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)?)$/i
    );
    if (rangeMatch) {
      const end = parseClock(rangeMatch[2]);
      const start = parseClock(rangeMatch[1], end?.meridiem ?? null);
      if (start && end) return { start, end };
    }
    const single = parseClock(text);
    if (single && (text.includes(":") || /(?:am|pm)/i.test(text))) {
      return { start: single, end: null };
    }
    return null;
  }


  function stripPrefix(text, prefixes) {
    for (const prefix of prefixes) {
      const re = new RegExp(`^${prefix}\\s*[:\\-]?\\s*`, "i");
      if (re.test(text)) return clean(text.replace(re, ""));
    }
    return null;
  }


  function parseAriaMetadata(ariaLabel, fallbackDate) {
    const raw = clean(ariaLabel);
    if (!raw) return {};

    const { dates, rest } = extractDates(raw);
    const segments = rest
      .split(/[,⋅·]/)
      .map((part) => clean(part.replace(/\b(?:to|–|—|-)\s*$/i, "").replace(/^\s*(?:to|–|—|-)\b/i, "")))
      .filter(Boolean);

    let timeRange = null;
    let allDay = false;
    let location = "";
    let calendarName = "";
    let response = "none";
    let declined = false;
    let completed = false;
    const remaining = [];

    for (const seg of segments) {
      const low = lowerTr(seg);
      if (/^(?:all\s*day|t[üu]m\s*g[üu]n)$/.test(low)) {
        allDay = true;
        continue;
      }
      if (/^(?:no\s+location|konum\s+yok|yer\s+bilgisi\s+yok)$/.test(low)) {
        continue;
      }
      if (/^(?:colou?r|renk)\s*:/.test(low)) {
        continue;
      }
      // Google Tasks shown on the calendar: done ones are skipped, open ones kept.
      if (/^(?:completed|done|tamamland[ıi])$/.test(low)) {
        completed = true;
        continue;
      }
      if (/^(?:not\s+completed|incomplete|tamamlanmad[ıi])$/.test(low)) {
        continue;
      }
      if (/^(?:declined|reddedildi|not\s+going|kat[ıi]lm[ıi]yor)$/.test(low)) {
        declined = true;
        response = "declined";
        continue;
      }
      if (/^(?:accepted|going|yes|kabul\s+edildi|kat[ıi]l[ıi]yor)$/.test(low)) {
        response = "accepted";
        continue;
      }
      if (/^(?:tentative|maybe|awaiting|belki|ge[çc]ici)$/.test(low)) {
        response = "tentative";
        continue;
      }
      if (/^(?:needs\s+rsvp|awaiting\s+response|yan[ıi]t\s+bekleniyor)$/.test(low)) {
        continue;
      }
      const loc = stripPrefix(seg, ["location", "konum"]);
      if (loc !== null) {
        location = loc;
        continue;
      }
      const cal = stripPrefix(seg, ["calendar", "takvim"]);
      if (cal !== null) {
        calendarName = cal;
        continue;
      }
      if (!timeRange) {
        const parsedTime = parseTimeRange(seg);
        if (parsedTime) {
          timeRange = parsedTime;
          continue;
        }
      }
      // Drop bare weekday names left behind after date removal.
      if (/^(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tue|wed|thu|fri|sat|sun|pazartesi|sal[ıi]|[çc]ar[şs]amba|per[şs]embe|cuma|cumartesi|pazar)$/i.test(low)) {
        continue;
      }
      remaining.push(seg);
    }

    const title = (remaining[0] ?? "").replace(/^(?:g[öo]rev|task)\s*:\s*/i, "");
    if (!calendarName && remaining.length >= 2) {
      calendarName = remaining[1];
    }

    const baseDate = dates[0] ?? fallbackDate;
    const endDatePart = dates[1] ?? baseDate;
    let start = null;
    let end = null;

    if (baseDate) {
      if (timeRange && !allDay) {
        const startDt = new Date(
          baseDate.year, baseDate.month - 1, baseDate.day, timeRange.start.hour, timeRange.start.minute, 0,
        );
        start = toLocalIso(startDt);
        if (timeRange.end) {
          let endDt = new Date(
            endDatePart.year, endDatePart.month - 1, endDatePart.day, timeRange.end.hour, timeRange.end.minute, 0,
          );
          if (endDt <= startDt && dates.length < 2) {
            endDt = new Date(endDt.getTime() + 24 * 3600 * 1000);
          }
          end = toLocalIso(endDt);
        } else {
          end = toLocalIso(new Date(startDt.getTime() + 60 * 60 * 1000));
        }
      } else {
        allDay = true;
        const startDt = new Date(baseDate.year, baseDate.month - 1, baseDate.day, 0, 0, 0);
        const endDt = dates.length >= 2
          ? new Date(endDatePart.year, endDatePart.month - 1, endDatePart.day + 1, 0, 0, 0)
          : new Date(baseDate.year, baseDate.month - 1, baseDate.day + 1, 0, 0, 0);
        start = toLocalIso(startDt);
        end = toLocalIso(endDt);
      }
    }

    return { title, start, end, allDay, location, calendarName, declined, completed, response };
  }


  // The accessible description of a chip ("10:30 – 12:30, Title, Organizer, No location, December 28, 2026").
  // Depending on the view it is the chip's aria-label, the aria-label of an inner button (task chips
  // put a "Mark complete" button first), or screen-reader-only text inside the chip (week and month
  // views have no aria-label at all). Take the first one that carries a date.
  function chipDescription(element) {
    const candidates = [element.getAttribute("aria-label")];
    const inner = element.querySelectorAll ? [...element.querySelectorAll("*")] : [];
    for (const node of inner) candidates.push(node.getAttribute?.("aria-label"));
    for (const node of inner) {
      if (!node.children?.length) candidates.push(node.textContent);
    }
    const texts = candidates.map(clean).filter(Boolean);
    return texts.find((text) => extractDates(text).dates.length > 0) ?? texts[0] ?? "";
  }


  function isElementDeclined(element, parsed) {
    if (parsed?.declined) return true;
    if (element.getAttribute("data-declined") === "true") return true;
    if ((element.getAttribute("data-response") ?? "").toLowerCase() === "declined") return true;
    if ((element.getAttribute("data-response-status") ?? "").toLowerCase() === "declined") return true;
    const style = (element.getAttribute("style") ?? "").toLowerCase();
    if (style.includes("line-through")) return true;
    const struck = element.querySelector("[style*='line-through']");
    if (struck) return true;
    return false;
  }


  function inViewport(element) {
    const rect = element.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  }


  function readEventChip(element) {
    const eventId = clean(element.getAttribute("data-eventid"));
    // "2 pending tasks": a summary chip of the Tasks integration, not an event.
    if (!eventId || /^tasks_rollover/i.test(eventId)) return null;

    const dateKey = element.getAttribute("data-datekey")
      ?? element.closest("[data-datekey]")?.getAttribute("data-datekey");
    const fallbackDate = parseDateKey(dateKey);

    const fromAria = parseAriaMetadata(chipDescription(element), fallbackDate);

    if (fromAria.completed || isElementDeclined(element, fromAria)) return null;

    const allDayAttr = element.getAttribute("data-all-day");
    const allDayHint = allDayAttr === "true" ? true : (allDayAttr === "false" ? false : fromAria.allDay);
    const startAttr = parseIsoOrTimestamp(element.getAttribute("data-start"), allDayHint);
    const endAttr = parseIsoOrTimestamp(element.getAttribute("data-end"), allDayHint);

    const start = startAttr?.iso ?? fromAria.start ?? null;
    const allDay = Boolean(
      allDayAttr === "true"
      || (allDayAttr !== "false" && (startAttr?.allDay ?? fromAria.allDay ?? false))
    );
    let end = endAttr?.iso ?? fromAria.end ?? null;
    if (!end && start) {
      const startDate = new Date(start);
      if (!Number.isNaN(startDate.getTime())) {
        const delta = allDay ? 24 * 3600 * 1000 : 3600 * 1000;
        end = toLocalIso(new Date(startDate.getTime() + delta));
      }
    }

    const title = clip(
      element.getAttribute("data-title") || fromAria.title || element.textContent || "",
      MAX_TITLE,
    );
    if (!title || !start) return null;

    const calendarName = clip(element.getAttribute("data-calendar-name") || fromAria.calendarName || "", 200);
    const location = clip(element.getAttribute("data-location") || fromAria.location || "", MAX_LOCATION);

    const entry = { eventId, title, start, end, allDay };
    if (calendarName) entry.calendarName = calendarName;
    if (location) entry.location = location;
    return entry;
  }


  function detectViewName() {
    const attr = document.querySelector(selectors.activeView);
    const fromAttr = attr?.getAttribute("data-active-view") ?? attr?.getAttribute("data-viewkey");
    if (fromAttr) return clean(fromAttr).toLowerCase();
    const match = location.pathname.match(/\/calendar\/(?:u\/\d+\/)?r\/(day|week|month|year|agenda|schedule|customday)/i);
    return match ? match[1].toLowerCase() : "calendar";
  }


  function readVisibleEvents() {
    const byId = new Map();
    const chips = document.querySelectorAll(selectors.eventChip);
    for (const chip of chips) {
      if (byId.size >= MAX_EVENTS) break;
      if (chip.closest(selectors.detailDialog)) continue;
      if (!inViewport(chip)) continue;
      const parsed = readEventChip(chip);
      if (!parsed || byId.has(parsed.eventId)) continue;
      byId.set(parsed.eventId, parsed);
    }
    const events = [...byId.values()];
    const view = detectViewName();
    const rangeLabel = clip(document.querySelector(selectors.rangeHeading)?.textContent ?? "", 200);
    return { view, rangeLabel, events };
  }


  function detectResponse(dialog, fallback = "none") {
    const explicit = lowerTr(
      dialog.getAttribute("data-response")
      ?? dialog.getAttribute("data-response-status")
      ?? dialog.querySelector("[data-response-status]")?.getAttribute("data-response-status")
      ?? ""
    );
    if (["accepted", "yes", "going"].includes(explicit)) return "accepted";
    if (["tentative", "maybe"].includes(explicit)) return "tentative";
    if (["declined", "no"].includes(explicit)) return "declined";

    for (const btn of dialog.querySelectorAll("[aria-pressed='true'], [aria-checked='true'], [data-selected='true']")) {
      const label = lowerTr(
        btn.getAttribute("data-response")
        ?? btn.getAttribute("data-value")
        ?? btn.getAttribute("aria-label")
        ?? btn.textContent
        ?? ""
      );
      if (/\b(?:yes|going|accepted|evet|kat[ıi]l[ıi]yorum)\b/.test(label)) return "accepted";
      if (/\b(?:maybe|tentative|belki)\b/.test(label)) return "tentative";
      if (/\b(?:no|declined|hay[ıi]r|kat[ıi]lm[ıi]yorum)\b/.test(label)) return "declined";
    }
    return fallback;
  }


  function chipFor(eventId) {
    for (const element of document.querySelectorAll(selectors.eventChip)) {
      if (element.getAttribute("data-eventid") !== eventId || element.closest(selectors.detailDialog)) continue;
      const parsed = readEventChip(element);
      if (parsed) return parsed;
    }
    return null;
  }


  function readEventDetails(dialog) {
    if (!dialog || !inViewport(dialog)) return null;
    const eventId = clean(
      dialog.getAttribute("data-eventid")
      ?? dialog.querySelector("[data-eventid]")?.getAttribute("data-eventid")
      ?? location.pathname.match(/\/eventedit\/([^/?#]+)/i)?.[1]
      ?? ""
    );
    if (!eventId) return null;

    const titleNode = dialog.querySelector(selectors.detailTitle);
    const title = clip(dialog.getAttribute("data-title") || titleNode?.textContent || "", MAX_TITLE);

    const timeNode = dialog.querySelector(selectors.detailTime);
    const timeText = clean(timeNode?.getAttribute("aria-label") || timeNode?.textContent || "");
    const fromTimeText = parseAriaMetadata(timeText, null);

    const allDayAttr = dialog.getAttribute("data-all-day");
    const allDayHint = allDayAttr === "true" ? true : (allDayAttr === "false" ? false : fromTimeText.allDay);
    const startAttr = parseIsoOrTimestamp(
      dialog.getAttribute("data-start") ?? timeNode?.getAttribute("data-start"),
      allDayHint,
    );
    const endAttr = parseIsoOrTimestamp(
      dialog.getAttribute("data-end") ?? timeNode?.getAttribute("data-end"),
      allDayHint,
    );

    const chip = startAttr ? null : chipFor(eventId);
    const start = startAttr?.iso ?? chip?.start ?? fromTimeText.start ?? null;
    const allDay = Boolean(
      allDayAttr === "true"
      || (allDayAttr !== "false" && (startAttr?.allDay ?? chip?.allDay ?? fromTimeText.allDay ?? false))
    );
    let end = endAttr?.iso ?? chip?.end ?? fromTimeText.end ?? null;
    if (!end && start) {
      const startDate = new Date(start);
      if (!Number.isNaN(startDate.getTime())) {
        end = toLocalIso(new Date(startDate.getTime() + (allDay ? 24 * 3600 * 1000 : 3600 * 1000)));
      }
    }

    if (!title || !start) return null;

    const locNode = dialog.querySelector(selectors.detailLocation);
    const rawLoc = locNode?.getAttribute("data-event-location")
      ?? stripPrefix(locNode?.getAttribute("aria-label") ?? "", ["location", "konum"])
      ?? locNode?.textContent
      ?? "";
    const location = clip(rawLoc, MAX_LOCATION);

    const descNode = dialog.querySelector(selectors.detailDescription);
    const description = clipMultiline(descNode?.innerText ?? descNode?.textContent ?? "", MAX_DESCRIPTION);

    const orgNode = dialog.querySelector(selectors.detailOrganizer);
    const rawOrg = orgNode?.getAttribute("data-event-organizer")
      ?? stripPrefix(orgNode?.getAttribute("aria-label") ?? "", ["organizer", "düzenleyen"])
      ?? orgNode?.textContent
      ?? "";
    const organizer = clip(rawOrg, MAX_ORGANIZER);

    const calNode = dialog.querySelector(selectors.detailCalendar);
    const rawCal = calNode?.getAttribute("data-calendar-name")
      ?? stripPrefix(calNode?.getAttribute("aria-label") ?? "", ["calendar", "takvim"])
      ?? calNode?.textContent
      ?? "";
    const calendarName = clip(rawCal, 200);

    const response = detectResponse(dialog, fromTimeText.response ?? "none");
    // Only capture presence of a video call, never the meeting URL.
    const hasVideoCall = Boolean(dialog.querySelector(selectors.videoCall));

    const data = {
      eventId,
      title,
      start,
      end,
      allDay,
      location,
      description,
      organizer,
      response,
      hasVideoCall,
    };
    if (calendarName) data.calendarName = calendarName;
    return data;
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
      const currentRoute = location.pathname + location.search + location.hash;
      if (currentRoute !== lastRoute) {
        lastRoute = currentRoute;
        lastDetailSignature = null;
      }
      if (!isCalendarPath() || document.hidden) return;
      const settings = await SecondBrainEvents.getSettings();
      if (!settings.adapters.google_calendar || document.hidden) return;

      // 1. Visible events in the current day/week/month/schedule range.
      const snapshot = readVisibleEvents();
      if (snapshot.events.length > 0) {
        const signature = JSON.stringify([
          snapshot.view,
          snapshot.rangeLabel,
          snapshot.events.map((e) => [e.eventId, e.title, e.start, e.end, e.allDay, e.location ?? "", e.calendarName ?? ""]),
        ]);
        if (signature !== lastEventsSignature) {
          const record = SecondBrainEvents.createEvent({
            mainType: "event",
            adapter: "google_calendar",
            type: "events_viewed",
            data: snapshot,
          });
          if (document.hidden) return;
          console.log("[Second Brain][Google Calendar] Events viewed", record);
          await SecondBrainEvents.sendEvent(record);
          lastEventsSignature = signature;
        }
      }

      // 2. Open event details dialog/popover.
      const dialog = document.querySelector(selectors.detailDialog);
      const detail = dialog ? readEventDetails(dialog) : null;
      if (!detail) {
        lastDetailSignature = null;
      } else {
        const detailSig = JSON.stringify([
          detail.eventId, detail.title, detail.start, detail.end, detail.allDay,
          detail.location, detail.description, detail.response, detail.hasVideoCall,
        ]);
        if (detailSig !== lastDetailSignature) {
          const record = await SecondBrainEvents.createItem({
            adapter: "google_calendar",
            sourceId: detail.eventId,
            type: "event_viewed",
            data: detail,
          });
          if (document.hidden) return;
          console.log("[Second Brain][Google Calendar] Event viewed", record);
          await SecondBrainEvents.sendEvent(record);
          lastDetailSignature = detailSig;
        }
      }
    } catch (error) {
      SecondBrainLogger.warn("[Google Calendar] Cannot capture calendar view.", error.message);
    } finally {
      scanning = false;
      if (scanAgain) { scanAgain = false; scheduleScan(); }
    }
  }


  const observer = new MutationObserver(scheduleScan);
  observer.observe(document.body, {
    subtree: true,
    childList: true,
    attributes: true,
    attributeFilter: ["aria-label", "data-eventid", "data-datekey", "aria-pressed", "style", "class"],
  });
  window.addEventListener("popstate", scheduleScan);
  window.addEventListener("hashchange", scheduleScan);
  document.addEventListener("visibilitychange", scheduleScan);

  globalThis.SecondBrainGoogleCalendar = Object.freeze({
    readVisibleEvents,
    readEventChip,
    readEventDetails,
    parseAriaMetadata,
    parseDateKey,
  });
  console.info("[Second Brain][Google Calendar] Adapter loaded.");
  SecondBrainEvents.getSettings().then((settings) => {
    console.info(`[Second Brain][Google Calendar] Adapter ${settings.adapters.google_calendar ? "enabled" : "disabled"}.`);
  }).catch((error) => SecondBrainLogger.warn("[Google Calendar] Cannot connect to extension.", error.message));
  scheduleScan();
})();
