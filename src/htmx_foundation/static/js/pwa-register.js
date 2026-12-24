// Registers /sw.js, then asks the active worker to control this document when
// it does not. Activation claims the clients that exist at that moment; a
// navigation already in flight commits afterwards and stays uncontrolled
// (a race reproduced in testing). Each app's worker answers the message:
//   self.addEventListener("message", (event) => {
//     if (event.data?.type === "pwa:claim") event.waitUntil(self.clients.claim());
//   });
if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js").catch((error) => {
      console.warn("Service worker registration failed", error);
    });
    navigator.serviceWorker.ready.then((registration) => {
      if (!navigator.serviceWorker.controller) {
        registration.active?.postMessage({ type: "pwa:claim" });
      }
    }).catch((error) => console.warn("Could not request service-worker control", error));
  });
}

// Asks the worker to fetch pages into its page cache without a visit (sw-pages.js, warm), so they open with no signal.
// Resolves true when every page was stored. A worker without warm() never answers: keep nothing waiting on it.
window.warmPages = async (urls) => {
  if (!("serviceWorker" in navigator) || !navigator.onLine) return false;
  const { active } = await navigator.serviceWorker.ready;
  return new Promise((resolve) => {
    const { port1, port2 } = new MessageChannel();
    port1.onmessage = (event) => resolve(event.data);
    active.postMessage({ type: "pages:warm", urls }, [port2]);
  });
};

// Keeps the given pages fresh in the worker's page cache: warmed after load at most hourly, and again whenever a new
// worker takes over, because its page cache starts empty. The time is stored only when every page was stored (a
// logged-out fetch is redirected to the login page, which the worker does not cache).
window.keepPages = (urls) => {
  if (!("serviceWorker" in navigator)) return;
  const key = `pwa:kept-at:${urls.join(" ")}`;
  const hour = 60 * 60 * 1000;
  const warm = async (always) => {
    if (!navigator.onLine || !navigator.serviceWorker.controller) return; // without a worker nothing is cached
    let last = 0;
    try { last = Number(localStorage.getItem(key)) || 0; } catch { return; }
    const now = Date.now();
    if (!always && now >= last && now - last < hour) return; // a time in the future (clock set back) refetches
    if (!(await window.warmPages(urls))) return;
    try { localStorage.setItem(key, String(now)); } catch { /* private mode: warmed again next load */ }
  };
  // The first worker taking control counts too: it fires controllerchange with an empty cache.
  navigator.serviceWorker.addEventListener("controllerchange", () => warm(true));
  if (document.readyState === "complete") warm(false);
  else window.addEventListener("load", () => warm(false), { once: true });
};
