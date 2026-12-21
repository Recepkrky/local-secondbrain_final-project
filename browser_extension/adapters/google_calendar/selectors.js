(() => {
  if (globalThis.SecondBrainGoogleCalendarSelectors) return;

  // Google Calendar (calendar.google.com/calendar/*) DOM selectors.
  // Prefer data-* attributes and ARIA roles/labels over obfuscated Closure class names.
  globalThis.SecondBrainGoogleCalendarSelectors = Object.freeze({
    eventChip: "[data-eventid][data-eventchip], [data-eventchip][data-eventid], [data-eventid][role='button'], [role='gridcell'] [data-eventid], [role='main'] [data-eventid]",
    rangeHeading: "[data-view-heading], [role='banner'] [role='heading'], header [role='heading'], [role='heading'][aria-level='1']",
    activeView: "[data-active-view], [data-viewkey]",

    detailDialog: "#xDetDlg, [role='dialog'][data-eventid], [role='dialog'][data-view-id='event-details'], [data-view-id='event-details']",
    detailTitle: "#rAECCd, [data-event-title], [role='heading'], h1, h2",
    detailTime: "[data-event-time], [data-start-time], .AzuXid, [aria-label^='Time:'], [aria-label^='Saat:']",
    detailLocation: "#xDetDlgLoc, [data-event-location], [aria-label^='Location:'], [aria-label^='Konum:']",
    detailDescription: "#xDetDlgDesc, [data-event-description], [aria-label^='Description:'], [aria-label^='Açıklama:']",
    detailOrganizer: "#xDetDlgOrg, [data-event-organizer], [aria-label^='Organizer:'], [aria-label^='Düzenleyen:']",
    detailCalendar: "#xDetDlgCal, [data-calendar-name], [aria-label^='Calendar:'], [aria-label^='Takvim:']",
    detailResponse: "[data-response-status], [data-response][aria-pressed='true'], [aria-pressed='true'][data-value]",
    videoCall: [
      "a[href*='meet.google.com']",
      "a[href*='zoom.us']",
      "a[href*='teams.microsoft.com']",
      "a[href*='webex.com']",
      "[data-video-call='true']",
      "[aria-label*='Join with Google Meet' i]",
      "[aria-label*='Google Meet ile katıl' i]",
      "[aria-label*='Join video call' i]",
    ].join(", "),
  });
})();
