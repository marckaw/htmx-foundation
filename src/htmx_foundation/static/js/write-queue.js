// The shared offline write queue. A write is stored in IndexedDB first, even
// when the server is reachable, then sent through outbox-sync.js (loaded before
// this file). The app says what its writes are and how the page shows them;
// this file owns the store, the requests, what each answer means, the parked
// toast, the "will sync" toast, the "queued" mark and the count line.
//
//   const queue = writeQueue.create({ name, kinds, paint, synced, statusNote, refresh, legacy, keepSent });
//   await queue.add({ kind, key, data, seen, label, urgent, form, waiting, undo }); // {status, body, error, code}
//
// The README ("Offline write queue") documents the options and the server's side.
(function () {
  "use strict";

  const ENTRIES = "entries"; // waiting to be sent, one per key
  const PARKED = "parked"; // refused by the server, waiting for Retry or Discard
  const SHOW_AFTER = 1000; // an entry sent sooner than this shows no badge, count line or "will sync" toast
  const SENT = "sent"; // with `keepSent`: sent, and no redraw has shown it yet, one per key
  const REDRAW_EVERY = 10000; // how often a redraw that failed is tried again
  const LEFT_OUT_LIMIT = 3; // redraws naming other kinds, after which the timer stops trying for an entry
  const SENT_OPEN_LIMIT = 3000; // the sent entries' database only serves the marks: no write waits longer for it
  const LOGIN_MESSAGE = "You're logged out. Log in to sync your saved changes.";
  const SAVE_FAILED = "Could not save this on your device. Try again.";

  const queues = [];
  // The entry whose Remove button had the focus when htmx swapped it away, until a repaint draws its mark again.
  let swappedFrom = "";
  const notify = (message, options) => window.ui?.notify(message, options);
  // The confirmation on screen; `notify` keeps at most one.
  const confirmation = () => document.querySelector("#request-feedback .toast:not(.toast--error)");
  let announced = 0; // numbers the writes that ask for the "will sync" toast, in the order they were made

  function uuid() {
    if (crypto.randomUUID) return crypto.randomUUID();
    return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (c) => {
      const r = (Math.random() * 16) | 0;
      return (c === "x" ? r : (r & 0x3) | 0x8).toString(16);
    });
  }

  // The device's calendar date, as date inputs write it.
  function localDay(now = new Date()) {
    const pad = (n) => String(n).padStart(2, "0");
    return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
  }

  const bySeq = (a, b) => a.seq - b.seq;

  // When a write under the entry's key began to wait: what the delay before its "queued" mark counts from. An
  // entry stored without `waiting_since` has only its own time.
  const waitingSince = (entry) => entry.waiting_since ?? entry.queued_at;

  // An old store's time, a number or an ISO string, as milliseconds; 0 when there is none.
  const millis = (time) => new Date(Number(time) || time || 0).getTime() || 0;

  const request = (req) => new Promise((resolve, reject) => {
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });

  // The "queued" mark for one entry, for an app's paint hook. The tap on Remove is handled here. A sent entry
  // (`keepSent`) has no Remove, and says "sent" once a redraw of the page has failed.
  function badge(entry) {
    const mark = document.createElement("span");
    mark.className = "queued-mark";
    mark.dataset.queueEntry = entry.id;
    if (entry.sent) {
      const sent = document.createElement("span");
      sent.className = "badge";
      sent.textContent = "sent";
      mark.hidden = !entry.stale;
      mark.append(sent);
      return mark;
    }
    mark.hidden = Date.now() - waitingSince(entry) < SHOW_AFTER;
    const word = document.createElement("span");
    word.className = "badge badge--warning";
    word.textContent = "queued";
    const button = document.createElement("button");
    button.type = "button";
    button.className = "link-button";
    button.dataset.queueRemove = entry.id;
    button.setAttribute("aria-label", `Remove queued change: ${entry.label}`);
    button.textContent = "Remove";
    mark.append(word, button);
    return mark;
  }

  // `paint` draws every mark anew: the new Remove button of the same entry takes the focus back, from the page
  // or from the row that got it in a swap, not from anywhere the user has gone since.
  function refocus(id) {
    const button = document.querySelector(`[data-queue-remove="${CSS.escape(id)}"]`);
    if (!button) return;
    swappedFrom = "";
    if (document.activeElement?.contains(button)) button.focus({ preventScroll: true });
  }

  // One shared connection to a database. A failed open is not cached; a version change from another tab closes it.
  function database(dbName, upgrade) {
    let dbPromise = null;
    return function open() {
      if (dbPromise) return dbPromise;
      dbPromise = new Promise((resolve, reject) => {
        const req = indexedDB.open(dbName, 1);
        req.onupgradeneeded = () => upgrade(req.result);
        req.onsuccess = () => {
          const db = req.result;
          db.onversionchange = () => { db.close(); dbPromise = null; };
          db.onclose = () => { dbPromise = null; }; // closed by the browser: the next call opens it again
          resolve(db);
        };
        req.onerror = () => reject(req.error);
      });
      dbPromise.catch(() => { dbPromise = null; });
      return dbPromise;
    };
  }

  function create({ name, kinds, paint = null, synced = null, statusNote = "", refresh = null, legacy = [],
    keepSent = false }) {
    if (keepSent && !refresh) throw new Error("writeQueue: keepSent needs refresh, to try a failed redraw again");
    const lockName = `write-queue:${name}`;
    const writes = new Set(); // store writes in progress: passes wait for them
    const outcomes = new Map(); // id -> the answer this document got for an entry
    const forms = new Map(); // id -> the form still waiting in add() for that entry's answer
    // key -> the value the server last took from this device. Never cleared: the page may go on showing the one
    // before it (a refetch still out, or failed), and the user's own value is never someone else's change.
    const acknowledged = new Map();
    // Tells the other tabs what this one sent: {key, value} at each acknowledgement, then {done} after the pass.
    const tabs = new BroadcastChannel(lockName);
    const openDb = database(`${name}-queue`, (db) => {
      db.createObjectStore(ENTRIES, { keyPath: "key" });
      db.createObjectStore(PARKED, { keyPath: "id" });
    });
    // Sent entries have a database of their own: a new version of the queue's would lock out a tab still running
    // an older release.
    const openSentDb = database(`${name}-queue-sent`, (db) => db.createObjectStore(SENT, { keyPath: "key" }));
    // An open can wait without end, as behind a delete that a frozen tab blocks.
    const openSent = () => Promise.race([openSentDb(), new Promise((_, reject) => {
      setTimeout(() => reject(new Error("the sent entries' database does not open")), SENT_OPEN_LIMIT);
    })]);
    // key -> a sent entry this document's page has not been redrawn with. Each document releases its own: another
    // tab's redraw says nothing about this page.
    const held = new Map();
    const unshown = new Set(); // ids of held entries that a redraw has failed to show
    const leftOut = new Map(); // id -> how many redraws of this page named other kinds than the entry's
    let redrawing = 0;
    let redraws = Promise.resolve(); // one at a time: htmx drops a second refetch while the first is out
    let redrawTimer = null;
    let parkedToast = null;
    let showTimer = null;
    let loggedOut = false;
    let waitingNotice = null; // {id, toast, what}: the "will sync" toast last shown

    // Runs `work(entries, parked, done)` in one transaction over both stores and resolves with what `done` was
    // given once it commits. Every read-then-write is one transaction, so two tabs cannot interleave inside it.
    async function transact(mode, work) {
      const db = await openDb();
      return new Promise((resolve, reject) => {
        const tx = db.transaction([ENTRIES, PARKED], mode);
        let result;
        tx.oncomplete = () => resolve(result);
        tx.onerror = () => reject(tx.error);
        tx.onabort = () => reject(tx.error);
        work(tx.objectStore(ENTRIES), tx.objectStore(PARKED), (value) => { result = value; });
      });
    }

    // Both stores, oldest first.
    const readAll = () => transact("readonly", (entries, parked, done) => {
      const result = {};
      entries.getAll().onsuccess = (event) => { result.entries = event.target.result.sort(bySeq); done(result); };
      parked.getAll().onsuccess = (event) => { result.parked = event.target.result.sort(bySeq); done(result); };
    });

    const list = async () => (await readAll()).entries;

    // --- sent, not yet shown ---------------------------------------------------------------------

    async function changeSent(work) {
      const db = await openSent();
      return new Promise((resolve, reject) => {
        const tx = db.transaction(SENT, "readwrite");
        tx.oncomplete = () => resolve();
        tx.onerror = () => reject(tx.error);
        tx.onabort = () => reject(tx.error);
        work(tx.objectStore(SENT));
      });
    }

    // Moves `entry` to the end: held entries are painted oldest send first.
    function holdHere(entry) {
      held.delete(entry.key);
      held.set(entry.key, entry);
    }

    // Keeps a sent entry until a redraw shows it, also across a reload. A device that cannot store it still has
    // it for this document.
    async function hold(entry) {
      holdHere(entry);
      try {
        await changeSent((store) => store.put(entry));
      } catch (error) {
        console.error(`${name} queue: could not store a sent write`, error);
      }
    }

    // Forgets the held entries with these ids; a later send under one of their keys stays.
    async function release(ids) {
      if (!ids.length) return;
      const gone = new Set(ids);
      for (const [key, entry] of held) if (gone.has(entry.id)) held.delete(key);
      for (const id of ids) {
        unshown.delete(id);
        leftOut.delete(id);
      }
      try {
        await changeSent((store) => {
          store.getAll().onsuccess = (event) => {
            for (const record of event.target.result) if (gone.has(record.id)) store.delete(record.key);
          };
        });
      } catch (error) {
        console.error(`${name} queue: could not forget a sent write`, error);
      }
    }

    // What earlier documents sent and never saw redrawn. Its values are ones the server took.
    async function recall() {
      try {
        const db = await openSent();
        const records = await request(db.transaction(SENT).objectStore(SENT).getAll());
        for (const entry of records.sort((a, b) => a.sent_at - b.sent_at)) {
          if (held.has(entry.key)) continue;
          held.set(entry.key, entry);
          if (!acknowledged.has(entry.key)) acknowledged.set(entry.key, kinds[entry.kind]?.value?.(entry));
        }
      } catch (error) {
        console.error(`${name} queue: could not read the sent writes`, error);
      }
    }

    // Runs one redraw of the page, the app's `synced` or `refresh`, and resolves with its answer; a failure is
    // logged and resolves false.
    const attempt = async (how, after) => {
      try {
        return await how();
      } catch (error) {
        console.error(`${name} queue: could not refresh after ${after}`, error);
        return false;
      }
    };

    // The ids of the entries a redraw showed, by its answer: an array names their kinds, anything else but false
    // means all of them.
    const shownBy = (answer, entries) =>
      entries.filter((entry) => !Array.isArray(answer) || answer.includes(entry.kind)).map((entry) => entry.id);

    // With `keepSent`, a redraw releases what was held when it began, of the kinds it answers with. One that
    // resolves false, rejects or takes REDRAW_EVERY releases nothing, to be tried again; a late success still
    // releases. What stays says "sent".
    async function redrawHeld(how, after) {
      const before = [...held.values()];
      const ids = new Set(before.map((entry) => entry.id));
      const kept = () => [...held.values()].filter((entry) => ids.has(entry.id));
      // A kind left out may never be on this page: counted. A failure is tried again without end.
      const take = async (result) => {
        if (result === false) return;
        await release(shownBy(result, before));
        for (const entry of kept()) leftOut.set(entry.id, (leftOut.get(entry.id) ?? 0) + 1);
      };
      const answer = attempt(how, after);
      const first = await Promise.race([answer, new Promise((resolve) => setTimeout(resolve, REDRAW_EVERY, false))]);
      await take(first);
      for (const entry of kept()) unshown.add(entry.id);
      if (first === false) answer.then((late) => late !== false && take(late).then(repaint));
    }

    function redraw(how, after) {
      if (!keepSent) return attempt(how, after);
      redrawing += 1;
      const run = redraws.then(() => redrawHeld(how, after)).finally(() => { redrawing -= 1; });
      redraws = run.catch(() => {});
      return run;
    }

    // Only for what is held: `refresh` is told its kinds, which `paint` may not have got (a later write waits under
    // the key), so that one which reloads the page can leave out a page that shows none of them.
    function retryRedraw() {
      if (!held.size || redrawing || document.hidden) return;
      const retry = [...new Set([...held.values()].map((entry) => entry.kind))];
      redraw(() => refresh({ retry }), "a failed redraw").then(repaint);
    }

    // Whether the timer still has something to try for; the page's load, `online` and a return to the screen try
    // whatever is held.
    const due = () => [...held.values()].some((entry) => !(leftOut.get(entry.id) >= LEFT_OUT_LIMIT));

    function scheduleRedraw() {
      if (redrawTimer || !due()) return;
      redrawTimer = setTimeout(() => {
        redrawTimer = null;
        if (due()) retryRedraw();
        scheduleRedraw();
      }, REDRAW_EVERY);
    }

    // The app redrew the page itself, after its own Undo or Delete: what was sent before `since`, when it asked the
    // server, is not held any more. `answer` is a redraw's: an array releases only those kinds.
    async function shown(since = Date.now(), answer = true) {
      if (!keepSent || answer === false) return;
      await recalled;
      await release(shownBy(answer, [...held.values()].filter((entry) => entry.sent_at <= since)));
      await repaint();
    }

    // Calls `write(nextSeq)` inside the transaction, after every record it numbers past has been read.
    function withNextSeq(entries, parked, write) {
      entries.getAll().onsuccess = (first) => {
        parked.getAll().onsuccess = (second) => {
          const highest = [...first.target.result, ...second.target.result].reduce((max, r) => Math.max(max, r.seq), 0);
          write(highest + 1, first.target.result, second.target.result);
        };
      };
    }

    // What the write that takes over from `old` compares against: what the user was looking at when they started,
    // and, if `old` was posted and its answer lost, its value too, since the server may hold it.
    function handedOn(old) {
      const value = old.attempted ? kinds[old.kind]?.value?.(old) : undefined;
      return value === undefined ? old.seen : [...new Set([...old.seen, value])];
    }

    // Changes the entry under `key` only while it is still the one with `id`: false when a newer add replaced it.
    function ifCurrent(key, id, change) {
      return transact("readwrite", (entries, parked, done) => {
        entries.get(key).onsuccess = (event) => {
          const record = event.target.result;
          if (!record || record.id !== id) { done(false); return; }
          change(entries, record, parked);
          done(true);
        };
      });
    }

    // --- legacy stores ---------------------------------------------------------------------------

    // Opens an app's old database, or resolves null when there is none (without leaving an empty one behind).
    function openExisting(database) {
      return new Promise((resolve, reject) => {
        const req = indexedDB.open(database);
        let absent = false;
        req.onupgradeneeded = () => { absent = true; req.transaction.abort(); };
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => (absent ? resolve(null) : reject(req.error));
      });
    }

    // Stores an imported entry unless a later one is in its place. For a kind that `replaces`, a later entry under
    // the key, waiting or parked, counts as in its place, and earlier parked ones go. Other kinds keep a parked one
    // that a later waiting write has overtaken, without Retry, as `add` does.
    function importEntry(entry, isParked) {
      return transact("readwrite", (entries, parked) => {
        entries.get(entry.key).onsuccess = (queued) => {
          parked.getAll().onsuccess = (stored) => {
            const replaces = kinds[entry.kind]?.replaces;
            const sameKey = stored.target.result.filter((record) => record.key === entry.key);
            const inPlace = isParked ? stored.target.result.find((record) => record.id === entry.id) : queued.target.result;
            const rivals = replaces ? [queued.target.result, ...sameKey] : [inPlace];
            if (rivals.some((record) => record?.queued_at > entry.queued_at)) return;
            if (!isParked) {
              for (const record of sameKey) {
                if (!(record.queued_at < entry.queued_at)) continue;
                if (replaces) parked.delete(record.id);
                else parked.put({ ...record, superseded: true });
              }
              entries.put(entry);
            } else if (queued.target.result?.queued_at > entry.queued_at) parked.put({ ...entry, superseded: true });
            else parked.put(entry);
          };
        };
      });
    }

    // Deletes the old record while it still reads as `read`. Resolves with what an old tab has saved there since.
    function deleteUnchanged(db, store, key, read) {
      return new Promise((resolve, reject) => {
        const tx = db.transaction(store, "readwrite");
        const old = tx.objectStore(store);
        let newer;
        old.get(key).onsuccess = (event) => {
          const record = event.target.result;
          if (record === undefined) return;
          if (JSON.stringify(record) === read) old.delete(key);
          else newer = record;
        };
        tx.oncomplete = () => resolve(newer);
        tx.onerror = () => reject(tx.error);
        tx.onabort = () => reject(tx.error);
      });
    }

    async function importStore(db, store, isParked, convert) {
      if (!store || !db.objectStoreNames.contains(store)) return;
      const read = db.transaction(store).objectStore(store);
      const [keys, records] = await Promise.all([request(read.getAllKeys()), request(read.getAll())]);
      const age = (r) => r.seq ?? millis(r.queuedAt ?? r.queued_at);
      const rows = records.map((record, i) => ({ record, key: keys[i] })).sort((a, b) => age(a.record) - age(b.record));
      for (const [index, { record: first, key }] of rows.entries()) {
        let record = first;
        while (record !== undefined) {
          const asRead = JSON.stringify(record); // before `convert`, which may change the object it is given
          let converted;
          try {
            converted = convert(record, { parked: isParked });
          } catch (error) {
            console.error(`${name} queue: could not convert an old entry; it stays where it was`, error);
            break;
          }
          if (converted) {
            const id = String(converted.id ?? record.id);
            // Numbered below every new entry: whatever was already waiting goes first.
            const entry = {
              seen: [], label: "", queued_on: localDay(),
              ...(isParked ? { error: "The server refused it.", retry: true } : {}), ...converted,
              queued_at: millis(converted.queued_at), // the marks do arithmetic on it
              id, key: `${converted.kind}:${id}`, seq: index - 1e9 - (isParked ? 1e9 : 0), claimed: false, attempted: true,
            };
            await importEntry(entry, isParked);
          }
          // Only after the new store has committed: a page killed between the two imports it again under the same id.
          record = await deleteUnchanged(db, store, key, asRead);
        }
      }
    }

    async function importLegacy() {
      for (const source of legacy) {
        try {
          const db = await openExisting(source.database);
          if (!db) continue;
          db.onversionchange = () => db.close();
          await importStore(db, source.parked, true, source.convert);
          await importStore(db, source.queue, false, source.convert);
          let left = 0;
          for (const store of db.objectStoreNames) left += await request(db.transaction(store).objectStore(store).count());
          db.close();
          // A tab with old code may hold the database open: the delete then waits for it, or for the next load.
          if (!left && !source.keepDatabase) indexedDB.deleteDatabase(source.database);
        } catch (error) {
          console.error(`${name} queue: could not import ${source.database}; trying again on the next load`, error);
        }
      }
    }

    const ready = legacy.length
      ? navigator.locks.request(lockName, importLegacy).catch((error) => console.error(`${name} queue: import failed`, error))
      : Promise.resolve();
    const recalled = keepSent ? recall() : null;

    // --- the "will sync" toast -------------------------------------------------------------------

    const waitingText = (what) => `${what} It will sync ${loggedOut ? "after you log in" : "when connected"}.`;

    // Closes the toast of the entry with `id`: it no longer waits.
    function dropNotice(id) {
      if (waitingNotice?.id !== id) return;
      window.ui?.dismiss(waitingNotice.toast);
      waitingNotice = null;
    }

    // An entry stopped waiting here (sent, refused, replaced or taken back): its toast closes, in any tab.
    function left(id) {
      dropNotice(id);
      tabs.postMessage({ left: id });
    }

    // The toast follows a login pause, as the count line does.
    function rewordNotice() {
      if (!waitingNotice) return;
      const line = waitingNotice.toast.querySelector(".toast-text");
      const text = waitingText(waitingNotice.what);
      if (line.textContent !== text) line.textContent = text;
    }

    // A write still waiting after SHOW_AFTER, or known to be queued before that, says so, with an Undo. Not over a
    // confirmation made since the write: that one keeps its Undo, and the write has its mark's Remove.
    async function announce(adding, id, what, takeBack) {
      const order = ++announced;
      const before = confirmation();
      const result = await Promise.race([adding, new Promise((resolve) => setTimeout(resolve, SHOW_AFTER, null))]);
      if (result && result.status !== "queued") return;
      const entry = (await list()).find((waiting) => waiting.id === id);
      if (!entry) return; // sent, replaced or taken back meanwhile
      const showing = confirmation();
      // An earlier write's toast is not newer than this write, whenever it appeared.
      if (showing && showing !== before && !(showing.queuedOrder < order)) return;
      const onClick = () => {
        Promise.resolve()
          .then(() => (takeBack ? takeBack(entry) : undo(entry.id)))
          .catch((error) => {
            console.error(`${name} queue: could not undo the write`, error);
            notify("Could not undo that. The change is still waiting.", { error: true });
          });
      };
      const toast = notify(waitingText(what), { actions: [{ label: "Undo", secondary: true, onClick }] });
      if (!toast) return;
      toast.queuedOrder = order;
      waitingNotice = { id, toast, what };
    }

    // --- painting --------------------------------------------------------------------------------

    function showCount(entries) {
      const line = document.getElementById("queue-status");
      if (!line) return;
      const count = entries.length;
      if (!entries.some((entry) => Date.now() - waitingSince(entry) >= SHOW_AFTER)) {
        line.hidden = true;
        line.textContent = "";
        return;
      }
      const what = count === 1 ? "1 change" : `${count} changes`;
      const state = loggedOut ? "will sync after you log in" : `${count === 1 ? "is" : "are"} waiting to sync`;
      const text = `${what} ${state}.${statusNote ? ` ${statusNote}` : ""}`;
      line.hidden = false;
      if (line.textContent !== text) line.textContent = text;
    }

    // Repaints once the youngest entry has waited long enough to be shown.
    function scheduleShow(entries) {
      clearTimeout(showTimer);
      const waits = entries.map((entry) => waitingSince(entry) + SHOW_AFTER - Date.now()).filter((wait) => wait > 0);
      if (waits.length) showTimer = setTimeout(repaint, Math.min(...waits));
    }

    // What follows the waiting entries besides the app's own marks.
    function showWaiting(entries) {
      rewordNotice();
      showCount(entries);
      scheduleShow(entries);
    }

    async function updateCount() {
      try {
        showWaiting(await list());
      } catch (error) {
        console.error(`${name} queue: could not count the queue`, error);
      }
    }

    async function repaint() {
      let stored;
      try {
        stored = await readAll();
      } catch (error) {
        console.error(`${name} queue: could not read the queue`, error);
        return;
      }
      // A held entry still in the queue (its removal not committed yet) is painted as sent only; one with a
      // later write waiting under its key is not painted, and comes back if that write is taken back.
      const waiting = stored.entries.filter((entry) => held.get(entry.key)?.id !== entry.id);
      const keys = new Set(waiting.map((entry) => entry.key));
      const sent = [...held.values()].filter((entry) => !keys.has(entry.key))
        .map((entry) => ({ ...entry, sent: true, stale: unshown.has(entry.id) }));
      const focused = document.activeElement?.dataset?.queueRemove || swappedFrom;
      const draw = () => {
        try {
          paint?.([...sent, ...waiting], stored.parked);
        } catch (error) {
          console.error(`${name} queue: paint failed`, error);
        }
        showWaiting(waiting);
        if (focused) refocus(focused);
      };
      // A control this takes away for good, such as the Remove button of a mark that goes, leaves its row focused.
      if (window.ui?.keepFocus) window.ui.keepFocus(draw);
      else draw();
      scheduleRedraw();
    }

    // --- sending ---------------------------------------------------------------------------------

    function send(entry, keepalive) {
      const kind = kinds[entry.kind];
      return outboxSync.postWithDeadline(
        kind.url,
        {
          credentials: "same-origin",
          keepalive,
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ client_id: entry.id, ...kind.body(entry) }),
        },
        (response) => response.json().catch(() => null),
      );
    }

    const isRefusal = (status) => status >= 400 && status < 500 && status !== 401 && status !== 408 && status !== 429;

    // A refusal: dropped when the form that sent it is still waiting, else kept for the parked toast. True
    // when it was kept.
    async function park(entry, refusal) {
      const formOpen = forms.get(entry.id)?.isConnected;
      await ifCurrent(entry.key, entry.id, (entries, record, parked) => {
        entries.delete(entry.key);
        if (!formOpen) parked.put({ ...record, ...refusal, claimed: false, attempted: false });
      });
      left(entry.id);
      return !formOpen;
    }

    // One pass over the queue, oldest first, by one tab at a time. A retryable failure ends the pass and keeps
    // that entry and the rest; outbox-sync.js retries on its schedule.
    async function flush(pass) {
      await ready;
      await Promise.all([...writes]);
      const sent = [];
      let parkedAny = false;
      let stale = false; // a row control's write was refused: the page may show what the server no longer holds
      const result = await navigator.locks.request(lockName, async () => {
        for (const listed of await list()) {
          if (!pass.canContinue()) break;
          let entry;
          // Marked attempted before the request leaves: from here on the server may hold this value.
          const claimed = await ifCurrent(listed.key, listed.id, (entries, record) => {
            entry = { ...record, claimed: true, attempted: true };
            entries.put(entry);
          });
          if (!claimed) continue; // replaced or removed since the pass read it
          const release = () => ifCurrent(entry.key, entry.id, (entries, record) => entries.put({ ...record, claimed: false }));
          if (!kinds[entry.kind]) {
            stale = (await park(entry, { error: "This version of the app can't send it.", retry: false })) || stale;
            parkedAny = true;
            continue;
          }
          let response;
          let body;
          try {
            ({ response, body } = await send(entry, pass.hidden));
          } catch {
            await release();
            break; // network error or deadline
          }
          if (response.status === 401 || response.redirected) {
            await release();
            loggedOut = true;
            return "login";
          }
          loggedOut = false;
          if (response.ok && body?.ok === true) {
            const value = kinds[entry.kind].value?.(entry);
            acknowledged.set(entry.key, value);
            // Held before it leaves the queue, so a repaint in between cannot lose it from the page.
            const kept = keepSent ? { ...entry, claimed: false, sent_at: Date.now() } : undefined;
            if (kept) await hold(kept);
            tabs.postMessage({ key: entry.key, value, sent: kept });
            await ifCurrent(entry.key, entry.id, (entries) => entries.delete(entry.key));
            left(entry.id); // not only after the pass: a later entry may hold that for a while
            outcomes.set(entry.id, { status: "sent", body });
            sent.push({ entry, body });
            continue;
          }
          if (isRefusal(response.status)) {
            const refusal = {
              error: typeof body?.error === "string" ? body.error : `The server refused it (error ${response.status}).`,
              code: body?.code,
              current: body?.current,
              retry: body?.retry !== false,
            };
            stale = (await park(entry, refusal)) || stale;
            outcomes.set(entry.id, { status: "refused", body, error: refusal.error, code: refusal.code });
            parkedAny = true;
            continue;
          }
          await release();
          break; // 408, 429, 5xx or an answer that says neither yes nor no
        }
        return undefined;
      });
      if (sent.length || parkedAny) {
        tabs.postMessage({ done: true });
        afterPass(sent, parkedAny, stale);
      }
      return result;
    }

    // Outside the lock: the app may refetch the page before the marks are redrawn.
    async function afterPass(sent, parkedAny, stale) {
      // Held entries take the place of their "queued" marks, and their Remove buttons, before the refetch.
      if (keepSent && sent.length) await repaint();
      // `synced` refetches, so a refusal in the same pass needs no more. With `keepSent` and no `synced`,
      // `refresh` is the redraw.
      if (sent.length && (synced || !keepSent)) await redraw(() => synced?.(sent), "sending");
      else if (sent.length || stale) await redraw(() => refresh?.(), "sending");
      await repaint();
      if (parkedAny) await showParked();
    }

    // Another tab sent or parked entries, some of them perhaps this tab's own, or removed or requeued a parked one.
    tabs.onmessage = async ({ data }) => {
      if (data.left) {
        dropNotice(data.left);
        return;
      }
      if (data.dropped) {
        await repaint(); // `paint` draws the parked entries too
        if (parkedToast?.isConnected) showParked(); // not one the user has closed
        return;
      }
      if (!data.done) {
        acknowledged.set(data.key, data.value);
        if (keepSent && data.sent) holdHere(data.sent);
        return;
      }
      if (keepSent) await repaint();
      await redraw(() => refresh?.(), "another tab sent");
      await repaint();
    };

    const sync = outboxSync.create({
      name,
      // Wait for writes still being stored: offline, outbox-sync.js skips flush and reads only this count.
      pending: async () => {
        await ready;
        await Promise.all([...writes]);
        return (await list()).length;
      },
      flush,
      onLoginExpired: () => notify(LOGIN_MESSAGE, { error: true, sticky: true }),
    });

    // --- parked entries --------------------------------------------------------------------------

    function dropToast() {
      if (parkedToast) window.ui?.dismiss(parkedToast);
      parkedToast = null;
    }

    // Retry and Keep mine. Nothing goes back when a newer entry holds the key.
    async function requeue(id, keepMine) {
      await transact("readwrite", (entries, parked) => {
        parked.get(id).onsuccess = (event) => {
          const record = event.target.result;
          if (!record) return;
          parked.delete(id);
          if (record.superseded) return;
          entries.get(record.key).onsuccess = (queued) => {
            if (queued.target.result) return;
            const { error, code, current, retry, ...entry } = record;
            if (keepMine) entry.seen = [current];
            // It was not waiting while parked, so its delay starts again.
            withNextSeq(entries, parked, (seq) => {
              entries.put({ ...entry, seq, waiting_since: Date.now(), claimed: false, attempted: false });
            });
          };
        };
      });
      tabs.postMessage({ dropped: true });
      await repaint();
      await showParked();
      sync.request({ resume: true });
    }

    async function discard(id) {
      await transact("readwrite", (entries, parked) => { parked.delete(id); });
      tabs.postMessage({ dropped: true });
      await repaint();
      await showParked();
    }

    // One sticky toast, the oldest refusal first.
    async function showParked() {
      let stored;
      try {
        stored = await readAll();
      } catch (error) {
        console.error(`${name} queue: could not read the refused changes`, error);
        return;
      }
      dropToast();
      const entry = stored.parked[0];
      if (!entry) return;
      const count = stored.parked.length;
      const typed = kinds[entry.kind]?.typed?.(entry);
      const message = `${count > 1 ? `1 of ${count}. ` : ""}${entry.label || "A change"} was not saved.` +
        `${typed ? ` You entered ${typed}.` : ""} ${entry.error}`;
      const act = (work) => () => {
        parkedToast = null;
        work().catch((error) => console.error(`${name} queue: could not update a refused change`, error));
      };
      const actions = [];
      const replaced = entry.superseded || stored.entries.some((queued) => queued.key === entry.key);
      if (entry.retry && !replaced) {
        const keepMine = entry.code === "changed";
        actions.push({ label: keepMine ? "Keep mine" : "Retry", onClick: act(() => requeue(entry.id, keepMine)) });
      }
      actions.push({ label: "Discard", secondary: true, onClick: act(() => discard(entry.id)) });
      parkedToast = notify(message, { error: true, sticky: true, actions });
    }

    // --- the app's calls -------------------------------------------------------------------------

    // Stores the write, replacing any waiting one under its key, then tries to send it. The promise it returns has
    // `stored`, which settles as soon as the device holds the write (or cannot). `waiting`, what happened, asks for
    // the "will sync" toast; `undo` replaces that toast's `queue.undo(entry.id)`.
    function add({ kind, key, data = {}, seen = [], label = "", urgent = false, form = null, waiting = "",
      undo: takeBack = null }) {
      const id = uuid();
      const entry = { id, kind, key, data, seen, label, queued_at: Date.now(), queued_on: localDay() };
      if (form) forms.set(id, form);
      let dropped = false; // this write took a parked one with it
      let replaced; // the id of the waiting one it took over from
      const put = () => transact("readwrite", (entries, parked) => {
        withNextSeq(entries, parked, (seq, queued, refusals) => {
          const old = queued.find((record) => record.key === key);
          replaced = old?.id;
          entry.waiting_since = waitingSince(old ?? entry); // a replaced write's mark must not blink
          if (old) entry.seen = handedOn(old);
          else {
            const value = acknowledged.get(key);
            if (value !== undefined) entry.seen = [...new Set([...seen, value])];
          }
          for (const record of refusals) {
            if (record.key !== key) continue;
            if (!kinds[kind]?.replaces) parked.put({ ...record, superseded: true });
            else {
              parked.delete(record.id);
              dropped = true;
            }
          }
          entries.put({ ...entry, seq, claimed: false, attempted: false });
        });
      });
      // What an earlier document sent counts in `seen`, so it is read first.
      const write = recalled ? recalled.then(put) : put();
      const stored = write.then(() => true, (error) => {
        console.error(`${name} queue: could not store the write`, error);
        return false;
      });
      writes.add(stored);
      stored.then(() => writes.delete(stored));
      // What `add` resolves with: the answer, when one comes before the pass it asked for ends.
      const settle = async () => {
        try {
          if (!(await stored)) {
            notify(SAVE_FAILED, { error: true, sticky: true });
            return { status: "failed" };
          }
          if (replaced) left(replaced);
          repaint();
          if (dropped) {
            showParked(); // its toast closes, or shows the next one
            tabs.postMessage({ dropped: true });
          }
          await sync.request({ hidden: urgent });
          const after = await readAll();
          const outcome = outcomes.get(id);
          if (outcome) return outcome;
          // Another tab sent it, or a newer add replaced it: the store says which.
          const refusal = after.parked.find((record) => record.id === id);
          if (refusal) return { status: "refused", error: refusal.error, code: refusal.code };
          return { status: after.entries.some((record) => record.key === key) ? "queued" : "sent" };
        } finally {
          forms.delete(id);
          outcomes.delete(id);
        }
      };
      const result = settle();
      result.stored = stored;
      if (waiting) {
        announce(result, id, waiting, takeBack)
          .catch((error) => console.error(`${name} queue: could not say that the write is waiting`, error));
      }
      return result;
    }

    // Takes an entry out of the queue and resolves with it; null when it is being sent or is gone. `wait` lets the
    // pass that is sending it end first, and gets in before the next one. `undoing` leaves in its place what the
    // kind's `undone` names, in the same transaction: an app killed here loses neither.
    async function take(id, { wait = false, undoing = false } = {}) {
      const removed = await navigator.locks.request(lockName, { ifAvailable: !wait }, (lock) =>
        transact("readwrite", (entries, parked, done) => {
          entries.getAll().onsuccess = (event) => {
            const record = event.target.result.find((r) => r.id === id);
            // With the lock free nothing is being sent, so a claimed mark is left over from a page killed mid-send.
            if (!record || (record.claimed && lock === null)) { done(null); return; }
            const left = undoing ? kinds[record.kind]?.undone?.(record) : null;
            if (left) {
              entries.put({
                id: uuid(), kind: record.kind, key: record.key, data: left.data, seen: handedOn(record),
                label: left.label ?? record.label, queued_at: Date.now(), queued_on: localDay(), seq: record.seq,
                waiting_since: waitingSince(record), claimed: false, attempted: false,
              });
            } else entries.delete(record.key);
            done(record);
          };
        }));
      if (!removed) return null;
      outcomes.set(id, { status: "removed" });
      left(id);
      await repaint();
      return removed;
    }

    const remove = async (id) => (await take(id)) !== null;

    // The Remove button, and an app's own Undo of a waiting write. Says so when it is too late. After a request
    // that may have reached the server, shows what the server holds.
    async function undo(id) {
      let removed = await take(id, { undoing: true });
      if (!removed) {
        if (!(await list()).some((entry) => entry.id === id)) {
          notify("That change is no longer waiting.");
          await repaint();
          return false;
        }
        removed = await take(id, { wait: true, undoing: true });
        if (!removed) {
          // A refused write has its own toast.
          if (!(await readAll()).parked.some((entry) => entry.id === id)) notify("Already sent.");
          return false;
        }
      }
      if (removed.attempted) {
        if (keepSent) redraw(refresh, "removing a change").then(repaint);
        else (refresh ?? (() => location.reload()))();
      }
      if (kinds[removed.kind]?.undone) sync.request(); // what it left may be sendable now
      return true;
    }

    // The parked entries, oldest first.
    const refused = async () => (await readAll()).parked;

    async function flushAll() {
      await ready;
      await sync.request({ resume: true }); // the user's own action: they may have logged in again elsewhere
      return (await list()).length === 0;
    }

    window.addEventListener("outbox:state", (event) => {
      if (event.detail.name === name && event.detail.state !== "running") updateCount();
    });
    document.addEventListener("htmx:afterSettle", repaint);
    if (keepSent) {
      window.addEventListener("online", retryRedraw);
      document.addEventListener("visibilitychange", retryRedraw);
    }
    const load = () => {
      const painted = ready.then(() => recalled).then(repaint);
      painted.then(showParked);
      // A page that loads may be an old copy without what an earlier one sent.
      if (keepSent) painted.then(retryRedraw);
    };
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", load, { once: true });
    else load();

    queues.push({ list, undo, repaint });
    return { add, remove, undo, list, refused, flush: flushAll, shown };
  }

  // Anything the user does after the swap means they have moved on.
  for (const type of ["keydown", "pointerdown"]) document.addEventListener(type, () => { swappedFrom = ""; }, true);

  document.addEventListener("htmx:beforeSwap", ({ detail }) => {
    const active = document.activeElement;
    if (detail.shouldSwap && detail.target?.contains(active)) swappedFrom = active.dataset?.queueRemove || swappedFrom;
  });

  document.addEventListener("click", async (event) => {
    const button = event.target.closest?.("[data-queue-remove]");
    if (!button) return;
    event.preventDefault();
    // A request in flight can hold the tap for its whole deadline. Not `disabled`, which would drop the focus.
    if (button.getAttribute("aria-disabled") === "true") return;
    button.setAttribute("aria-disabled", "true");
    const id = button.dataset.queueRemove;
    for (const queue of queues) {
      if ((await queue.list()).some((entry) => entry.id === id)) {
        await queue.undo(id);
        return;
      }
    }
    // Sent, or taken back in another tab, and the mark not redrawn yet: it must not look removed by this tap.
    notify("That change is no longer waiting.");
    for (const queue of queues) queue.repaint();
  });

  window.writeQueue = { create, badge };
})();
