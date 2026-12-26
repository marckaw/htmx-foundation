// Shared disclosure, dropdown and HTMX behaviour. Domain state and offline replay stay local.
(function () {
  // Back/Forward to a pushed URL is a real page load: the server renders the
  // whole page from the URL, so controls and list can never disagree and an
  // htmx snapshot or fragment can never be swapped into <body>.
  if (window.htmx) {
    htmx.config.historyCacheSize = 0;
    htmx.config.refreshOnHistoryMiss = true;
    // Scroll and focus are restored by the swap hooks below, never by htmx.
    htmx.config.defaultFocusScroll = false;
  }

  const pending = new WeakSet();
  const scopedTimers = new WeakMap();

  // Global feedback is a fixed toast in #request-feedback (never in page flow);
  // a [data-feedback-scope] region keeps its message inline next to the control.
  function toastRegion() {
    let region = document.getElementById('request-feedback');
    if (!region) {
      region = document.createElement('div');
      region.id = 'request-feedback';
      document.body.append(region);
    }
    region.setAttribute('aria-live', 'polite');
    return region;
  }
  // Chrome on Android leaves the layout viewport's height unchanged under the on-screen keyboard, which
  // then covers anything fixed at the foot: lift the toast region by the covered height.
  function liftToasts() {
    const region = document.getElementById('request-feedback');
    const viewport = window.visualViewport;
    if (!region || !viewport) return;
    region.style.setProperty('--keyboard-inset', `${Math.max(0, innerHeight - viewport.height - viewport.offsetTop)}px`);
  }
  function removeToast(toast) {
    clearTimeout(toast._timer);
    const region = toast.parentElement;
    toast.remove();
    if (region && !region.querySelector('.toast')) region.hidden = true;
  }
  // notify(message, {error, undo, actions, sticky}): errors stay until dismissed (x) or a later
  // request succeeds; confirmations fade after 4s, or 8s when they offer Undo
  // (a path that is POSTed with htmx). `actions` adds buttons ({label, onClick, secondary});
  // a `sticky` error also survives later successful requests (e.g. failed offline syncs).
  function notify(message, { error = false, undo = '', actions = [], sticky = false } = {}) {
    const region = toastRegion();
    region.querySelectorAll(error ? '.toast--error' : '.toast:not(.toast--error)').forEach((old) => {
      if (!error || old.firstChild.textContent === message) removeToast(old);
    });
    const toast = document.createElement('div');
    toast.className = error ? 'toast toast--error' : 'toast';
    toast.setAttribute('role', error ? 'alert' : 'status');
    const text = document.createElement('span');
    text.className = 'toast-text';
    text.textContent = message;
    toast.append(text);
    if (undo || error || actions.length) {
      const buttons = document.createElement('span');
      buttons.className = 'toast-actions';
      for (const action of actions) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = action.secondary ? 'secondary compact' : 'compact';
        button.textContent = action.label;
        button.addEventListener('click', () => { removeToast(toast); action.onClick?.(); });
        buttons.append(button);
      }
      if (undo) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'secondary compact';
        button.textContent = 'Undo';
        button.dataset.toastUndo = undo;
        buttons.append(button);
      }
      if (error) {
        const close = document.createElement('button');
        close.type = 'button';
        close.className = 'icon-button';
        close.setAttribute('aria-label', 'Dismiss');
        close.dataset.toastClose = '';
        close.textContent = '×';
        buttons.append(close);
      }
      toast.append(buttons);
    }
    toast._sticky = sticky;
    region.hidden = false;
    region.append(toast);
    liftToasts();
    region.scrollTop = region.scrollHeight; // in a stack taller than the screen, the new one shows
    if (!error) toast._timer = setTimeout(() => removeToast(toast), undo || actions.length ? 8000 : 4000);
    return toast;
  }
  window.ui = Object.assign(window.ui || {}, { notify, dismiss: removeToast });

  document.addEventListener('click', (event) => {
    const close = event.target.closest?.('[data-toast-close]');
    if (close) { removeToast(close.closest('.toast')); return; }
    const undo = event.target.closest?.('[data-toast-undo]');
    if (!undo || !window.htmx) return;
    const toast = undo.closest('.toast');
    const done = () => removeToast(toast);
    htmx.ajax('POST', undo.dataset.toastUndo, { source: undo, target: document.body, swap: 'none' }).then(done, done);
  });

  function scopedOutput(element) {
    return element?.closest?.('[data-feedback-scope]')?.querySelector('[data-request-feedback]') || null;
  }
  function feedback(element, message, error = false) {
    const output = scopedOutput(element);
    if (!output) { notify(message, { error }); return; }
    clearTimeout(scopedTimers.get(output));
    output.hidden = false;
    output.textContent = message;
    output.classList.toggle('notice--error', error);
    output.setAttribute('role', error ? 'alert' : 'status');
    if (!error) scopedTimers.set(output, setTimeout(() => { output.hidden = true; }, 4000));
  }
  function clearError(element) {
    const output = scopedOutput(element);
    if (output) { if (output.classList.contains('notice--error')) output.hidden = true; return; }
    document.querySelectorAll('#request-feedback .toast--error').forEach((toast) => { if (!toast._sticky) removeToast(toast); });
  }

  // Disclosures: a Done button closes, Escape closes and returns focus.
  document.addEventListener('click', (event) => {
    const close = event.target.closest('[data-disclosure-close]');
    if (!close) return;
    const details = close.closest('details');
    if (!details) return;
    details.open = false;
    details.querySelector('summary')?.focus();
  });
  document.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape') return;
    const details = event.target.closest('details[open]');
    if (!details) return;
    details.open = false;
    details.querySelector('summary')?.focus();
    event.preventDefault();
  });

  // A filter panel that was closed stays closed across a swap (restore, below); one that was never
  // open is left to the server, which may render it open to show a filter it has just applied.
  document.addEventListener('toggle', (event) => {
    const details = event.target;
    if (details.matches?.('.filter-disclosure')) details.toggleAttribute('data-shut', !details.open);
  }, true);

  // Return position. Leaving a page by a plain link or form and coming
  // back to it (Edit then Cancel or Save, a form that redirects to its own page)
  // used to land at the top, at a #hash or at an app's start point. On leaving,
  // the tapped control's id'd ancestors and neighbours and their screen tops are
  // saved for that page (sessionStorage, 30 min); the next plain navigation back
  // to the page reopens the <details id> the control was in and puts the first
  // anchor that still exists back where it was. A return may add query
  // parameters (?saved=1) but must keep the page's own. Links in the site
  // navigation (.topbar, nav, .drawer, [data-fresh-nav]) open their page fresh;
  // Back/Forward and reloads keep the browser's own position.
  const RETURN_KEY = 'ui:return-positions';
  const RETURN_MS = 30 * 60 * 1000;
  const FRESH_NAV = '[data-fresh-nav], .topbar, nav, .drawer';
  function readReturns() {
    try { return JSON.parse(sessionStorage.getItem(RETURN_KEY) || '{}') || {}; } catch (err) { return {}; }
  }
  function writeReturns(map) {
    try { sessionStorage.setItem(RETURN_KEY, JSON.stringify(map)); } catch (err) { /* storage unavailable */ }
  }
  function sameOriginUrl(href) {
    try { const url = new URL(href, location.href); return url.origin === location.origin ? url : null; } catch (err) { return null; }
  }
  // Ids that locate `element` on the page, best first: it and its id'd
  // ancestors, then the id'd siblings above and below each of those.
  function returnAnchors(element) {
    const chain = [];
    for (let node = element; node && node !== document.body; node = node.parentElement) if (node.id) chain.push(node);
    const ids = chain.map((node) => node.id);
    chain.forEach((node) => {
      for (const step of ['previousElementSibling', 'nextElementSibling']) {
        let count = 0;
        for (let sib = node[step]; sib && count < 2; sib = sib[step]) if (sib.id) { ids.push(sib.id); count += 1; }
      }
    });
    return Array.from(new Set(ids)).slice(0, 12);
  }
  let lastTrigger = null;
  function saveReturn() {
    // A trigger tapped in the last minute (a slow form POST included), else what
    // sits a third of the way down the screen (a script-driven navigation).
    const recent = lastTrigger && Date.now() - lastTrigger.at < 60000 && lastTrigger.element?.isConnected ? lastTrigger.element : null;
    const element = recent || document.elementFromPoint(innerWidth / 2, innerHeight / 3);
    if (!element) return;
    const tops = {};
    returnAnchors(element).forEach((id) => {
      const el = document.getElementById(id);
      if (el?.getClientRects().length) tops[id] = Math.round(el.getBoundingClientRect().top);
    });
    const open = [];
    for (let d = element.closest('details[id][open]'); d; d = d.parentElement?.closest('details[id][open]')) {
      // A filter panel's id is for swaps: after Apply the next page shows it as the server renders it.
      if (!d.matches('.dropdown, .filter-disclosure')) open.push(d.id);
    }
    const map = readReturns();
    map[location.pathname] = { search: location.search, tops, order: Object.keys(tops), open, y: Math.round(scrollY), at: Date.now() };
    writeReturns(map);
  }
  function noteTrigger(element, href) {
    const url = sameOriginUrl(href);
    if (!url) return;
    const samePage = url.pathname === location.pathname && url.search === location.search;
    if (samePage && url.hash) return; // an in-page #link, not a navigation
    if (element.closest(FRESH_NAV)) {
      const map = readReturns();
      map.fresh = { path: url.pathname, at: Date.now() };
      writeReturns(map);
      lastTrigger = { element: null, at: Date.now() }; // nothing to come back to
      return;
    }
    lastTrigger = { element, at: Date.now() };
    saveReturn();
  }
  document.addEventListener('click', (event) => {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const link = event.target.closest?.('a[href]');
    if (!link || link.hasAttribute('download') || (link.target && link.target !== '_self')) return;
    noteTrigger(link, link.href);
  });
  document.addEventListener('submit', (event) => {
    if (event.defaultPrevented) return;
    const form = event.target;
    if ((form.getAttribute('target') || '_self') !== '_self') return;
    // getAttribute: a field named "action" shadows form.action.
    noteTrigger(event.submitter || form, event.submitter?.getAttribute('formaction') || form.getAttribute('action') || location.href);
  });
  // A script-driven navigation (location.assign) has no tapped control; save the reading position.
  window.addEventListener('pagehide', (event) => { if (!event.persisted && !(lastTrigger && Date.now() - lastTrigger.at < 60000)) saveReturn(); });

  function takeReturn() {
    const map = readReturns();
    const now = Date.now();
    for (const key of Object.keys(map)) if (!(now - map[key]?.at < RETURN_MS)) delete map[key];
    const saved = map[location.pathname];
    const fresh = map.fresh?.path === location.pathname && now - map.fresh.at < 60000;
    delete map[location.pathname];
    if (map.fresh?.path === location.pathname) delete map.fresh;
    writeReturns(map);
    const type = performance.getEntriesByType?.('navigation')?.[0]?.type || 'navigate';
    if (!saved || fresh || type !== 'navigate') return null;
    const here = new URLSearchParams(location.search);
    for (const [key, value] of new URLSearchParams(saved.search)) if (!here.getAll(key).includes(value)) return null;
    return saved;
  }
  const returning = takeReturn();
  // A restored page keeps its own id'd elements still; ids are page-unique, so the first live one wins.
  function applyReturn() {
    if (!returning) return false;
    returning.open.forEach((id) => { const details = document.getElementById(id); if (details) details.open = true; });
    const id = returning.order.find((key) => document.getElementById(key)?.getClientRects().length);
    if (id) {
      const delta = document.getElementById(id).getBoundingClientRect().top - returning.tops[id];
      if (Math.abs(delta) > 1) window.scrollBy(0, delta);
    } else if (returning.search === location.search) {
      window.scrollTo(0, returning.y);
    }
    return true;
  }
  window.ui = Object.assign(window.ui || {}, { returning: !!returning });

  // A URL hash that points at (or inside) a collapsed <details> opens it, so a
  // redirect to /settings#section lands on the section that was just changed.
  // A returning page opens it but keeps the restored position.
  function openHashTarget(event) {
    if (!location.hash) return;
    let target = null;
    try { target = document.getElementById(decodeURIComponent(location.hash.slice(1))); } catch (err) { return; }
    for (let details = target?.closest('details'); details; details = details.parentElement?.closest('details')) details.open = true;
    if (returning && event?.type === 'DOMContentLoaded') return;
    target?.scrollIntoView({ block: 'start' });
  }
  // App scripts' own load-time scrolling (a start marker) runs first; the return position wins.
  // The browser may still scroll to a #hash or shift the layout (images) while the page loads,
  // so it is applied again on load unless the user has started scrolling.
  let userScrolled = false;
  ['wheel', 'touchstart', 'keydown', 'pointerdown'].forEach((type) => {
    window.addEventListener(type, () => { userScrolled = true; }, { once: true, passive: true, capture: true });
  });
  document.addEventListener('DOMContentLoaded', (event) => {
    openHashTarget(event);
    if (applyReturn()) window.addEventListener('load', () => { if (!userScrolled) applyReturn(); }, { once: true });
  });
  window.addEventListener('hashchange', openHashTarget);

  // Dropdowns: <details class="dropdown"> with a .dropdown-panel. The panel is
  // moved to position:fixed on open and kept inside the visual viewport.
  const dropdown = '.dropdown';
  // Focus in a closing panel would fall to the page: the menu's button takes it.
  function closeDropdown(details, restoreFocus = false) {
    const held = details.querySelector('.dropdown-panel')?.contains(document.activeElement);
    details.open = false;
    if (restoreFocus || held) details.querySelector('summary')?.focus({ preventScroll: true });
  }
  function placeDropdown(details) {
    const menu = details.querySelector('.dropdown-panel');
    if (!menu) return;
    const trigger = details.querySelector('summary').getBoundingClientRect();
    const viewport = window.visualViewport;
    const left = viewport?.offsetLeft || 0;
    const top = viewport?.offsetTop || 0;
    const width = viewport?.width || innerWidth;
    const bottom = top + (viewport?.height || innerHeight);
    const headerBottom = document.querySelector('.topbar')?.getBoundingClientRect().bottom || top;
    const inset = 12, gap = 4;
    menu.style.position = 'fixed';
    menu.style.maxWidth = `${Math.min(320, width - inset * 2)}px`;
    menu.style.maxHeight = `${Math.max(44, bottom - Math.max(top, headerBottom) - inset * 2)}px`;
    const size = menu.getBoundingClientRect();
    menu.style.left = `${Math.max(left + inset, Math.min(trigger.right - size.width, left + width - size.width - inset))}px`;
    const below = trigger.bottom + gap;
    const above = trigger.top - gap - size.height;
    menu.style.top = `${Math.max(Math.max(top, headerBottom) + inset, Math.min(below + size.height <= bottom - inset ? below : above, bottom - size.height - inset))}px`;
  }
  const openDropdowns = () => document.querySelectorAll(`${dropdown}[open]`);
  // Hiding the on-screen keyboard resizes the visual viewport and then scrolls it, which reads as a user
  // scroll. A scroll this soon after a viewport resize or after the menu opened re-places the menu, not closes it.
  const KEYBOARD_SETTLE_MS = 300;
  let viewportResizedAt = -Infinity;
  const openedAt = new WeakMap();
  const settlingScroll = (details) => {
    const now = performance.now();
    return now - viewportResizedAt < KEYBOARD_SETTLE_MS || now - (openedAt.get(details) ?? -Infinity) < KEYBOARD_SETTLE_MS;
  };
  const scrolledDropdown = (details) => (settlingScroll(details) ? placeDropdown(details) : closeDropdown(details));
  document.addEventListener('toggle', (event) => {
    const details = event.target;
    if (!details.matches?.(dropdown) || !details.open) return;
    openedAt.set(details, performance.now());
    openDropdowns().forEach((other) => { if (other !== details) closeDropdown(other); });
    placeDropdown(details);
  }, true);
  document.addEventListener('click', (event) => {
    openDropdowns().forEach((details) => { if (!details.contains(event.target)) closeDropdown(details); });
    // Choosing a menu item (button or link) closes its menu; checkbox and field
    // panels stay open while they are being filled in.
    const item = event.target.closest?.('.dropdown-panel :is(button, a)');
    if (item) closeDropdown(item.closest('.dropdown'));
  });
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') openDropdowns().forEach((details) => closeDropdown(details, true));
  });
  window.addEventListener('resize', () => openDropdowns().forEach(placeDropdown));
  window.addEventListener('scroll', (event) => {
    if (event.target instanceof Element && event.target.closest('.dropdown-panel')) return;
    openDropdowns().forEach(scrolledDropdown);
  }, true);
  window.visualViewport?.addEventListener('resize', () => {
    viewportResizedAt = performance.now();
    openDropdowns().forEach(placeDropdown);
    liftToasts();
  });
  window.visualViewport?.addEventListener('scroll', () => {
    openDropdowns().forEach(scrolledDropdown);
    liftToasts();
  });

  // HTMX request feedback.
  // Poll guard: a background refresh (`every Ns` or `app:visible`) never
  // replaces a region the user is typing in, has unsent input in, or marked
  // [data-editing]; it simply tries again on its next tick. Opt out with
  // data-poll-guard="off". User-triggered and server-event refreshes are never skipped.
  const TEXT_FIELD = 'input:not([type="checkbox"], [type="radio"], [type="button"], [type="submit"], [type="hidden"]), textarea, select, [contenteditable]';
  const CHOICE = 'select, input[type="checkbox"], input[type="radio"]';
  const inSubmittedForm = (field) => Array.from(field.form?.elements || []).some((control) => control.type === 'submit');
  // A changed box or radio counts only in a form that is submitted later: one that saves itself on tap stays
  // "changed" until its region is rendered again, and must not hold that back.
  const awaitsSubmit = (box) => box.checked !== box.defaultChecked && inSubmittedForm(box);
  // A select or box whose choice htmx has sent is applied: it too stays "changed" until its region is rendered
  // again. Field -> the choice that was sent. One saved without htmx carries data-poll-guard="off" itself.
  const appliedChoices = new WeakMap();
  const sending = new WeakMap(); // xhr -> [[field, choice]]
  const choice = (field) => (field.tagName === 'SELECT'
    ? Array.from(field.selectedOptions, (option) => option.index).join() : String(field.checked));
  function sentChoices({ elt, requestConfig: { verb, triggeringEvent } }) {
    const form = elt.matches('form') ? elt : (verb !== 'get' && elt.type === 'submit' && elt.form);
    if (form) return Array.from(form.elements).filter((field) => field.matches(CHOICE));
    const field = [elt, triggeringEvent?.target].find((node) => node?.matches?.(CHOICE));
    // A field's own GET in a form that is submitted later only looks something up.
    if (!field || (verb === 'get' && inSubmittedForm(field))) return [];
    if (field.type !== 'radio' || !field.form) return [field];
    return Array.from(field.form.elements).filter((other) => other.type === 'radio' && other.name === field.name);
  }
  const settled = (field) => field.matches('[data-poll-guard="off"]') || appliedChoices.get(field) === choice(field);
  function isEditing(target) {
    if (!target?.querySelector) return false;
    const active = document.activeElement;
    if (active && target.contains(active) && active.matches(TEXT_FIELD)) return true;
    if (target.matches('[data-editing]') || target.querySelector('[data-editing]')) return true;
    if (Array.from(target.querySelectorAll('input[type="checkbox"], input[type="radio"]')).some((box) => awaitsSubmit(box) && !settled(box))) return true;
    return Array.from(target.querySelectorAll('input:not([type="checkbox"], [type="radio"], [type="button"], [type="submit"], [type="hidden"]), textarea, select'))
      .some((field) => (field.tagName === 'SELECT' ? selectChanged(field) && !settled(field)
        : field.value !== loadedValue(field) && !field.matches('[data-poll-guard="off"]')));
  }
  // A page's own refetch of the region `options.target` (htmx.ajax's context), and whether this request's answer
  // redrew it: what `write-queue.js` asks of `refresh` with `keepSent`. Held back, like a poll, while the user has
  // input in the region, with the same data-poll-guard="off". False also when the page has no such region: the page
  // that has it may be opened from an offline copy. One at a time: while one is out, htmx puts off a second.
  const REFETCH_TIMEOUT = 30000; // a connection that died silently must not hold up the next try
  let refetches = Promise.resolve();
  function refetch(url, options) {
    const run = refetches.then(() => refetchNow(url, options));
    refetches = run.catch(() => {});
    return run;
  }
  async function refetchNow(url, options) {
    const region = document.querySelector(options.target);
    if (!region) return false;
    const busy = () => !region.closest('[data-poll-guard="off"]') && isEditing(region);
    if (busy()) return false;
    // htmx would queue this behind the element's request, answer at once, and drop what the page had queued there.
    const source = typeof options.source === 'string' ? document.querySelector(options.source) : options.source;
    if (pending.has(source || document.body)) return false;
    const event = new Event('app:refetch');
    let redrawn = false;
    const limit = ({ detail }) => { if (detail.triggeringEvent === event) detail.timeout ||= REFETCH_TIMEOUT; };
    // Not swapped in: a redirected answer (a login page), and one that arrives after the user has begun typing.
    const judge = ({ detail }) => {
      if (detail.requestConfig?.triggeringEvent !== event) return;
      const moved = new URL(detail.xhr.responseURL).pathname !== new URL(url, document.baseURI).pathname;
      if (moved || busy()) detail.shouldSwap = false;
      redrawn = detail.shouldSwap && detail.xhr.status === 200;
    };
    document.addEventListener('htmx:configRequest', limit);
    document.addEventListener('htmx:beforeSwap', judge);
    try {
      await window.htmx.ajax('GET', url, { ...options, event });
    } catch {
      return false; // htmx.ajax rejects on a network error, and resolves on an error answer
    } finally {
      document.removeEventListener('htmx:configRequest', limit);
      document.removeEventListener('htmx:beforeSwap', judge);
    }
    return redrawn;
  }
  function isBackground(detail) {
    const config = detail.requestConfig || {};
    if (config.verb !== 'get') return false;
    const type = config.triggeringEvent?.type;
    if (type) return type === 'app:visible';
    return /\bevery\b/.test(detail.elt?.getAttribute?.('hx-trigger') || '');
  }
  // A request the user did not make: its failure is not news about anything they did. `app:refetch` marks a page's
  // own refetch after a change; unlike a poll it is not held back while the user types.
  const failsSilently = (detail) => isBackground(detail) || detail.requestConfig?.triggeringEvent?.type === 'app:refetch';
  document.addEventListener('htmx:beforeRequest', (event) => {
    if (event.defaultPrevented) return;
    const element = event.detail.elt;
    if (isBackground(event.detail) && !element.closest('[data-poll-guard="off"]') && isEditing(event.detail.target)) {
      event.preventDefault();
      return;
    }
    if (pending.has(element)) { event.preventDefault(); return; }
    pending.add(element);
    element.setAttribute('aria-busy', 'true');
    if (event.detail.xhr && event.detail.requestConfig && !isBackground(event.detail)) {
      sending.set(event.detail.xhr, sentChoices(event.detail).map((field) => [field, choice(field)]));
    }
  });
  // A response that itself raised an error toast (HX-Trigger notify with error) must not clear it.
  function raisedError(xhr) {
    try { return !!JSON.parse(xhr?.getResponseHeader('HX-Trigger') || '{}')?.notify?.error; } catch (err) { return false; }
  }
  document.addEventListener('htmx:afterRequest', (event) => {
    const element = event.detail.elt;
    pending.delete(element);
    element.removeAttribute('aria-busy');
    const { status } = event.detail.xhr || {};
    if (status >= 200 && status < 300) sending.get(event.detail.xhr)?.forEach(([field, sent]) => appliedChoices.set(field, sent));
    if (event.detail.failed) {
      // A server-rendered error partial (X-UI-Partial) is its own message; a
      // background poll that fails (offline, server restart) is silent and retries.
      if (event.detail.xhr?.getResponseHeader('X-UI-Partial') !== '1' && !failsSilently(event.detail)) {
        feedback(element, 'Could not complete that action. Please try again.', true);
      }
    } else if ((event.detail.xhr?.status || 200) < 400 && !raisedError(event.detail.xhr)) {
      // A 4xx the server opted in to (X-UI-Partial) is a refusal, not a success: it must not clear an error it just raised.
      clearError(element);
    }
  });
  document.addEventListener('htmx:sendError', (event) => {
    if (failsSilently(event.detail)) return;
    feedback(event.detail.elt, 'Connection lost. Please try again when you are online.', true);
  });
  // A server error partial that sets `X-UI-Partial: 1` is swapped into its
  // target even on 4xx; every other 4xx/5xx keeps htmx's default of no swap,
  // so plain-text and JSON error bodies never replace live content.
  document.addEventListener('htmx:beforeSwap', (event) => {
    const xhr = event.detail.xhr;
    if (xhr && xhr.status >= 400 && xhr.getResponseHeader('X-UI-Partial') === '1') {
      event.detail.shouldSwap = true;
      event.detail.isError = false;
    }
  });
  // A swap replaces a whole region. Before it, record what the user is looking
  // at; after it, put things back so nothing jumps:
  //  - open <details id> stay open, and a filter panel the user closed stays closed;
  //  - scroll anchor: the triggering element's closest [id] (or, if that goes
  //    away, its neighbours' ids) keeps its viewport position; a deletion
  //    anchors on what sits above the removed element, so the page stays still
  //    and the next card closes up into the gap under the pointer;
  //  - focus goes back to the same control (by id, else by data-focus-key or name inside
  //    the id'd element that held it). If the control is gone or can no longer take focus,
  //    that element (its row) takes it, or the neighbouring row if the row went too. A control with no id'd
  //    element around it hands on to the first link/button of the triggering element or its
  //    neighbours. Else the swap target.
  const FOCUSABLE = 'a[href], button:not(:disabled), summary, [tabindex]:not([tabindex="-1"])';
  const CONTROL = 'a[href], button, input, select, textarea, summary';
  const snapshots = new WeakMap();
  function neighbourIds(element, limit = 2) {
    const ids = [];
    for (const step of ['nextElementSibling', 'previousElementSibling']) {
      let count = 0;
      for (let node = element[step]; node && count < limit; node = node[step]) {
        if (node.id) { ids.push(node.id); count += 1; }
      }
    }
    return ids;
  }
  // Ids to anchor on (and to find focus in), best first: the triggering element
  // and its id'd ancestors up to the swap target, then the neighbours of each
  // (a removed card's next card takes the focus; deletions anchor the scroll
  // with deletionAnchorIds instead).
  function anchorIds(detail) {
    const target = detail.target;
    const chain = [];
    for (let node = detail.requestConfig?.elt || detail.elt; node && node !== document.body; node = node.parentElement) {
      if (node.id) chain.push(node);
      if (node === target) break;
    }
    if (target.id && !chain.includes(target)) chain.push(target);
    const ids = chain.map((node) => node.id);
    chain.forEach((node) => neighbourIds(node).forEach((id) => ids.push(id)));
    return Array.from(new Set(ids));
  }
  // A removed element (hx-swap="delete", or an HX-Reswap: delete answer).
  function isDeletion(detail) {
    const elt = detail.requestConfig?.elt || detail.elt;
    const swap = detail.xhr?.getResponseHeader('HX-Reswap') || elt?.closest?.('[hx-swap]')?.getAttribute('hx-swap') || '';
    return swap.trim().startsWith('delete');
  }
  // What stays put when the target goes: its earlier id'd siblings, then its
  // id'd ancestors (a container's top does not move when a child is removed).
  function deletionAnchorIds(target) {
    const ids = [];
    let count = 0;
    for (let node = target.previousElementSibling; node && count < 2; node = node.previousElementSibling) {
      if (node.id) { ids.push(node.id); count += 1; }
    }
    for (let node = target.parentElement; node && node !== document.body; node = node.parentElement) {
      if (node.id) ids.push(node.id);
    }
    return ids;
  }
  // The id'd elements around the focused control, innermost first, each with its neighbours'
  // ids: after a swap they say which row, if any, was removed. A row that was itself left
  // focused counts as the innermost.
  function focusChain(element) {
    const chain = [];
    const isRow = element.getAttribute('tabindex') === '-1' && !element.matches(CONTROL);
    let node = (isRow ? element : element.parentElement)?.closest('[id]');
    for (; node && node !== document.body; node = node.parentElement?.closest('[id]')) {
      chain.push({ id: node.id, neighbours: neighbourIds(node, Infinity) });
    }
    return chain;
  }
  // A menu's button often has neither id nor key; its label finds it, where the id'd element around it
  // holds only one so labelled.
  const MENU_BUTTON = '.dropdown > summary';
  const menuLabel = (summary) => summary.getAttribute('aria-label') || summary.textContent.trim();
  function soleMenu(scopeId, label) {
    const menus = document.getElementById(scopeId)?.querySelectorAll(MENU_BUTTON) || [];
    const hits = Array.from(menus).filter((summary) => menuLabel(summary) === label);
    return hits.length === 1 ? hits[0] : null;
  }
  function snapshot(detail) {
    const target = detail.target;
    if (!target?.querySelectorAll || target === document.body || detail.requestConfig?.boosted) return null;
    const ids = anchorIds(detail);
    const anchors = isDeletion(detail) ? deletionAnchorIds(target) : ids;
    const tops = {};
    // A hidden (display:none) element has no position, so it cannot be an anchor.
    anchors.forEach((id) => {
      const el = document.getElementById(id);
      if (el && el.getClientRects().length) tops[id] = el.getBoundingClientRect().top;
    });
    const active = document.activeElement;
    let focus = null;
    if (active && active !== document.body && target.contains(active)) {
      const chain = focusChain(active);
      const label = active.matches(MENU_BUTTON) ? menuLabel(active) : '';
      focus = {
        element: active, id: active.id, key: active.dataset?.focusKey || '', name: active.getAttribute('name') || '',
        value: active.getAttribute('value') || '', chain,
        menu: label && soleMenu(chain[0]?.id, label) ? label : '',
        choice: active.matches('button, input[type="button"], input[type="submit"], input[type="checkbox"], input[type="radio"]'),
        start: active.selectionStart ?? null, end: active.selectionEnd ?? null,
      };
    }
    return {
      ids, anchors, tops, focus, targetId: target.id,
      open: Array.from(target.querySelectorAll('details[id][open]'), (details) => details.id),
      // Only filter panels: elsewhere a swap may open a section to show what it brought.
      shut: Array.from(target.querySelectorAll('.filter-disclosure[id][data-shut]:not([open])'), (details) => details.id),
    };
  }
  function findFocus(info) {
    const { id, key, name, value, choice, chain, menu } = info;
    if (id && document.getElementById(id)) return document.getElementById(id);
    // A key or name is often shared by every row, so it only counts inside the element that held the control.
    const scope = chain.length ? document.getElementById(chain[0].id) : document;
    if (!scope) return null;
    if (key) { const hit = scope.querySelector(`[data-focus-key="${CSS.escape(key)}"]`); if (hit) return hit; }
    if (name) {
      const named = `[name="${CSS.escape(name)}"]`;
      const withValue = value ? scope.querySelector(`${named}[value="${CSS.escape(value)}"]`) : null;
      // A button's or box's value is what it does: under another value it is another action.
      return withValue || (choice && value ? null : scope.querySelector(named));
    }
    return menu ? soleMenu(chain[0].id, menu) : null;
  }
  const onScreen = (node) => node.getClientRects().length && getComputedStyle(node).visibility === 'visible'
    && !node.closest('[inert]');
  // Where focus goes when the control is gone, never to a control, so a following Enter acts on
  // nothing: the element that held it (its row), if that stayed. Else the outermost missing element
  // around it is what was removed (the row, not a wrapper inside it): the row after it takes the
  // focus, else the one before, else what held it.
  function rowFor(chain) {
    const byId = (id) => document.getElementById(id);
    const canTake = (node) => node && !node.matches(CONTROL) && onScreen(node);
    let kept = chain.findIndex((link) => byId(link.id));
    if (kept === -1) kept = chain.length;
    // In a row that stayed, an emptied wrapper would show no focus ring: what holds it takes the focus.
    const holds = (node) => canTake(node) && (kept || node.getBoundingClientRect().height);
    return chain[kept - 1]?.neighbours.map(byId).find(canTake)
      || chain.slice(kept).map((link) => byId(link.id)).find(holds) || null;
  }
  function firstControl(ids) {
    for (const id of ids) {
      const card = document.getElementById(id);
      const control = card && (card.matches(FOCUSABLE) ? card : card.querySelector(FOCUSABLE));
      if (control) return control;
    }
    return null;
  }
  // Focuses `node` and says whether it took it.
  function giveFocus(node) {
    // A row or region, also one rendered again since it was focused: focusable by script, not a Tab stop.
    if (node.tabIndex < 0 && !node.isContentEditable && !node.hasAttribute('tabindex')) node.tabIndex = -1;
    node.focus({ preventScroll: true });
    return document.activeElement === node;
  }
  // htmx keeps the old class and style on a same-id replacement until it settles, so it may only now be hidden.
  const settling = new WeakMap();
  document.addEventListener('htmx:afterSettle', (event) => {
    const recheck = event.detail?.xhr && settling.get(event.detail.xhr);
    if (!recheck) return;
    settling.delete(event.detail.xhr);
    recheck();
  });
  function restore(info, target, xhr) {
    info.open.forEach((id) => { const details = document.getElementById(id); if (details) details.open = true; });
    info.shut.forEach((id) => { const details = document.getElementById(id); if (details) details.open = false; });
    // Scroll: the first anchor that still exists goes back to where it was.
    const anchorId = info.anchors.find((id) => info.tops[id] !== undefined && document.getElementById(id)?.getClientRects().length);
    if (anchorId) {
      const delta = document.getElementById(anchorId).getBoundingClientRect().top - info.tops[anchorId];
      if (Math.abs(delta) > 1) window.scrollBy(0, delta);
    }
    // Focus.
    const focus = info.focus;
    if (!focus || focus.element.isConnected) return;
    const moveOn = () => {
      const next = (focus.chain.length ? rowFor(focus.chain) : firstControl(info.ids))
        || (info.targetId && document.getElementById(info.targetId)) || (target?.isConnected ? target : null);
      if (next) giveFocus(next);
    };
    // A replacement that is disabled, hidden or in a closed menu takes no focus: the control counts as gone.
    const same = findFocus(focus);
    if (!same || !giveFocus(same)) return moveOn();
    if (focus.start !== null && same.setSelectionRange) {
      try { same.setSelectionRange(focus.start, focus.end); } catch (err) { /* not a text field */ }
    }
    if (same.id) {
      settling.set(xhr, () => {
        if ((document.activeElement === same || document.activeElement === document.body) && !onScreen(same)) moveOn();
      });
    }
  }
  // The same rule for a change that is not an htmx swap: when `change` takes away the control that has the focus,
  // its row takes it, or the neighbouring row. Focus that did not fall stays where it is.
  function keepFocus(change) {
    const active = document.activeElement;
    const chain = active && active !== document.body ? focusChain(active) : [];
    change();
    if (!chain.length || (active.isConnected && onScreen(active))) return;
    if (document.activeElement !== active && document.activeElement !== document.body) return;
    const next = rowFor(chain);
    if (next) giveFocus(next);
  }
  // htmx fires afterSwap on the elements it inserted, which bubbles to the
  // document, but for hx-swap="delete" only on the removed (detached) target.
  // Listening in both places covers every swap style; the first one wins.
  function finishSwap(event) {
    const xhr = event.detail?.xhr;
    const saved = xhr && snapshots.get(xhr);
    if (!saved) return;
    snapshots.delete(xhr);
    restore(saved.info, saved.target, xhr);
  }
  document.addEventListener('htmx:beforeSwap', (event) => {
    const detail = event.detail;
    if (!detail.shouldSwap || !detail.xhr) return;
    const info = snapshot(detail);
    if (!info) return;
    snapshots.set(detail.xhr, { info, target: detail.target });
    detail.target.addEventListener('htmx:afterSwap', finishSwap, { once: true });
  });
  document.addEventListener('htmx:afterSwap', finishSwap);
  // An empty outerHTML response (a card removed) inserts nothing, so there is no
  // afterSwap element to listen for; htmx still reports afterRequest on a connected ancestor.
  document.addEventListener('htmx:afterRequest', finishSwap);
  // `HX-Trigger: {"notify": "Saved"}` shows a confirmation; an object
  // `{"notify": {"value": "Approved", "undo": "/path"}}` adds an Undo button
  // and `"error": true` makes it an error.
  document.addEventListener('notify', (event) => {
    const detail = event.detail;
    const message = typeof detail === 'string' ? detail : detail?.value;
    if (!message) return;
    if (detail?.undo || detail?.error) notify(String(message), { undo: detail.undo || '', error: !!detail.error });
    else feedback(event.target, String(message));
  });

  // Reopening an installed app shows the page it last had, however old. A page hidden
  // for RESUME_RELOAD_MS reloads on return, unless the browser is offline, the page did not load
  // as a 200 (a reload would resubmit a POST or replay an error), an element carries
  // `data-no-resume-reload`, or a form field differs from its loaded value.
  const RESUME_RELOAD_MS = 10 * 60 * 1000;
  let hiddenAt = null;
  function noteHidden() {
    if (hiddenAt === null) hiddenAt = Date.now();
  }
  function selectChanged(select) {
    const options = Array.from(select.options);
    if (select.multiple || select.size > 1) return options.some((o) => o.selected !== o.defaultSelected);
    // What the browser picks on load: the last preset option, else the first one that is not disabled.
    const initial = options.filter((o) => o.defaultSelected).pop() || options.find((o) => !o.matches(':disabled'));
    return !!initial && select.selectedIndex !== initial.index;
  }
  // What the browser makes of the default: a range or color input without one still has a value.
  function loadedValue(field) {
    const copy = field.cloneNode();
    copy.value = field.defaultValue;
    return copy.value;
  }
  function unsavedInput() {
    for (const field of document.querySelectorAll('input, textarea, select')) {
      if (field.tagName === 'SELECT') {
        if (selectChanged(field)) return true;
      } else if (field.type === 'checkbox' || field.type === 'radio') {
        if (field.checked !== field.defaultChecked) return true;
      } else if (field.type === 'file') {
        if (field.files && field.files.length) return true;
      } else if (!['hidden', 'submit', 'button', 'reset', 'image'].includes(field.type)) {
        if (field.value !== loadedValue(field)) return true;
      }
    }
    return false;
  }
  window.ui = Object.assign(window.ui || {}, { unsavedInput, refetch, keepFocus });
  function loadedOk() {
    const entry = performance.getEntriesByType?.('navigation')?.[0];
    return !entry || !entry.responseStatus || entry.responseStatus === 200;
  }
  function reloadIfStale() {
    const away = hiddenAt === null ? 0 : Date.now() - hiddenAt;
    hiddenAt = null;
    if (away < RESUME_RELOAD_MS || navigator.onLine === false || !loadedOk()) return false;
    if (document.querySelector('[data-no-resume-reload]') || unsavedInput()) return false;
    location.reload();
    return true;
  }

  // Pages that refresh a region when the tab becomes visible again listen for
  // `app:visible from:body` in their hx-trigger.
  function announceVisible() {
    if (document.visibilityState !== 'visible') {
      noteHidden();
      return;
    }
    if (reloadIfStale()) return;
    document.body.dispatchEvent(new CustomEvent('app:visible'));
  }
  document.addEventListener('visibilitychange', announceVisible);
  window.addEventListener('pagehide', noteHidden);
  window.addEventListener('pageshow', (event) => { if (event.persisted) announceVisible(); });
})();
