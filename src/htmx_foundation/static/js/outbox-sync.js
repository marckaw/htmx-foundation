// Shared outbox scheduling. The app owns its queue storage, payloads,
// acknowledgement rules and rejection UI; this file owns only *when* a replay
// pass runs:
// - Passes are serialized. A request during a pass marks another pass, so a
//   write committed after the pass read its queue is not overlooked.
// - Load, natural `online` and foregrounding request a pass and lift a login
//   pause; committed writes and timer ticks request one without lifting it.
//   A pass already out when the pause is lifted does not set it again: its
//   "login" may date from before, so another pass runs and decides.
// - While entries remain, a visible page retries after 5, 10, 20, then 30 s
//   (capped), including while navigator.onLine is false, so a missed `online`
//   callback cannot strand the queue. Hidden pages stop the timer; an empty
//   queue resets the delay and stops it.
// - postWithDeadline bounds a request, including reading its body, at 10 s.
//
// Usage (create at or after DOMContentLoaded: this script is deferred):
//   const sync = outboxSync.create({
//     name: "budget",
//     pending: async () => (await getQueuedEvents(STORE)).length,
//     flush: async (pass) => {
//       for (const record of await getQueuedEvents(STORE)) {
//         if (!pass.canContinue()) break;
//         ...post with outboxSync.postWithDeadline; on 401 return "login"...
//       }
//     },
//     onLoginExpired: () => ui.notify("You're logged out — log in to sync."),
//   });
//   // after each committed queue write:
//   sync.request();
//
// flush runs only while the page is visible, online and not login-paused. The
// exception is request({hidden: true}), for a write made as the page is being
// hidden: one pass runs regardless of visibility, with pass.hidden true (send
// with keepalive), and no timer is started while the page stays hidden. It
// returns "login" when the session has expired; any other value means the pass
// is over (entries left behind are retried on the schedule). A throw from flush
// or pending is logged and ends scheduling until the next trigger.
//
// Every state change dispatches `outbox:state` on window with
// {name, state, pending, delay}, where state is running, idle, scheduled,
// hidden, login-paused or error; lifecycle diagnostics record it.
(function () {
  "use strict";

  const FIRST_DELAY = 5000;
  const MAX_DELAY = 30000;
  const POST_DEADLINE = 10000;

  // Resolves to {response, body}; `read(response)` runs inside the deadline.
  // Rejects on network failure, on the deadline (AbortError) or if read throws.
  async function postWithDeadline(url, init = {}, read = null, timeout = POST_DEADLINE) {
    const controller = new AbortController();
    const deadline = setTimeout(() => controller.abort(), timeout);
    try {
      const response = await fetch(url, { method: "POST", ...init, signal: controller.signal });
      const body = read ? await read(response) : undefined;
      return { response, body };
    } finally {
      clearTimeout(deadline);
    }
  }

  function create({ name, flush, pending, onLoginExpired = null }) {
    let running = null;
    let requested = false;
    let timer = null;
    let delay = FIRST_DELAY;
    let loginPaused = false;
    let loginNoticeShown = false;
    let resumed = false; // the pause was lifted while the running flush was out
    let lastPending = null;
    let hiddenAsked = false; // a request({hidden: true}) no pass has taken yet
    let forced = false; // the running pass is one

    const blocked = () => loginPaused || (document.hidden && !hiddenAsked);
    const pass = {
      canContinue: () => (forced || !document.hidden) && !loginPaused && navigator.onLine,
      get hidden() { return forced; },
    };

    function state() {
      return { running: running !== null, requested, scheduled: timer !== null, delay, loginPaused, pending: lastPending };
    }

    function emit(phase) {
      window.dispatchEvent(new CustomEvent("outbox:state", {
        detail: { name, state: phase, pending: lastPending, delay },
      }));
    }

    function stopTimer() {
      clearTimeout(timer);
      timer = null;
    }

    function pauseForLogin() {
      loginPaused = true;
      if (!loginNoticeShown) {
        loginNoticeShown = true; // one notice per loaded document
        try { onLoginExpired?.(); } catch (error) { console.error(`${name} outbox: login notice failed`, error); }
      }
    }

    async function run() {
      emit("running");
      let failed = false;
      try {
        do {
          requested = false;
          resumed = false;
          const runnable = !blocked();
          forced = hiddenAsked;
          hiddenAsked = false;
          if (navigator.onLine && runnable) {
            if ((await flush(pass)) === "login" && !resumed) pauseForLogin();
          }
          lastPending = await pending();
        } while (requested && !blocked());
      } catch (error) {
        failed = true;
        console.error(`${name} outbox: could not read or replay the queue`, error);
      } finally {
        // Synchronous with the loop's last check: a request from here on
        // starts a new pass instead of joining one that has already decided.
        running = null;
        forced = false;
        hiddenAsked = false;
      }
      if (failed) {
        emit("error");
      } else if (!lastPending) {
        delay = FIRST_DELAY;
        emit("idle");
      } else if (loginPaused) {
        emit("login-paused");
      } else if (document.hidden) {
        emit("hidden");
      } else {
        timer = setTimeout(() => { timer = null; request(); }, delay);
        emit("scheduled");
        delay = Math.min(delay * 2, MAX_DELAY);
      }
      return state();
    }

    // Resolves to state() once the pass this request joined or started ends;
    // at once while hidden or login-paused.
    function request({ resume = false, hidden = false } = {}) {
      if (resume) {
        loginPaused = false;
        resumed = true;
        delay = FIRST_DELAY;
      }
      requested = true;
      if (hidden) hiddenAsked = true;
      stopTimer();
      if (running) return running;
      if (blocked()) {
        hiddenAsked = false;
        emit(loginPaused ? "login-paused" : "hidden");
        return Promise.resolve(state());
      }
      running = Promise.resolve().then(run);
      return running;
    }

    window.addEventListener("online", () => request({ resume: true }));
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) stopTimer();
      else request({ resume: true });
    });
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", () => request({ resume: true }), { once: true });
    } else {
      queueMicrotask(() => request({ resume: true }));
    }

    return { request, state };
  }

  window.outboxSync = { create, postWithDeadline, FIRST_DELAY, MAX_DELAY, POST_DEADLINE };
})();
