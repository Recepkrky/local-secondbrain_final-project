(() => {
  globalThis.SecondBrainYouTubeSelectors = Object.freeze({
    card: "ytd-rich-item-renderer",
    menuButton: '.ytLockupMetadataViewModelMenuButton button, ytd-menu-renderer button',
    title: 'a.ytLockupMetadataViewModelTitle, a#video-title-link, a#video-title',
    channel: 'yt-content-metadata-view-model a[href^="/@"], yt-content-metadata-view-model a[href^="/channel/"], ytd-channel-name a',
    // A video by several channels ("Anna Cramling and 2 more") has no channel link; its first
    // metadata text is the first channel's name.
    channelText: 'yt-content-metadata-view-model .ytAttributedStringHost',
    menuItem: 'button[role="menuitem"], ytd-menu-service-item-renderer',
    button: 'button, [role="button"]',  // e.g. "New playlist" in the save sheet
    playlistRow: 'toggleable-list-item-view-model, ytd-playlist-add-to-option-renderer',
    playlistTitle: '.ytListItemViewModelTitle, #label',
    selected: '[aria-pressed], [aria-checked], tp-yt-paper-checkbox',
    notification: 'snackbar-container, ytd-notification-action-renderer, tp-yt-paper-toast',
    popup: 'ytd-popup-container',
    // Watch page (watch.js). The player keeps the id "movie_player" and gets the class
    // "ad-showing" while an ad plays in the same video element.
    player: '#movie_player',
    watchTitle: 'ytd-watch-metadata h1 yt-formatted-string, ytd-watch-metadata h1, #title h1',
    watchChannel: 'ytd-watch-metadata ytd-channel-name a, ytd-video-owner-renderer ytd-channel-name a, #owner #channel-name a',
  });
})();
