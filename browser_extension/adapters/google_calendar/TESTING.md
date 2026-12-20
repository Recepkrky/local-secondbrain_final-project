# Google Calendar Adapter — Manual Testing

## Scope
- Supported origin: `https://calendar.google.com/calendar/*`
- Captured events:
  - `events_viewed` (`mainType: "event"`): visible events (up to 200) in day, week, month, or schedule views with `eventId`, `title`, `start`, `end` (ISO 8601 with local offset), `allDay`, optional `calendarName` and `location`. Declined events are skipped; unchanged ranges are never emitted twice in a row.
  - `event_viewed` (`mainType: "item"`, `itemId` hashed from `eventId`): open event details with `eventId`, `title`, `start`, `end`, `allDay`, `location`, `description` (trimmed to 4000 chars), `organizer`, `response` (`accepted` | `tentative` | `declined` | `none`), and `hasVideoCall` (boolean only; meeting URLs are never captured).
- Privacy: no video-call URLs, no form inputs, no capture on hidden tabs.

## Manual test steps

1. **Setup**
   - Reload the unpacked extension at `chrome://extensions`.
   - Open extension Options and confirm **Google Calendar** is enabled (on by default).
   - Open `https://calendar.google.com/calendar/` and open DevTools Console.
   - Verify `[Second Brain][Google Calendar] Adapter loaded.` and `Adapter enabled.` appear.

2. **Range view (`events_viewed`)**
   - Load a week or month view with upcoming timed, all-day, and declined events.
   - Verify one `[Second Brain][Google Calendar] Events viewed` log appears with `adapter: "google_calendar"`, `mainType: "event"`, `itemId: null`, and `data.events` containing timed events (`allDay: false`) and all-day events (`allDay: true`), with `start`/`end` in ISO format with local offset.
   - Verify any declined event is excluded from `data.events`.
   - Stay on the same range and trigger minor UI hover/re-renders: verify no duplicate `events_viewed` is sent.
   - Navigate to the next week/month: verify a new `events_viewed` event is captured for the new range.

3. **Event details (`event_viewed`)**
   - Click an event to open its details popover (preferably one with a description, location, and Google Meet link).
   - Verify one `[Second Brain][Google Calendar] Event viewed` log appears with `mainType: "item"`, a 64-char `itemId`, `hasVideoCall: true` (and **no** `meet.google.com` URL anywhere in `data`), `description` trimmed to ≤ 4000 characters, and `response` set accurately.
   - Close and reopen the event: verify the same `itemId` is produced with a new event `id`.

4. **Disable and hidden tab**
   - Disable **Google Calendar** in Options, reload the tab, and open an event: verify nothing is captured.
   - Switch to another tab before navigating: verify nothing is captured while `document.hidden` is true.

5. **Backend integration**
   - With Core running (`reminders.fromCalendar` enabled), view an upcoming event within the next 30 days.
   - Open the **Reminders** page in Core and verify a pending `Meeting` suggestion appears with `"From Calendar: <title>"`, correct due date/time (or `All day`), and location/calendar in the note.
   - Verify past events, events > 30 days away, and declined events do not create suggestions.
