(() => {
  globalThis.SecondBrainYouTubeSelectors = Object.freeze({
    card: "ytd-rich-item-renderer",
    menuButton: '.ytLockupMetadataViewModelMenuButton button, ytd-menu-renderer button',
    title: 'a.ytLockupMetadataViewModelTitle, a#video-title-link, a#video-title',
    channel: 'yt-content-metadata-view-model a[href^="/@"], yt-content-metadata-view-model a[href^="/channel/"], ytd-channel-name a',
    menuItem: 'button[role="menuitem"], ytd-menu-service-item-renderer',
    playlistRow: 'toggleable-list-item-view-model, ytd-playlist-add-to-option-renderer',
    playlistTitle: '.ytListItemViewModelTitle, #label',
    selected: '[aria-pressed], [aria-checked], tp-yt-paper-checkbox',
    notification: 'snackbar-container, ytd-notification-action-renderer, tp-yt-paper-toast',
    popup: 'ytd-popup-container',
  });
})();
