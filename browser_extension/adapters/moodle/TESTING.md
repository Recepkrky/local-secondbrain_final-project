# Course Site (Moodle) Adapter — Manual Testing

## Configuration for another university
This adapter is configured for `https://obs.yildiz.edu.tr` using a single constant in each layer:
- Extension registry: `MOODLE_ORIGIN` in `browser_extension/shared/adapters.js`
- Extension host permission: matching origin entry in `browser_extension/manifest.json`
- Backend receiver allow-list: `MOODLE_HOST` in `backend/activity/browser/schema.py`

Update those three places to point Core at another university's Moodle instance.

## Scope
- Supported origin: `https://obs.yildiz.edu.tr/*`
- Captured events:
  - `deadlines_viewed` (`mainType: "event"`): Moodle Upcoming events (`/calendar/view.php?view=upcoming`) and Dashboard Timeline block items with `eventId`, `title`, `course`, `type` (`assignment` | `quiz` | `other`), `due` (ISO 8601 with local offset), and `url`.
  - `activity_viewed` (`mainType: "item"`, `itemId` hashed from `cmid`): assignment (`/mod/assign/view.php?id=<cmid>`) and quiz (`/mod/quiz/view.php?id=<cmid>`) pages with `cmid`, `activityType`, `title`, `course`, `opened`, `due`, `cutoff`, `closes`, `submissionStatus`, and `gradingStatus`.
- Supports both English and Turkish Moodle interfaces.
- Privacy: never reads submission text/files, form inputs, passwords, grading lists, or other students' grades; no capture on hidden tabs.

## Manual test steps

1. **Setup**
   - Reload the unpacked extension at `chrome://extensions`.
   - Open extension Options and verify **Course site (Moodle)** is enabled (on by default).
   - Sign in to `https://obs.yildiz.edu.tr/` and open DevTools Console.
   - Verify `[Second Brain][Moodle] Adapter loaded.` and `Adapter enabled.` appear.

2. **Dashboard Timeline and Upcoming events (`deadlines_viewed`)**
   - Open the Moodle Dashboard (`/my/`) where the **Timeline** block is visible, and also open `/calendar/view.php?view=upcoming`.
   - Verify `[Second Brain][Moodle] Deadlines viewed` logs appear with `adapter: "moodle"`, `mainType: "event"`, `itemId: null`, and `data.items` listing upcoming assignments and quizzes with ISO `due` timestamps (with local UTC offset).
   - Trigger minor DOM updates without changing the list: verify no duplicate capture is emitted.

3. **Assignment and Quiz pages (`activity_viewed`)**
   - Open an assignment (`/mod/assign/view.php?id=<cmid>`) with an upcoming due date and `"No attempt"` / `"Deneme yok"` status.
   - Verify `[Second Brain][Moodle] Activity viewed` logs with `mainType: "item"`, `itemId` (SHA-256), `cmid`, `title`, `course`, `opened`/`due`/`cutoff`, `submissionStatus`, and `gradingStatus`.
   - Verify none of your submission text or uploaded files appear in `data`.
   - Test both English and Turkish Moodle language settings to confirm labels such as `"Due:"` / `"Son teslim tarihi:"` and `"Opened:"` / `"Açılış:"` parse cleanly.
   - Open a quiz (`/mod/quiz/view.php?id=<cmid>`) and verify `opened`, `closes`, and attempt state are captured.

4. **Auto-dismiss on submission (backend integration)**
   - With Core running (`reminders.fromCourses` enabled), visit an unsubmitted future assignment: verify a pending `Deadline` suggestion `"<activity> — <course>"` appears on the **Reminders** page with `"From course site: <course>"`.
   - After submitting the assignment, revisit `/mod/assign/view.php?id=<cmid>` (showing `"Submitted for grading"` / `"Notlandırma için gönderildi"`): verify the still-pending suggestion is automatically dismissed, while any reminder you already accepted stays intact.

5. **Disable and hidden tab**
   - Disable **Course site (Moodle)** in Options, reload, and open an assignment: verify nothing is captured.
   - Load a page in a background tab: verify nothing is captured while `document.hidden` is true.
