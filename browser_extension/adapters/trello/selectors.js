(() => {
  globalThis.SecondBrainTrelloSelectors = Object.freeze({
    board: '[data-testid="board-view"]',
    title: '[data-testid="board-name-display"]',
    canvas: '[data-testid="board-canvas"]',
    list: '[data-testid="list"]',
    listName: '[data-testid="list-name"]',
    card: '[data-testid="trello-card"]',
    cardName: '[data-testid="card-name"]',
  });
})();
