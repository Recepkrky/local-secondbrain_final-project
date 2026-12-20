(() => {
  if (globalThis.SecondBrainOutlookSelectors) return;

  // Outlook Web (outlook.cloud.microsoft / outlook.office.com / outlook.office365.com / outlook.live.com) DOM selectors.
  // Prefer semantic ARIA roles, labels (English & Turkish), and data-* attributes over obfuscated class names.
  globalThis.SecondBrainOutlookSelectors = Object.freeze({
    account: [
      "#O365_MainLink_Me",
      "[id*='MainLink_Me']",
      "[aria-label*='Account manager']",
      "[aria-label*='Hesap yöneticisi']",
      "[data-account-email]",
    ].join(", "),

    readingPane: [
      "[data-app-section='ReadingPane']",
      "[aria-label='Reading Pane']",
      "[aria-label='Okuma Bölmesi']",
      "[data-testid='reading-pane']",
    ].join(", "),

    message: [
      // Current Outlook web (2025-): one card per message, labelled by its accessible name.
      "[aria-label='E-posta iletisi']",
      "[aria-label='Email message']",
      "[data-message-id]",
      "[data-itemid]",
      "[data-app-section='MessageCard']",
      "[data-testid='message-card']",
      "[role='listitem'][data-convid]",
    ].join(", "),

    messageBody: [
      "[aria-label='Message body']",
      "[aria-label='İleti gövdesi']",
      "[data-testid='message-body-content']",
      "[data-test-id='message-body-content']",
      "[role='document']",
    ].join(", "),

    // The level-2 heading is a folder name in the navigation pane, not the subject: not used.
    threadSubject: [
      "[data-app-section='ConversationSubject']",
      "[role='heading'][id^='CONV_']",
      "[data-testid='conversation-subject']",
      "[aria-label='Subject']",
      "[aria-label='Konu']",
    ].join(", "),

    sender: [
      "[data-testid='message-sender']",
      "[data-test-id='message-sender']",
      "[aria-label^='From:']",
      "[aria-label^='Kimden:']",
      "[aria-label^='Gönderen:']",
      "[aria-label^='Sender:']",
      "[data-sender-email]",
    ].join(", "),

    recipientContainer: [
      "[data-testid='message-recipients']",
      "[data-test-id='message-recipients']",
      "[aria-label^='To:']",
      "[aria-label^='Cc:']",
      "[aria-label^='Kime:']",
      "[aria-label^='Bilgi:']",
    ].join(", "),

    addressNode: "[data-email], [email], [data-recipient-email], [title*='@'], [aria-label*='@']",

    compose: [
      "[aria-label='Compose']",
      "[aria-label='Yeni ileti']",
      "[data-app-section='Compose']",
      "[data-testid='compose-pane']",
      "[data-test-id='compose-pane']",
      "form[data-compose]",
    ].join(", "),

    send: [
      "button[data-testid='ComposeSendButton']",
      "[data-testid='ComposeSendButton'] button",
      "button[aria-label='Send']",
      "button[aria-label^='Send ']",
      "button[aria-label='Gönder']",
      "button[aria-label^='Gönder ']",
      "button[title='Send']",
      "button[title^='Send ']",
      "button[title='Gönder']",
      "button[title^='Gönder ']",
    ].join(", "),

    composeSubject: [
      "input[aria-label='Konu']",
      "input[aria-label='Subject']",
      "input[placeholder='Konu ekleyin']",
      "input[aria-label='Add a subject']",
      "input[aria-label='Konu ekle']",
      "input[placeholder='Add a subject']",
      "input[placeholder='Konu ekle']",
      "input[name='subject']",
    ].join(", "),

    composeBody: [
      "[role='textbox'][aria-label*='Message body']",
      "[role='textbox'][aria-label*='İleti gövdesi']",
      "[contenteditable='true'][aria-label*='Message body']",
      "[contenteditable='true'][aria-label*='İleti gövdesi']",
      "[contenteditable='true'][role='textbox']",
    ].join(", "),

    recipientFields: Object.freeze({
      to: "[data-recipient-kind='to'], [aria-label='To'], [aria-label^='To '], [aria-label='Kime'], [aria-label^='Kime ']",
      cc: "[data-recipient-kind='cc'], [aria-label='Cc'], [aria-label^='Cc '], [aria-label='Bilgi'], [aria-label^='Bilgi ']",
      bcc: "[data-recipient-kind='bcc'], [aria-label='Bcc'], [aria-label^='Bcc '], [aria-label='Gizli'], [aria-label^='Gizli ']",
    }),

    // Current Outlook web: a resolved recipient is a span whose aria-label is the address.
    recipientChip: "[data-email], [email], [data-recipient-email], [data-persona-email], [title*='@'], [aria-label*='@']",
    recipientInput: "input:not([type='password']):not([type='file']):not([type='hidden']), textarea",
  });
})();
