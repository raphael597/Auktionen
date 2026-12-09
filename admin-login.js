'use strict';

const form = document.querySelector('#staff-signin');
const password = document.querySelector('#staff-password');
const toggle = document.querySelector('#toggle-password');
const message = document.querySelector('#signin-message');
const submit = form.querySelector('button[type="submit"]');

toggle.addEventListener('click', () => {
  const reveal = password.type === 'password';
  password.type = reveal ? 'text' : 'password';
  toggle.textContent = reveal ? 'Verbergen' : 'Anzeigen';
});

form.addEventListener('submit', async event => {
  event.preventDefault();
  if (submit.disabled) return;
  const value = password.value;
  message.hidden = true;
  submit.disabled = true;
  password.disabled = true;
  toggle.disabled = true;
  submit.textContent = 'Anmeldung läuft …';
  try {
    const response = await fetch(form.action, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Auction-Request': '1' },
      body: JSON.stringify({ password: value }),
    });
    if (response.ok) {
      password.value = '';
      const presentation = new URLSearchParams(location.search).get('weiter') === 'anzeige';
      location.replace(presentation ? '/anzeige' : '/admin');
      return;
    }
    if (response.status === 401) throw new Error('Das Passwort stimmt nicht.');
    if (response.status === 429) throw new Error('Zu viele Anmeldeversuche. Bitte warte kurz.');
    throw new Error('Anmeldung fehlgeschlagen. Versuche es erneut.');
  } catch (error) {
    message.textContent = error instanceof TypeError ? 'Die Verbindung ist unterbrochen. Versuche es erneut.' : error.message;
    message.hidden = false;
    submit.disabled = false;
    password.disabled = false;
    toggle.disabled = false;
    submit.textContent = 'Anmelden';
    password.focus();
    password.select();
  }
});
