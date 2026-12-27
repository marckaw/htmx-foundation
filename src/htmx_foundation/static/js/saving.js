// Saving what the user typed or tapped when the connection is poor: retry while the page is open, then say "Not
// saved". Nothing is sent in the background, and after the retry nothing is sent without a press. Typed text is kept
// in IndexedDB until it is saved, refused or discarded. README "Saving". ui.js's connection check shares the limits
// and the retry loop.
(function () {
  "use strict";

  const limits = { attempt: 5000, pause: 1000, total: 30000, notice: 1000, store: 2000 }; // ms
  const REASONS = {
    offline: "no connection", server: "the server has a problem", login: "you're logged out",
    closed: "the app closed before the server answered", was_out: "you were logged out",
  };
  const jobs = new Map(); // key -> job being sent, or not saved, on this page
  const failedTaps = new Map(); // key -> tap that went back
  const registered = new WeakSet(); // forms
  const waiters = []; // idle()
  let tapToast = null;
  let sends = 0; // numbers the jobs: a toast names the first one tapped, not the first one to fail
  let stale = false; // the page may differ from the server: an answer was lost, or an entry was discarded

  const loginUrl = () => `/login?next=${encodeURIComponent(location.pathname + location.search + location.hash)}`;
  const login = () => ({ label: "Log in", href: loginUrl(), onClick: () => location.assign(loginUrl()) });

  // ---- the retry loop ----

  function nextOf(ms, type, target = window) {
    return new Promise((resolve) => {
      const done = () => { clearTimeout(timer); target.removeEventListener(type, done); resolve(); };
      const timer = setTimeout(done, ms);
      target.addEventListener(type, done);
    });
  }

  // Runs `attempt(signal)` until it gives a final answer or the time is up. It resolves to {kind}; "offline" (also a
  // throw or the attempt's time limit) and "server" are tried again. While the page is hidden no attempt starts.
  // Only `eager`'s first one does: pressed on a page in view that was hidden while the entry went to disk.
  async function retry(attempt, { since = Date.now(), once = false, eager = false, stop = () => false } = {}) {
    let last = { kind: "offline" };
    for (let first = eager; !stop(); first = false) {
      while (!once && !first && document.hidden && Date.now() - since < limits.total) {
        await nextOf(since + limits.total - Date.now(), "visibilitychange", document);
      }
      if (stop() || Date.now() - since >= limits.total) break;
      const cut = new AbortController();
      const timer = setTimeout(() => cut.abort(), limits.attempt);
      try { last = await attempt(cut.signal); } catch { last = { kind: "offline" }; } finally { clearTimeout(timer); }
      if (once || (last.kind !== "offline" && last.kind !== "server")) break;
      if (Date.now() + limits.pause - since > limits.total) break;
      await nextOf(limits.pause, "online");
    }
    return last;
  }

  async function post(job, signal) {
    const response = await fetch(job.url, {
      method: "POST", signal, keepalive: job.keepalive,
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ ...job.body, client_id: job.id }),
    });
    const { status } = response;
    if (status === 401 || (response.redirected && new URL(response.url).pathname === "/login")) return { kind: "login" };
    if (status === 408) return { kind: "offline" };
    if (status === 429 || status >= 500 || response.redirected) return { kind: "server" };
    // A body that stops half way is a lost connection; one that is not JSON is an answer.
    const answer = await response.json().catch((error) => { if (error instanceof SyntaxError) return null; throw error; });
    if (response.ok && answer?.ok === true) return { kind: "saved", answer };
    if (status < 400) return { kind: "server" };
    const detail = typeof answer?.detail === "string" ? answer.detail : "";
    return { kind: "refused", error: answer?.error || detail || "The server refused it." };
  }

  // For ui.js's connection check: resolves to {kind: "ok"} once the server answers.
  function reach(onSlow) {
    const timer = setTimeout(onSlow, limits.notice);
    return retry(async (signal) => {
      const response = await fetch("/healthz", { cache: "no-store", signal });
      return { kind: response.ok ? "ok" : "server" };
    }).finally(() => clearTimeout(timer));
  }

  // ---- what the device remembers ----

  // One record per entry, under [key, id], so that writing one and removing one need no read first: such a
  // transaction is handed over whole and commits also when the page goes away. "strict": it is on disk when it
  // completes. localStorage reaches the disk late, and a force-stop of the browser lost entries 30 s old.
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
  const entryOf = ({ key, id, url, body, fields, label, page, reason, adds }) =>
    JSON.parse(JSON.stringify({ key, id, url, body, fields, label, page, reason, adds }));

  // The entries under `prefix`, or null when the device can't say.
  async function stored(prefix = "") {
    try {
      const entries = await transact("readonly", (store) => store.getAll());
      return entries.filter((entry) => entry.key.startsWith(prefix) && !gone.has(entry.id));
    } catch { return null; }
  }
  // Takes everything under `key` off the device.
  const drop = (key) => transact("readwrite", (store) => {
    store.delete(under(key));
    store.transaction.commit();
  }).then(() => channel?.postMessage({ key }), () => {});
  // Keeps `job` in place of anything else under its key. Where the device can't (full, private), the send goes ahead
  // and the text stays on the page; an older value is not left standing for it.
  function write(job) {
    const entry = entryOf(job);
    return within(transact("readwrite", (store) => {
      store.delete(under(job.key));
      store.put(entry);
      store.transaction.commit();
    }).then(() => {
      job.kept = true;
      channel?.postMessage({ key: job.key, by: job.id });
    }, () => {
      const newer = jobs.get(job.key);
      return job.kept || (newer && newer !== job) ? null : drop(job.key);
    }));
  }
  // Adds why it was not saved, unless the entry has gone meanwhile.
  const writeReason = (job) => within(transact("readwrite", (store) => {
    const held = store.get([job.key, job.id]);
    held.onsuccess = () => { if (held.result) store.put({ ...held.result, reason: job.reason }); };
  }).catch(() => {}));
  // Only this entry: a newer one under the key stays.
  function forget(job, outcome) {
    gone.add(job.id);
    channel?.postMessage({ key: job.key, id: job.id, outcome });
    transact("readwrite", (store) => {
      store.delete([job.key, job.id]);
      store.transaction.commit();
    }).catch(() => {});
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

  // ---- what the user sees ----

  function fill(notice, text, actions = []) {
    const words = document.createElement("span");
    words.textContent = text;
    notice.replaceChildren(words, ...actions.map(({ label, href, onClick }) => {
      const control = document.createElement(href ? "a" : "button");
      control.textContent = label;
      if (href) control.href = href;
      else {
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
  // that is still unsaved.
  function show(job, text, actions = []) {
    if (job.toast) window.ui.dismiss(job.toast);
    job.toast = null;
    if (job.options.notice) fill(job.options.notice, text, actions);
    else if (text) {
      job.toast = window.ui.notify(actions.length ? `${text} ${job.label}` : text,
        { error: actions.length > 0, sticky: true, close: false, actions });
    }
  }

  function render(job) {
    if (job.tap) return;
    const failed = job.state === "failed";
    lock(job, job.adds && !job.apart && jobs.get(job.key) === job && (failed || job.slow));
    if (!failed) return show(job, job.slow ? "Connecting..." : "");
    const actions = [
      { label: "Try again", onClick: () => again(job) },
      { label: "Discard", onClick: () => discard(job) },
    ];
    const what = job.apart && job.adds ? ` ${job.label}` : ""; // the form shows something else
    show(job, `Not saved: ${REASONS[job.reason]}.${what}`, job.reason === "login" ? [login(), ...actions] : actions);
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
    tapToast = window.ui.notify(`Not saved: ${REASONS[reason]}. ${taps[0].label}${more} went back.`,
      { error: true, sticky: true, actions: reason === "login" ? [login(), ...actions] : actions });
    tapToast.querySelector("[data-toast-close]")?.addEventListener("click", () => {
      failedTaps.clear();
      tapToast = null;
    });
  }

  // The shell's line for entries whose own page is not this one.
  async function line() {
    const status = document.getElementById("save-status");
    if (!status) return;
    const others = ((await stored()) || []).filter((entry) => !jobs.has(entry.key));
    if (!others.length) return fill(status, "");
    const more = others.length > 1 ? ` and ${others.length - 1} more` : "";
    fill(status, `Not saved: ${others[0].label}${more}.`, [{ label: "Open", href: others[0].page }]);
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
    // send does, also where the first was the one attempt of a page being hidden.
    return job.adds ? start(job) : send({ ...job.options, keepalive: false });
  }

  // Sends `job`, first or again, always under its one id.
  function start(job) {
    jobs.set(job.key, job);
    if (job.state === "failed") job.keepalive = false; // only the press on a page being hidden
    // Sent again, it keeps saying "Connecting..." and stays locked from the start.
    Object.assign(job, { slow: job.state === "failed", state: "sending", reason: null, since: Date.now(), dead: false });
    const written = job.tap ? null : write(job);
    const eager = !document.hidden;
    render(job);
    line();
    if (job.tap) job.options.paint(job.options.to);
    job.done = run(job, written, eager);
    return job.done;
  }

  async function run(job, written, eager) {
    const slow = setTimeout(() => { if (!job.dead) { job.slow = true; render(job); } }, limits.notice);
    // On disk before the first attempt. A page being hidden may not live that long: its attempt goes out alongside.
    if (!job.keepalive) await written;
    await job.flight; // sends under one key never overlap
    const result = await retry((signal) => {
      const answer = post(job, signal);
      job.flight = answer.then(() => {}, () => {});
      return answer;
    }, { since: job.since, once: job.keepalive, eager, stop: () => job.dead });
    clearTimeout(slow);
    if (result.kind === "saved" && job.tap) job.confirmed.state = job.options.to;
    if (job.dead) return "replaced";
    if (result.kind === "saved" || result.kind === "refused") {
      forget(job, result.kind);
      if (result.kind === "saved") settleFields(job);
      release(job);
      if (result.kind === "saved") {
        catchUp();
        job.options.saved?.(result.answer, job.body);
      } else {
        if (job.tap) job.options.paint(job.confirmed.state);
        // Of an entry the form doesn't show, the message is all that is left.
        const text = job.apart ? `${job.label}: ${result.error}` : result.error;
        if (job.options.notice) fill(job.options.notice, text);
        else window.ui.notify(text, { error: true });
        job.options.refused?.(result.error, job.body);
      }
    } else {
      job.reason = result.kind;
      if (!job.tap) {
        await writeReason(job); // before "Not saved" shows
        if (job.dead) return "replaced";
      }
      job.state = "failed";
      if (job.tap) {
        jobs.delete(job.key);
        failedTaps.set(job.key, job);
        stale = true;
        job.options.paint(job.confirmed.state);
        renderTaps();
      } else render(job);
    }
    settle();
    return result.kind === "saved" || result.kind === "refused" ? result.kind : "failed";
  }

  function send(options) {
    const previous = jobs.get(options.key) || failedTaps.get(options.key);
    const adds = options.tap ? false : options.adds ?? true;
    // A second press of an entry that adds a row never sends a second row.
    if (adds && previous && !previous.tap) return previous.state === "failed" ? start(previous) : previous.done;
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

  // Ties the job under `options.key`, or else the remembered `entry`, to the page that now shows it. `apart`: the
  // form holds newer text, which stays; the message then names the entry.
  function attach(options, entry = null, apart = false) {
    let job = jobs.get(options.key);
    if (job) {
      if (job.tap || job.options === options) return;
      show(job, "");
      job.options = options;
    } else {
      if (!entry) return;
      job = {
        ...entry, options, json: JSON.stringify(entry.body), state: "failed", kept: true,
        // A page that loads has a session again.
        reason: entry.reason === "login" ? "was_out" : entry.reason || "closed",
        done: Promise.resolve("failed"),
      };
      jobs.set(job.key, job);
    }
    job.apart = apart;
    if (options.form && !apart) {
      for (const [field, value] of pairs(options.form, job.fields)) setValue(field, value);
      options.form.dispatchEvent(new CustomEvent("saving:restored", { bubbles: true, detail: job.body }));
    }
    render(job);
    line();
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
      send(own);
    });
    if (jobs.has(own.key)) return attach(own);
    const before = JSON.stringify(own.fields());
    holdPresses(stored(own.key).then((entries) => {
      const entry = entries?.find(({ key }) => key === own.key);
      if (!element.isConnected) return; // redrawn away: the new form reads for itself
      const now = JSON.stringify(own.fields());
      attach(own, entry, now !== before && now !== JSON.stringify(entry?.fields));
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
      const others = (entries || []).filter((entry) => !jobs.has(entry.key));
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

  window.saving = { form, tap, send, unsaved, idle, reach, say: fill, limits, refresh: null };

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
    const entries = await stored();
    for (const job of entries ? [...jobs.values()] : []) {
      if (job.tap || !job.kept) continue;
      const held = entries.find((entry) => entry.key === job.key);
      if (held?.id !== job.id) settledElsewhere(job, !held && job.key !== replaced, outcome);
    }
    line();
  }
  // Saved, refused, discarded or replaced in another tab: released here.
  function listen() {
    if (channel) return;
    channel = new BroadcastChannel("saving");
    channel.onmessage = ({ data: { key, id, outcome, by } }) => {
      if (!outcome) return recheck(undefined, by && key);
      gone.add(id);
      const job = jobs.get(key);
      if (job && !job.tap && job.id === id) settledElsewhere(job, true, outcome);
      else line();
    };
  }
  listen();
  open().catch(() => {}); // early: a page being hidden can write only through an open connection
  // An open channel can keep a page from being kept for Back.
  window.addEventListener("pagehide", () => { channel?.close(); channel = null; });
  // Back to a page the browser kept as it was, or to this tab: a message may not have reached it, as from a page
  // that was closed while it saved. What went is not known to be saved or discarded; either way its text must not
  // stand there to be sent a second time.
  window.addEventListener("pageshow", (event) => {
    if (!event.persisted) return;
    listen();
    holdPresses(recheck("discarded"));
  });
  document.addEventListener("visibilitychange", () => { if (!document.hidden) holdPresses(recheck("discarded")); });
  // After the app's own scripts, deferred ones included, have registered their forms.
  const ready = () => setTimeout(line, 0);
  if (document.readyState === "complete") ready();
  else document.addEventListener("DOMContentLoaded", ready, { once: true });
})();
