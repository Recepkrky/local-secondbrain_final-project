const menu = document.querySelector('#workspace-menu');
const menuToggle = document.querySelector('#menu-toggle');
const icons = {
  settings: '<path d="m9 3-1 3-3 1 1 3-1 3 3 1 1 3h4l1-3 3-1-1-3 1-3-3-1-1-3Z"/><circle cx="11" cy="10" r="2.5"/>',
  folders: '<path d="M3 7V5h6l2 2h10v12H3Z"/>',
  notes: '<path d="M6 3h9l4 4v14H6ZM14 3v5h5M9 12h7M9 16h5"/>',
  reminders: '<path d="M5 16h14l-2-3V9a5 5 0 0 0-10 0v4ZM10 20h4M12 2v2"/>',
  profile: '<circle cx="12" cy="8" r="3"/><path d="M5 21v-2a7 7 0 0 1 14 0v2"/>',
  prompt: '<path d="m5 7 5 5-5 5M13 17h6"/>',
  tools: '<path d="M8 3v5M16 3v5M5 8h14v3a7 7 0 0 1-7 7v4M12 18a7 7 0 0 1-7-7"/>'
};
const entries = [['Virtual directories', 'folders'], ['Generated notes', 'notes'], ['Reminders', 'reminders'], ['System prompt', 'prompt'], ['Plugins / tools', 'tools'], ['Settings', 'settings'], ['Profile', 'profile']];
const itemContainer = document.querySelector('#menu-items');
let noticeTimer;
function notify(text) {
  const notice = document.querySelector('#notice');
  notice.textContent = text;
  notice.classList.add('visible');
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => notice.classList.remove('visible'), 2600);
}
entries.forEach(([label, icon], i) => {
  if (i === 3 || i === 5) {
    const divider = document.createElement('div');
    divider.className = 'menu-separator';
    itemContainer.append(divider);
  }
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'menu-item';
  button.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true">${icons[icon]}</svg><span>${label}</span>`;
  button.addEventListener('click', () => notify(`${label} is preview only.`));
  itemContainer.append(button);
});
menuToggle.addEventListener('click', () => {
  if (menu.open) { menu.close(); return; }
  menu.showModal();
  menuToggle.setAttribute('aria-expanded', 'true');
});
document.querySelector('#menu-close').addEventListener('click', () => menu.close());
menu.addEventListener('close', () => {
  menuToggle.setAttribute('aria-expanded', 'false');
  menuToggle.focus();
});
menu.addEventListener('click', event => {
  const rect = menu.getBoundingClientRect();
  if (event.target === menu && (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom)) menu.close();
});
const input = document.querySelector('#chat-input');
const send = document.querySelector('#send-button');
const form = document.querySelector('#chat-form');
input.addEventListener('input', () => {
  send.disabled = !input.value.trim();
  input.style.height = 'auto';
  input.style.height = `${Math.min(input.scrollHeight, 160)}px`;
});
input.addEventListener('keydown', event => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    if (input.value.trim()) form.requestSubmit();
  }
});
form.addEventListener('submit', event => {
  event.preventDefault();
  const text = input.value.trim();
  if (!text) return;
  document.querySelector('.welcome').hidden = true;
  const conversation = document.querySelector('.conversation');
  conversation.hidden = false;
  document.body.classList.add('has-messages');
  const message = document.createElement('div');
  message.className = 'chat-message user';
  message.textContent = text;
  const response = document.createElement('div');
  response.className = 'chat-message assistant';
  const name = document.createElement('strong');
  name.textContent = 'Core';
  response.append(name, document.createTextNode('This is a design preview. Your message stays on this page; the AI and your workspace are not connected.'));
  conversation.append(message, response);
  input.value = '';
  input.style.height = 'auto';
  send.disabled = true;
  input.focus();
  response.scrollIntoView({ block: 'nearest' });
});
