function initMenu() {
  const toggle = document.getElementById('menu-toggle');
  const nav = document.getElementById('site-nav');
  const overlay = document.getElementById('nav-overlay');
  if (!toggle || !nav || !overlay) return;
  nav.inert = true;
  const header = toggle.closest('.topbar');
  function measureHeader() {
    if (header) document.documentElement.style.setProperty('--topbar-height', `${header.getBoundingClientRect().height}px`);
  }
  measureHeader();
  if (header) new ResizeObserver(measureHeader).observe(header, {box: 'border-box'});
  window.addEventListener('resize', measureHeader);

  function closeMenu(restoreFocus = true) {
    if (!nav.classList.contains('open')) return;
    nav.classList.remove('open');
    nav.inert = true;
    toggle.classList.remove('open');
    overlay.hidden = true;
    toggle.setAttribute('aria-expanded', 'false');
    if (restoreFocus) toggle.focus();
  }
  function openMenu() {
    nav.inert = false;
    nav.classList.add('open');
    toggle.classList.add('open');
    overlay.hidden = false;
    toggle.setAttribute('aria-expanded', 'true');
    nav.querySelector('a, button')?.focus();
  }
  toggle.addEventListener('click', () => nav.classList.contains('open') ? closeMenu() : openMenu());
  overlay.addEventListener('click', () => closeMenu());
  nav.addEventListener('click', (event) => {
    if (event.target.closest('a')) closeMenu(false);
  });
  document.addEventListener('keydown', (event) => {
    if (!nav.classList.contains('open')) return;
    if (event.key === 'Escape') { event.preventDefault(); closeMenu(); }
    if (event.key !== 'Tab') return;
    const controls = [toggle, ...nav.querySelectorAll('a[href], button:not(:disabled)')];
    const first = controls[0], last = controls[controls.length - 1];
    if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
  });
}
document.addEventListener('DOMContentLoaded', initMenu);
