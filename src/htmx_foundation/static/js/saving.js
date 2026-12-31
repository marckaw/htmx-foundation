// Saving what the user typed or tapped when the connection is poor: retry for `limits.total` from the press, then say
// "Not saved". Typed text is kept on the device until it is saved, refused or discarded, and a page that opens within
// that time goes on with it. Nothing is sent in the background, and after the retry nothing without a press. README
// "Saving". ui.js's connection check shares the limits and the retry loop.
(function () {
  "use strict";

  const limits = { attempt: 5000, pause: 1000, total: 30000, notice: 1000, store: 2000 }; // ms
  const REASONS = {
    offline: "no connection", server: "the server has a problem", login: "you're logged out",
    closed: "the app closed before the server answered", was_out: "you were logged out",
    unseen: "the server refused it", // on a page that doesn't show the entry
  };
  const COME_BACK = "Log in, then come back here and try again."; // under a "Log in" that opened a new tab
  // A form with this attribute sends no press while it has an unsaved entry: on a "log now" form that press would
  // only send the old one again, and the new one would never be recorded.
  const REFUSE = "data-save-refuse-unsaved";
  const REFUSED = "Not logged: try again or discard the unsaved one first.";
  const UNREAD = "Not logged: this device didn't answer in time. Press again.";
  const jobs = new Map(); // key -> job being sent, or not saved, on this page
  const failedTaps = new Map(); // key -> tap that went back
  const registered = new WeakSet(); // forms
  // Keys under which the device was read and held nothing, and no entry that isn't in `jobs` has been seen since: a
  // press on a REFUSE form then needs no read, and goes out within its submit event, as on any form.
  const bare = new Set();
  const forms = new Map(); // key -> {options, before: its fields as registered} of the form last registered for it
  const waiters = []; // idle()
  let tapToast = null;
  let sends = 0; // numbers the jobs: a toast names the first one tapped, not the first one to fail
  let stale = false; // the page may differ from the server: an answer was lost, or an entry was discarded

  // "Log in" opens a new tab, so the page, its text and its Try again stay. The login ends there on a page without a
  // form, served beside this script: a second copy of the page could send an older value over a newer one, or one write
  // twice.
  const script = new URL(document.currentScript.src);
  const loggedIn = new URL(`../logged-in.html${script.search}`, script);
  const loginUrl = `/login?next=${encodeURIComponent(loggedIn.pathname + loggedIn.search)}`;
  const login = { label: "Log in", href: loginUrl, target: "_blank", keep: true,
    onClick: () => window.open(loginUrl, "_blank", "noopener") };
  const comeBack = (reason) => (reason === "login" ? ` ${COME_BACK}` : "");

  // ---- the retry loop ----

  function nextOf(ms, type, target = window) {
    return new Promise((resolve) => {
      const done = () => { clearTimeout(timer); target.removeEventListener(type, done); resolve(); };
      const timer = setTimeout(done, ms);
      target.addEventListener(type, done);
    });
  }

  // `work(signal)`, cut off after `ms`.
  async function timed(work, ms = limits.attempt) {
    const cut = new AbortController();
    const timer = setTimeout(() => cut.abort(), ms);
    try { return await work(cut.signal); } finally { clearTimeout(timer); }
  }

  // Runs `attempt()` until it gives a final answer or the time is up. It resolves to {kind}; "offline" (also a
  // throw, as at the attempt's time limit) and "server" are tried again. While the page is hidden no attempt starts.
  // Only `eager`'s first one does: sent as the page is hidden, or hidden while the entry went to disk.
  async function retry(attempt, { since = Date.now(), eager = false, stop = () => false } = {}) {
    let last = { kind: "offline" };
    for (let first = eager; !stop(); first = false) {
      while (!first && document.hidden && Date.now() - since < limits.total) {
        await nextOf(since + limits.total - Date.now(), "visibilitychange", document);
      }
      if (stop() || Date.now() - since >= limits.total) break;
      try { last = await attempt(); } catch { last = { kind: "offline" }; }
      if (last.kind !== "offline" && last.kind !== "server") break;
      if (Date.now() + limits.pause - since > limits.total) break;
      await nextOf(limits.pause, "online");
    }
    return last;
  }

  // A refused write, the login page in place of an answer, or `/healthz` saying so (responses.LOGGED_OUT_HEADER).
  const loggedOut = (response) => response.status === 401 || response.headers.has("X-Logged-Out")
    || (response.redirected && new URL(response.url).pathname === "/login");

  async function post(job, signal) {
    const response = await fetch(job.url, {
      method: "POST", signal, keepalive: job.keepalive,
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ ...job.body, client_id: job.id }),
    });
    const { status } = response;
    if (loggedOut(response)) return { kind: "login" };
    if (status === 408) return { kind: "offline" };
    if (status === 429 || status >= 500 || response.redirected) return { kind: "server" };
    // A body that stops half way is a lost connection; one that is not JSON is an answer.
    const answer = await response.json().catch((error) => { if (error instanceof SyntaxError) return null; throw error; });
    if (response.ok && answer?.ok === true) return { kind: "saved", answer };
    if (status < 400) return { kind: "server" };
    const detail = typeof answer?.detail === "string" ? answer.detail : "";
    return { kind: "refused", error: answer?.error || detail || "The server refused it." };
  }

  // For ui.js's connection check: resolves to {kind: "ok"} once the server answers, or to {kind: "login"} where the
  // answer says the user is logged out.
  function reach(onSlow) {
    const timer = setTimeout(onSlow, limits.notice);
    return retry(() => timed(async (signal) => {
      const response = await fetch("/healthz", { cache: "no-store", signal });
      if (loggedOut(response)) return { kind: "login" };
      return { kind: response.ok ? "ok" : "server" };
    })).finally(() => clearTimeout(timer));
  }

  // ---- what the device remembers ----

  // An entry goes to two places. First to localStorage, one slot per key: it holds what was written there also when the
  // page is gone the next moment, but reaches the disk late, and a force-stop of the browser lost entries 30 s old.
  // Then to IndexedDB ("strict": on disk when the transaction completes), which drops a transaction whose page goes
  // away before the browser has worked it off. Once it is there the slot is cleared. So a slot is always
  // the newest entry under its key.
  // One record per entry, under [key, id], so that writing one and removing one need no read first.
  const STORE = "entries";
  const under = (key) => IDBKeyRange.bound([key], [key, []]); // every id
  const gone = new Set(); // ids settled here or in another tab: a read that began before the removal still has them
  let opening = null;
  let channel = null; // tells the other tabs: {key, id, outcome} settled, {key, by} replaced by that id, {key} dropped

  // A failed open is not cached, nor is a connection the browser closed.
  function open() {
    if (!opening) {
      opening = new Promise((resolve, reject) => {
        const request = indexedDB.open("saving", 1);
        request.onupgradeneeded = () => request.result.createObjectStore(STORE, { keyPath: ["key", "id"] });
        request.onsuccess = () => {
          const db = request.result;
          db.onversionchange = () => { db.close(); opening = null; };
          db.onclose = () => { opening = null; };
          resolve(db);
        };
        request.onerror = () => reject(request.error);
      });
      opening.catch(() => { opening = null; });
    }
    return opening;
  }
  // Resolves with the result of the request `work(store)` returns, once the transaction is complete.
  async function transact(mode, work) {
    const db = await open();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(STORE, mode, { durability: "strict" });
      tx.onerror = tx.onabort = () => reject(tx.error);
      const request = work(tx.objectStore(STORE));
      tx.oncomplete = () => resolve(request?.result);
    });
  }
  // Waits for the device, but not for ever: a store that does not open must not hold up a send.
  const within = (work) => Promise.race([work, new Promise((resolve) => { setTimeout(resolve, limits.store); })]);

  let reading = null; // while the page learns what the device holds, a press waits
  function holdPresses(work) {
    // An app's callback that throws in `work` is reported, and must not hold up every press after it.
    const mine = Promise.all([reading, within(work).catch(reportError)])
      .then(() => { if (reading === mine) reading = null; });
    reading = mine;
  }

  // As JSON has it: what is sent is what is kept.
  const entryOf = ({ key, id, url, body, fields, label, page, reason, adds, since }) =>
    JSON.parse(JSON.stringify({ key, id, url, body, fields, label, page, reason, adds, since }));
  // Its time is not up, and no page has given up on it.
  const live = ({ reason, since }) => !reason && Date.now() >= since && Date.now() - since < limits.total;

  // The slots. A browser that refuses localStorage, or has no room there, leaves only IndexedDB.
  const SLOT = "saving:entry:";
  function slot(key) {
    try { return JSON.parse(localStorage.getItem(SLOT + key)); } catch { return null; }
  }
  function clearSlot(key) {
    try { localStorage.removeItem(SLOT + key); } catch { /* refused: nothing was written either */ }
  }
  function fillSlot(entry) {
    try { localStorage.setItem(SLOT + entry.key, JSON.stringify(entry)); } catch { clearSlot(entry.key); }
  }
  function slots() {
    try {
      return Object.keys(localStorage).filter((name) => name.startsWith(SLOT))
        .map((name) => slot(name.slice(SLOT.length))).filter(Boolean);
    } catch { return []; }
  }
  const sameEntry = (a, b) => a?.id === b.id && a.since === b.since;
  const inSlot = (entry) => sameEntry(slot(entry.key), entry);

  // The entries under `prefix`. Where IndexedDB can't be read: those in the slots, or null if the caller must be `sure`.
  async function stored(prefix = "", sure = false) {
    const entries = new Map();
    try {
      for (const entry of await transact("readonly", (store) => store.getAll())) entries.set(entry.key, entry);
    } catch { if (sure) return null; }
    for (const entry of slots()) entries.set(entry.key, entry);
    const found = [...entries.values()].filter((entry) => entry.key.startsWith(prefix) && !gone.has(entry.id));
    for (const { key } of found) if (!jobs.has(key)) bare.delete(key); // one that no job here holds
    return found;
  }
  // Takes everything under `key` off the device.
  const wipe = (key) => transact("readwrite", (store) => {
    store.delete(under(key));
    store.transaction.commit();
  });
  function drop(key) {
    clearSlot(key);
    wipe(key).then(() => channel?.postMessage({ key }), () => {});
  }
  // `entry` on the disk, in place of anything else under its key; its slot is then free. `moving` another page's
  // entry: not one that has left its slot meanwhile, as when that page is still there and has saved it.
  const save = (entry, moving = false) => transact("readwrite", (store) => {
    if (moving && !inSlot(entry)) return;
    store.delete(under(entry.key));
    store.put(entry);
    store.transaction.commit();
  }).then(() => { if (inSlot(entry)) clearSlot(entry.key); });
  // Keeps `job` in place of anything else under its key. Where IndexedDB can't (full), its slot keeps it; where that
  // can't either, the send goes ahead and the text stays on the page. An older value is not left standing for it.
  function write(job) {
    const entry = entryOf(job);
    fillSlot(entry);
    return within(save(entry).then(() => { job.kept = true; }, () => {
      const newer = jobs.get(job.key);
      const older = job.kept || (newer && newer !== job) ? null : wipe(job.key).catch(() => {});
      job.kept ||= inSlot(entry);
      return older;
    }).then(() => { if (job.kept) channel?.postMessage({ key: job.key, by: job.id }); }));
  }
  // Adds why it was not saved, unless the entry has gone meanwhile or was sent again from another tab.
  function writeReason(job) {
    if (inSlot(job)) fillSlot({ ...slot(job.key), reason: job.reason });
    return within(transact("readwrite", (store) => {
      const held = store.get([job.key, job.id]);
      held.onsuccess = () => { if (sameEntry(held.result, job)) store.put({ ...held.result, reason: job.reason }); };
    }).catch(() => {}).then(() => { if (job.kept) channel?.postMessage({ key: job.key, by: job.id }); }));
  }
  // Only this entry: a newer one under the key stays.
  function forget(job, outcome) {
    gone.add(job.id);
    if (slot(job.key)?.id === job.id) clearSlot(job.key);
    channel?.postMessage({ key: job.key, id: job.id, outcome });
    return within(transact("readwrite", (store) => {
      store.delete([job.key, job.id]);
      store.transaction.commit();
    }).catch(() => {}));
  }

  // ---- form fields ----

  const controls = (form) => Array.from(form.elements)
    .filter((field) => field.name && !/^(submit|button|reset|image|file|password|hidden)$/.test(field.type));
  const isBox = (field) => field.type === "checkbox" || field.type === "radio";
  function valueOf(field) {
    if (isBox(field)) return field.checked;
    return field.multiple && field.options ? Array.from(field.selectedOptions, (o) => o.value) : field.value;
  }
  const readFields = (form) => controls(form).map((field) => [field.name, valueOf(field)]);
  // Each control of `form` that `fields` names, with the value recorded for it.
  function pairs(form, fields) {
    const left = [...(fields || [])];
    return controls(form).flatMap((field) => {
      const at = left.findIndex(([name]) => name === field.name);
      return at < 0 ? [] : [[field, left.splice(at, 1)[0][1]]];
    });
  }
  function setValue(field, value) {
    if (isBox(field)) field.checked = value;
    else if (field.multiple && field.options) for (const o of field.options) o.selected = value.includes(o.value);
    else field.value = value;
  }
  // Fields still holding what was sent go back to the loaded value (`reset`: an added row, a discarded entry) or
  // take what was sent as the loaded one (a saved value).
  function settleFields(job, reset = job.adds) {
    const form = job.options.form;
    if (!form || job.apart) return;
    for (const [field, sent] of pairs(form, job.fields)) {
      if (JSON.stringify(valueOf(field)) !== JSON.stringify(sent)) continue;
      if (field.options) {
        for (const o of field.options) if (reset) o.selected = o.defaultSelected; else o.defaultSelected = o.selected;
        if (reset && !field.multiple && field.selectedIndex < 0) field.selectedIndex = 0;
      } else if (isBox(field)) {
        if (reset) field.checked = field.defaultChecked; else field.defaultChecked = field.checked;
      } else if (reset) field.value = field.defaultValue;
      else field.defaultValue = field.value;
    }
  }
  // An entry that adds a row stays as sent from "Connecting..." on, so the same id keeps meaning the same row.
  function lock(job, on) {
    for (const field of job.options.form?.elements || []) {
      if (field.type === "submit" || field.type === "hidden" || field.tagName === "FIELDSET") continue;
      if (job.options.notice?.contains(field)) continue;
      const typed = "readOnly" in field && !/^(checkbox|radio|range|color|file|button)$/.test(field.type);
      const property = typed ? "readOnly" : "disabled";
      if (on && !field[property]) { field[property] = true; field.dataset.saveLocked = property; }
      else if (!on && field.dataset.saveLocked) { field[field.dataset.saveLocked] = false; delete field.dataset.saveLocked; }
    }
  }

  // While a job of `form` is unsettled, the browser must not note its text for Back: the page may be gone when the
  // entry is saved, and the text would stand there to be sent a second time. The device has it.
  function unnoted(form, on) {
    if (!form || on === "saveAutocomplete" in form.dataset) return;
    if (on) {
      form.dataset.saveAutocomplete = form.getAttribute("autocomplete") ?? "";
      form.setAttribute("autocomplete", "off");
    } else {
      if (form.dataset.saveAutocomplete) form.setAttribute("autocomplete", form.dataset.saveAutocomplete);
      else form.removeAttribute("autocomplete");
      delete form.dataset.saveAutocomplete;
    }
  }

  // ---- what the user sees ----

  function fill(notice, text, actions = []) {
    const words = document.createElement("span");
    words.textContent = text;
    notice.replaceChildren(words, ...actions.map(({ label, href, target, onClick }) => {
      const control = document.createElement(href ? "a" : "button");
      control.textContent = label;
      if (href) {
        control.href = href;
        if (target) Object.assign(control, { target, rel: "noopener" });
      } else {
        control.type = "button";
        control.className = "secondary compact";
        control.addEventListener("click", onClick);
      }
      return control;
    }));
    notice.classList.add("save-notice");
    notice.setAttribute("role", "status");
    notice.hidden = !text;
  }

  // In the entry's own place (`notice`), else in a toast without a close button: closing it would hide an entry
  // that is still unsaved. `last`: a sentence that ends the message, also after the entry's name.
  function show(job, text, actions = [], last = "") {
    if (job.toast) window.ui.dismiss(job.toast);
    job.toast = null;
    const ended = (words) => (last ? words.replace(/\.?$/, ".") + last : words);
    if (job.options.notice) fill(job.options.notice, ended(text), actions);
    else if (text) {
      job.toast = window.ui.notify(ended(actions.length ? `${text} ${job.label}` : text),
        { error: actions.length > 0, sticky: true, close: false, actions });
    }
  }

  // `refused`: a press was just turned down, on a form that has REFUSE.
  function render(job, refused = false) {
    if (job.tap) return;
    if (job.loose) return line();
    const failed = job.state === "failed";
    lock(job, job.adds && !job.apart && jobs.get(job.key) === job && (failed || job.slow));
    if (!failed) return show(job, job.slow ? "Connecting..." : "");
    const actions = [
      { label: "Try again", onClick: () => again(job) },
      { label: "Discard", onClick: () => discard(job) },
    ];
    const what = job.apart && job.adds ? ` ${job.label}` : ""; // the form shows something else
    show(job, `${refused ? REFUSED : `Not saved: ${REASONS[job.reason]}.`}${what}`,
      job.reason === "login" ? [login, ...actions] : actions, comeBack(job.reason));
  }

  function renderTaps() {
    if (tapToast) window.ui.dismiss(tapToast);
    tapToast = null;
    const taps = [...failedTaps.values()].sort((a, b) => a.order - b.order);
    if (!taps.length) return;
    const reason = taps.at(-1).reason;
    const more = taps.length > 1 ? ` and ${taps.length - 1} more` : "";
    const resend = () => {
      tapToast = null;
      failedTaps.clear();
      taps.forEach((job) => start(job));
    };
    const actions = [{ label: "Try again", onClick: resend }];
    tapToast = window.ui.notify(`Not saved: ${REASONS[reason]}. ${taps[0].label}${more} went back.${comeBack(reason)}`,
      { error: true, sticky: true, actions: reason === "login" ? [login, ...actions] : actions });
    tapToast.dataset.noResumeReload = ""; // a tap is not remembered: ui.js's resume reload would lose it
    tapToast.querySelector("[data-toast-close]")?.addEventListener("click", () => {
      failedTaps.clear();
      tapToast = null;
    });
  }

  // The keys under which some tab has an attempt out.
  async function underWay() {
    try { return new Set((await navigator.locks.query()).held.map(({ name }) => name)); } catch { return new Set(); }
  }

  // The shell's line for entries whose own page is not this one. One still being sent, here or in another tab, shows
  // once that has failed, or once its time is up and the tab gone.
  let lineAgain = null;
  async function line() {
    const status = document.getElementById("save-status");
    // Not on the login's own page: its "Open" would lead the tab that "Log in" opened to the copy it must not have.
    if (!status || location.pathname === "/login") return;
    const busy = await underWay();
    const all = (await stored()).filter(({ key }) => !jobs.has(key));
    const pending = all.filter((entry) => live(entry) || busy.has(LOCK + entry.key));
    const others = all.filter((entry) => !pending.includes(entry));
    clearTimeout(lineAgain);
    if (pending.length) {
      const left = pending.map(({ since }) => Math.max(0, since + limits.total - Date.now()));
      lineAgain = setTimeout(line, Math.min(...left) + limits.notice);
    }
    if (!others.length) return fill(status, [...jobs.values()].some((job) => job.loose && job.slow) ? "Connecting..." : "");
    const more = others.length > 1 ? ` and ${others.length - 1} more` : "";
    fill(status, `Not saved: ${others[0].label}${more}.`, [{ label: "Open", href: others[0].page, target: "_blank" }]);
  }

  // ---- jobs ----

  function settle() {
    const all = [...jobs.values()];
    if (all.some((job) => job.state === "sending")) return;
    const ok = !failedTaps.size && !all.some((job) => job.state === "failed");
    waiters.splice(0).forEach((resolve) => resolve(ok));
  }
  function catchUp() {
    if (!stale || !window.saving.refresh) return;
    stale = false;
    window.saving.refresh();
  }
  // Takes the job off the page: its message and its lock go.
  function release(job) {
    if (jobs.get(job.key) === job) jobs.delete(job.key);
    lock(job, false);
    if (!jobs.has(job.key)) unnoted(job.options.form, false);
    if (!job.tap) show(job, "");
    line();
  }

  function discard(job) {
    if (!window.confirm("Discard?")) return render(job);
    job.dead = true;
    stale = true;
    forget(job, "discarded");
    settleFields(job, true);
    release(job);
    job.options.discarded?.(job.body);
    settle();
  }

  async function again(job) {
    if (reading) await reading;
    if (job.dead || job.state !== "failed") return job.done;
    // A set value is sent as the fields hold it now; an added row as it was first pressed. A later try retries as any
    // send does, also where the first was sent as the page was hidden.
    return job.adds ? start(job) : send({ ...job.options, keepalive: false });
  }

  // Sends `job`, first or again, always under its one id.
  function start(job) {
    jobs.set(job.key, job);
    if (job.state === "failed") job.keepalive = false; // only the send of a page being hidden
    // Sent again, it keeps saying "Connecting..." and stays locked from the start.
    Object.assign(job, { slow: job.state === "failed", state: "sending", reason: null, since: Date.now(), dead: false, answered: false });
    const written = job.tap ? null : write(job);
    unnoted(job.options.form, !job.apart);
    const eager = job.keepalive || !document.hidden;
    render(job);
    line();
    if (job.tap) job.options.paint(job.options.to);
    job.done = run(job, written, eager);
    return job.done;
  }

  const LOCK = "saving:";
  // Runs `work` while no other tab sends under `key`. A browser that refuses locks (storage blocked) sends without.
  async function alone(key, signal, work) {
    let begun = false;
    try {
      return await navigator.locks.request(LOCK + key, { signal }, () => { begun = true; return work(); });
    } catch (error) {
      if (begun || signal.aborted) throw error;
      return work();
    }
  }

  // Off the device before the next in line for the lock looks there: it must not send again what is settled.
  // Refused where only the shell's line knows of it, an entry stays: no field here holds the text.
  async function attempt(job, signal) {
    const result = await post(job, signal);
    if (result.kind === "refused" && job.loose) return { ...result, kind: "unseen" };
    if (!job.dead && (result.kind === "saved" || result.kind === "refused")) {
      job.answered = true;
      await forget(job, result.kind);
    }
    return result;
  }

  async function run(job, written, eager) {
    const slow = setTimeout(() => { if (!job.dead) { job.slow = true; render(job); } }, limits.notice);
    // On disk before the first attempt. A page being hidden may not live that long: its attempt goes out alongside,
    // and doesn't wait for another tab's either.
    if (!job.keepalive) await written;
    await job.flight; // sends under one key never overlap
    const result = await retry(() => {
      let answer;
      if (job.keepalive) {
        answer = timed((signal) => attempt(job, signal));
        job.keepalive = false;
        timed((signal) => alone(job.key, signal, () => answer)).catch(() => {});
      } else {
        // The wait for another tab's attempt takes nothing from the time of this one.
        answer = timed((signal) => alone(job.key, signal, async () => {
          if (job.kept) await within(recheck("discarded")); // another tab may have settled or replaced it
          return job.dead ? { kind: "offline" } : timed((cut) => attempt(job, cut));
        }), Math.max(0, job.since + limits.total - Date.now()));
      }
      job.flight = answer.then(() => {}, () => {});
      return answer;
    }, { since: job.since, eager, stop: () => job.dead });
    clearTimeout(slow);
    if (result.kind === "saved" && job.tap) job.confirmed.state = job.options.to;
    if (job.dead) return "replaced";
    if (result.kind === "saved" || result.kind === "refused") {
      if (result.kind === "saved") settleFields(job);
      release(job);
      if (result.kind === "saved") {
        if (job.loose) stale = true; // this page may have been drawn before the server had it
        catchUp();
        job.options.saved?.(result.answer, job.body);
      } else {
        if (job.tap) job.options.paint(job.confirmed.state);
        // Of an entry the form doesn't show, the message is all that is left.
        const text = job.apart ? `${job.label}: ${result.error}` : result.error;
        if (job.options.notice) fill(job.options.notice, text);
        else window.ui.notify(text, { error: true, sticky: true }); // the app's redraw after it must not clear it
        job.options.refused?.(result.error, job.body);
      }
    } else {
      job.reason = result.kind;
      if (!job.tap) {
        await writeReason(job); // before "Not saved" shows
        if (job.dead) return "replaced";
      }
      job.state = "failed";
      if (job.reason === "unseen") window.ui.notify(`${job.label}: ${result.error}`, { error: true, sticky: true });
      if (job.tap) {
        jobs.delete(job.key);
        failedTaps.set(job.key, job);
        stale = true;
        job.options.paint(job.confirmed.state);
        renderTaps();
      } else {
        if (job.loose) { // from here on one of the entries the line names
          jobs.delete(job.key);
          bare.delete(job.key);
        }
        render(job);
      }
    }
    settle();
    return result.kind === "saved" || result.kind === "refused" ? result.kind : "failed";
  }

  function send(options) {
    const previous = jobs.get(options.key) || failedTaps.get(options.key);
    const adds = options.tap ? false : options.adds ?? true;
    // A second press of an entry that adds a row never sends a second row.
    if (adds && previous && !previous.tap) {
      if (previous.loose) attach(options, null, true); // from here on its message shows where the press was
      return previous.state === "failed" ? start(previous) : previous.done;
    }
    // Nor does it replace one that the page is still reading from the device.
    if (adds && reading && !options.keepalive) return reading.then(() => send(options));
    const body = typeof options.body === "function" ? options.body() : options.body;
    if (!body) return Promise.resolve("invalid");
    const json = JSON.stringify(body);
    // A second press of the same value while it is on its way sends nothing more.
    if (previous?.state === "sending" && previous.json === json && !options.keepalive) return previous.done;
    // A newer send takes its key out of the taps to try again; a tap replaces what is remembered under its key,
    // also an entry that nothing on this page holds.
    if (failedTaps.delete(options.key)) renderTaps();
    if (options.tap) drop(options.key);
    const job = {
      key: options.key, url: options.url, options, adds, body, json, tap: !!options.tap, order: ++sends,
      id: previous?.json === json ? previous.id : crypto.randomUUID(),
      keepalive: !!options.keepalive,
      kept: !!previous?.kept && previous.json === json,
      label: typeof options.label === "function" ? options.label(body) : options.label,
      fields: typeof options.fields === "function" ? options.fields() : options.fields,
      page: location.pathname + location.search,
      flight: previous?.flight,
      // The last state the server confirmed, shared by the taps that replace one another.
      confirmed: (previous?.state === "sending" && previous.confirmed) || (options.tap ? { state: options.from } : null),
    };
    if (previous) {
      previous.dead = true;
      if (!previous.tap) {
        lock(previous, false);
        show(previous, "");
      }
    }
    return start(job);
  }

  const tap = (options) => send({ ...options, tap: true });
  // Whether a tap is still being sent: only this page holds it, so ui.js's resume reload waits.
  const tapping = () => [...jobs.values()].some((job) => job.tap && job.state === "sending");

  // A job for an entry another page left on the device. While its time lasts it is sent on, as if this page had been
  // open since the press; after that it waits for one. `loose`: nothing on this page shows it but the shell's line.
  function resume(entry, options, loose = false) {
    const sending = live(entry);
    const job = {
      ...entry, options, loose, json: JSON.stringify(entry.body), kept: true, state: sending ? "sending" : "failed",
      // A page that loads has a session again.
      reason: sending ? null : entry.reason === "login" ? "was_out" : entry.reason || "closed",
      done: Promise.resolve("failed"),
    };
    jobs.set(job.key, job);
    if (sending) job.done = run(job, null, false);
    return job;
  }
  // Goes on with every entry whose time is not up and that nothing on this page has taken, and brings the slots of
  // pages that are gone to the disk.
  async function carryOn() {
    for (const entry of slots()) save(entry, true).catch(() => {});
    if (document.hidden) return; // the tab in view does; this one on return
    for (const entry of await stored()) {
      if (!live(entry) || jobs.has(entry.key)) continue;
      if (forms.get(entry.key)?.options.form.isConnected) refill(entry);
      else resume(entry, {}, true);
    }
  }

  // Ties the job under `options.key`, or else the remembered `entry`, to the page that now shows it. `apart`: the
  // form holds newer text, which stays; the message then names the entry.
  function attach(options, entry = null, apart = false) {
    let job = jobs.get(options.key);
    if (job) {
      if (job.tap || job.options === options) return;
      show(job, "");
      job.options = options;
      job.loose = false;
    } else {
      if (!entry) return;
      job = resume(entry, options);
    }
    job.apart = apart;
    unnoted(options.form, !apart);
    if (options.form && !apart) {
      for (const [field, value] of pairs(options.form, job.fields)) setValue(field, value);
      options.form.dispatchEvent(new CustomEvent("saving:restored", { bubbles: true, detail: job.body }));
    }
    render(job);
    line();
  }

  // Shows `entry` in the form of its key, unless that holds text typed since it was registered.
  function refill(entry) {
    const { options, before } = forms.get(entry.key);
    const now = JSON.stringify(options.fields());
    attach(options, entry, now !== before && now !== JSON.stringify(entry.fields));
  }

  // Whether a press on a form that has REFUSE is known to go out without asking the device.
  function free(key) {
    const job = jobs.get(key);
    return job ? job.state !== "failed" : bare.has(key) && !slot(key); // a slot: another tab's press, just now
  }

  // Whether this press on a form that has REFUSE must send nothing; its notice then says why. A send under way takes
  // it as any second press. Where the page holds no entry the device is asked: it may not have been read yet, or
  // another tab may have left one, which the form then shows.
  async function refuses(options) {
    if (!jobs.has(options.key)) {
      const entries = await within(stored(options.key));
      if (!jobs.has(options.key)) { // taken meanwhile by the refill, or by another press
        if (!entries) {
          fill(options.notice, UNREAD);
          return true;
        }
        const entry = entries.find(({ key }) => key === options.key);
        if (entry) refill(entry);
        else bare.add(options.key);
      }
    }
    const job = jobs.get(options.key);
    if (job?.state !== "failed") return false;
    render(job, true);
    return true;
  }

  function form(element, options) {
    if (registered.has(element)) return;
    registered.add(element);
    element.dataset.savingForm = ""; // its notice is this module's: ui.js's connection check keeps out of it
    let notice = element.querySelector("[data-save-notice]");
    if (!notice) {
      notice = document.createElement("p");
      notice.hidden = true;
      element.append(notice);
    }
    const own = {
      ...options, form: element, notice,
      body: () => options.body(element),
      fields: () => readFields(element),
    };
    element.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (reading) await reading;
      if (element.hasAttribute(REFUSE) && !free(own.key) && await refuses(own)) return;
      send(own);
    });
    forms.set(own.key, { options: own, before: JSON.stringify(own.fields()) });
    if (jobs.has(own.key)) return attach(own);
    holdPresses(stored(own.key).then((entries) => {
      const entry = entries.find(({ key }) => key === own.key);
      if (!element.isConnected) return; // redrawn away: the new form reads for itself
      if (entry) refill(entry);
      else {
        bare.add(own.key);
        attach(own); // a press meanwhile, held up by nothing
      }
    }));
  }

  // The unsaved entries under `prefix`. `place(entry)` may return `send`'s options ({notice, saved, ...}) to show
  // one where the page has refilled its own box; nothing is sent. Entries this page holds are placed before the call
  // returns, so a redraw never shows without them; those only the device holds follow once it has been read.
  async function unsaved(prefix = "", place = null) {
    const put = (entry) => {
      const options = place?.(entry);
      if (!options) return;
      const { key, url, body, label, fields, adds } = entry;
      attach({ key, url, body, label, fields, adds, ...options }, entry);
    };
    const here = [...jobs.values()].filter((job) => !job.tap && job.key.startsWith(prefix)).map(entryOf);
    here.forEach(put);
    const rest = stored(prefix).then((entries) => {
      const others = entries.filter((entry) => !jobs.has(entry.key));
      others.forEach(put);
      return others;
    });
    holdPresses(rest.catch(() => {})); // the caller gets the error
    return [...here, ...(await within(rest)) || []];
  }

  async function idle() {
    if (reading) await reading;
    return new Promise((resolve) => { waiters.push(resolve); settle(); });
  }

  window.saving = { form, tap, send, unsaved, idle, tapping, reach, say: fill, login, reasons: REASONS,
    comeBack: COME_BACK, limits, refresh: null };

  document.addEventListener("htmx:afterSettle", () => {
    for (const job of jobs.values()) if (job.tap && job.state === "sending") job.options.paint(job.options.to);
  });
  window.addEventListener("online", catchUp);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) catchUp(); });
  // What `job` holds was settled on another page: it `left` the device (`outcome`, where known), or was replaced there.
  function settledElsewhere(job, left, outcome) {
    job.dead = true;
    gone.add(job.id);
    if (left && outcome === "saved") settleFields(job);
    if (left && outcome === "discarded") settleFields(job, true);
    release(job);
    if (left) job.options.discarded?.(job.body);
    settle();
  }
  // Releases the jobs whose entry the device no longer holds. A job it never held stays. `replaced`: the key under
  // which another tab sent something newer, which may be saved and gone by now.
  async function recheck(outcome, replaced) {
    const entries = await stored("", true);
    let left = false;
    for (const job of entries ? [...jobs.values()] : []) {
      if (job.tap || !job.kept || job.answered) continue;
      const held = entries.find((entry) => entry.key === job.key);
      if (held?.id === job.id) continue;
      left ||= !held;
      settledElsewhere(job, !held && job.key !== replaced, outcome);
    }
    line();
    // Taken for discarded, it was more likely saved: the page shows the older value until it is redrawn.
    if (left && outcome) { stale = true; catchUp(); }
  }
  // Saved, refused, discarded or replaced in another tab: released here.
  function listen() {
    if (channel) return;
    channel = new BroadcastChannel("saving");
    channel.onmessage = ({ data: { key, id, outcome, by } }) => {
      if (by) bare.delete(key); // another tab keeps an entry there
      if (!outcome) return recheck(undefined, by && key);
      gone.add(id);
      const job = jobs.get(key);
      if (job && !job.tap && !job.answered && job.id === id) settledElsewhere(job, true, outcome);
      else line();
    };
  }
  listen();
  open().catch(() => {}); // early: the first press need not wait for it
  // An open channel can keep a page from being kept for Back.
  window.addEventListener("pagehide", () => { channel?.close(); channel = null; });
  // Back to a page the browser kept as it was, or to this tab: a message may not have reached it, as from a page
  // that was closed while it saved. What went is not known to be saved or discarded; either way its text must not
  // stand there to be sent a second time.
  window.addEventListener("pageshow", (event) => {
    if (!event.persisted) return;
    bare.clear(); // what other tabs kept meanwhile was not heard of
    listen();
    holdPresses(recheck("discarded").then(carryOn));
  });
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) holdPresses(recheck("discarded").then(carryOn));
  });
  // After the app's own scripts, deferred ones included, have registered their forms and read what is theirs.
  const ready = () => setTimeout(() => holdPresses(Promise.resolve(reading).then(carryOn).then(line)), 0);
  if (document.readyState === "complete") ready();
  else document.addEventListener("DOMContentLoaded", ready, { once: true });
})();
