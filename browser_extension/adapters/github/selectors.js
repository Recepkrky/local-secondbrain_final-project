(() => {
  globalThis.SecondBrainGitHubSelectors = Object.freeze({
    navigation: 'nav[aria-label="Repository files"]',
    selectedTab: 'a[aria-current="page"]',
    tabText: '[data-component="text"]',
    rendered: 'article.markdown-body',
    legacyReadme: '#readme article.markdown-body',
    repositoryId: 'meta[name="octolytics-dimension-repository_id"]',
    repositoryName: 'meta[name="octolytics-dimension-repository_nwo"]',
  });
})();
