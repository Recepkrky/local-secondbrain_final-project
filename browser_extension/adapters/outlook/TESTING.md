# Outlook Web Mail Adapter — Manual Testing

## Scope
- Supported origins: `https://outlook.cloud.microsoft/*` (mail routes only), `https://outlook.office.com/mail/*`, `https://outlook.office365.com/mail/*`, `https://outlook.live.com/mail/*`
- Captured events:
  - `email_viewed` (`mainType: "item"`): opened incoming messages in the reading pane or full view (once per message per route; collapsed messages and your own sent copies are skipped).
  - `email_send_clicked` (`mainType: "event"`): draft snapshot (`subject`, `body`, `to`, `cc`, `bcc`) when you click Send in a compose form.
- Privacy: no attachments, no password or non-compose form inputs, no capture on hidden tabs.

## Manual test steps

1. **Setup**
   - Reload the unpacked extension at `chrome://extensions`.
   - Open extension Options and verify **Outlook** is enabled (on by default) and the backend URL is `http://127.0.0.1:8000/events`.
   - Open Outlook web mail (`outlook.cloud.microsoft/mail/`, `outlook.office.com/mail/` or `outlook.live.com/mail/`) and open DevTools Console.
   - Verify `[Second Brain][Outlook] Adapter loaded.` and `Adapter enabled.` appear.

2. **Received email (`email_viewed`)**
   - Click a received message thread in the Inbox so its body is visible in the reading pane.
   - Verify one `[Second Brain][Outlook] Email viewed` log appears with `adapter: "outlook"`, `mainType: "item"`, `itemId` (64-char SHA-256), and `data: { account, messageId, subject, sender, recipients, body }`.
   - Scroll slightly or click inside the same open message: verify it is **not** captured a second time.
   - Open a multi-message thread with a collapsed earlier message: verify the collapsed message is skipped until expanded, and your own sent replies in the thread are skipped.
   - Open **Sent Items** (`/mail/sentitems`): verify viewing your own sent messages does not emit `email_viewed`.

3. **Sending an email (`email_send_clicked`)**
   - Click **New mail**, enter a recipient in `To` (and optionally `Cc`/`Bcc`), add a subject and body (e.g., `"I will send the slides tomorrow at 14:00"`), and click **Send**.
   - Verify one `[Second Brain][Outlook] Send clicked` log appears with `mainType: "event"`, `itemId: null`, and `data: { subject, body, to, cc, bcc }`.
   - Verify any attached files are not included in the payload.

4. **Disable and hidden tab**
   - Disable **Outlook** in Options, reload the tab, open a message, and click Send: verify nothing is captured.
   - Re-enable Outlook, switch away to another tab while a message loads: verify nothing is captured while `document.hidden` is true.

5. **Backend integration**
   - With Core running (`reminders.fromEmail` enabled), view an Outlook email containing a concrete future deadline or meeting.
   - Open the **Reminders** page in Core and verify a pending suggestion appears with `"From email: <subject>"` and the matching quote.
