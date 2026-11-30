/* Sign-up page: check the form in the browser before sending it, so a mistake does not reload the page
   or clear what was typed. The rules are not listed on the page; a message appears only after a mistake.
   The server checks the same rules again (app.py, register), so this is a convenience, not the security. */
(function () {
  'use strict';
  const form = document.getElementById('registerForm');
  const box = document.getElementById('formError');
  if (!form || !box) return;
  const field = (name) => form.elements[name];
  const password = field('password');
  document.querySelectorAll('[data-toggle-password]').forEach((button) => {
    button.addEventListener('click', () => {
      const target = document.getElementById(button.dataset.togglePassword);
      if (!target) return;
      const showing = target.type === 'password';
      target.type = showing ? 'text' : 'password';
      button.textContent = showing ? 'Hide' : 'Show';
      button.setAttribute('aria-label', showing ? 'Hide password' : 'Show password');
    });
  });

  function problem() {
    const username = field('username').value.trim();
    const email = field('email').value.trim();
    const pw = field('password').value;
    if (!/^[A-Za-z0-9_]{3,30}$/.test(username)) return ['username', 'Username must be 3–30 letters, numbers or underscores.'];
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) return ['email', 'Enter a valid email.'];
    if (pw.length < 10 || pw.length > 128) return ['password', 'Password must be 10–128 characters.'];
    if (!/[A-Z]/.test(pw)) return ['password', 'Password must contain at least one uppercase letter.'];
    if (!/[a-z]/.test(pw)) return ['password', 'Password must contain at least one lowercase letter.'];
    if (!/[0-9]/.test(pw)) return ['password', 'Password must contain at least one number.'];
    if (!/[^A-Za-z0-9]/.test(pw)) return ['password', 'Password must contain at least one special character.'];
    if (pw !== field('confirm').value) return ['confirm', 'Passwords do not match.'];
    return null;
  }

  form.addEventListener('submit', function (event) {
    const found = problem();
    if (!found) return;                       // all good: send to the server
    event.preventDefault();                   // stay on the page and keep everything typed
    document.querySelectorAll('.registration-form .alert:not(#formError)').forEach((el) => el.remove());
    box.textContent = found[1];
    box.hidden = false;
    field(found[0]).focus();
  });

  form.addEventListener('input', function () { box.hidden = true; });
})();
