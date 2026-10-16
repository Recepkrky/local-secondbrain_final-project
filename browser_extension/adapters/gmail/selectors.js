(() => {
  globalThis.SecondBrainGmailSelectors = Object.freeze({
    compose: '.M9, .ip',
    send: '[role="button"].aoO, button[data-tooltip^="Send"], [role="button"][data-tooltip^="Send"], [role="button"][data-tooltip^="Gönder"]',
    composeBody: '[contenteditable="true"][role="textbox"]',
    composeSubject: 'input[name="subjectbox"], input[name="subject"]',
    recipientChip: '[data-hovercard-id], [email], [data-email]',
    recipientInput: 'input, textarea',
    message: '.adn[data-message-id], .adn[data-legacy-message-id]',
    messageBody: '.a3s',
    sender: '.gD[email]',
    messageRecipient: '.g2[email]',
    threadSubject: 'h2.hP',
    account: 'a[aria-label*="Google Account"], a[aria-label*="Google Hesabı"]',
  });
})();
