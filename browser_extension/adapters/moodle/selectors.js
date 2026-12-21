(() => {
  if (globalThis.SecondBrainMoodleSelectors) return;

  // Moodle (obs.yildiz.edu.tr) DOM selectors for Upcoming events, Dashboard Timeline,
  // and Assignment/Quiz activity views. Supports both English and Turkish Moodle interfaces.
  globalThis.SecondBrainMoodleSelectors = Object.freeze({
    // Upcoming events page (/calendar/view.php?view=upcoming)
    upcomingContainer: "[data-region='calendar'], .calendarwrapper, .eventlist",
    upcomingEvent: ".eventlist [data-type='event'], .eventlist [data-event-id], [data-region='event-item'], .event[data-event-id]",
    upcomingTitle: "h3.name, .name, [data-event-title], .card-header h3, .referer a",
    upcomingCourse: "a[href*='/course/view.php'], [data-course-name], .course",
    upcomingActivityLink: "a[href*='/mod/'], .card-footer a.card-link, a.event-link",

    // Dashboard Timeline block (/my/ or home)
    timelineContainer: "[data-region='timeline'], .block_timeline, [data-block='timeline']",
    timelineItem: "[data-region='event-list-item'], .list-group-item[data-event-id]",
    timelineDateGroup: "[data-region='event-list-content-date'], [data-timestamp]",

    // Assignment & Quiz pages (/mod/assign/view.php, /mod/quiz/view.php)
    activityTitle: ".page-header-headings h1, [role='main'] h1, [role='main'] h2, h1",
    breadcrumbCourse: ".breadcrumb a[href*='/course/view.php'], nav[aria-label*='Navigation'] a[href*='/course/view.php'], nav[aria-label*='Gezinme'] a[href*='/course/view.php'], [data-course-name]",
    activityDates: "[data-region='activity-dates'], .activity-dates",
    submissionTable: ".submissionstatustable table, .submissionstatustable, table.generaltable",
    quizInfo: ".quizinfo, [data-region='quiz-info']",
    quizAttemptsTable: "table.quizattemptsummary, .quizattemptsummary table",
  });
})();
