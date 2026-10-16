(() => {
  globalThis.SecondBrainMediumSelectors = Object.freeze({
    title: 'article [data-testid="storyTitle"], article h1.pw-post-title',
    paragraphs: '[data-selectable-paragraph]',
    gate: '[data-dd-action-name*="post_regwall"], [data-dd-action-name*="post_paywall"], [data-testid="paywall"], [data-testid="regwall"]',
    gateText: 'h1, h2, h3, p',
    canonical: 'link[rel="canonical"]',
  });
})();
