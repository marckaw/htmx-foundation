"use strict";

// The page path of an app's service worker. Load it with importScripts("/static/js/sw-pages.js?v=<version>"), then call
// handle(event) first in the fetch listener, before any return for a method other than GET, and warm(event) in the
// message listener; each returns false for everything that is not its business.
//
// Full page loads are network-first with a time limit: a response within boundMs is served; at the limit the cached
// copy is served if there is one, else the worker keeps waiting. A network error serves the cached copy, else the
// offline page. The fetch always finishes in the background and refreshes the cache, which holds only ok,
// non-redirected responses. A page served from the cache is marked as a saved copy (ui.js says so on the page).
// A form's POST that loses its connection, or gets 502 to 504, is answered with nothing, so the browser stays on the
// form, and its page is told (ui.js). Other requests, htmx's included, are left to the network. warm() stores pages the
// same way without a visit, when a page asks with warmPages(urls) (pwa-register.js).
// The manifest and /healthz are left to the network in every worker that loads this file: a manifest from the worker's
// cache installs old icons, and a cached /healthz would report a server that is away. Added at load, so it runs before
// the app's own fetch listener and keeps that one from answering.
self.addEventListener("fetch", (event) => {
  if (event.request.destination === "manifest" || new URL(event.request.url).pathname === "/healthz") {
    event.stopImmediatePropagation();
  }
});

self.foundationPages = {
  create({cacheName, offlineUrl, boundMs = 3000, ignoreParams = [], skip = () => false, store = null}) {
    const put = store || (async (request, response) => (await caches.open(cacheName)).put(request, response));

    // Resolves true when the response is one to keep and is stored. Fetches are numbered as they begin: a late response
    // never replaces a copy fetched after it.
    let begun = 0;
    const stored = new Map();
    function keep(request, network) {
      const number = ++begun;
      // This reaction is registered before respond() reads the response, so the clone is taken from an unused body.
      return network.then(async (fresh) => {
        if (!fresh.ok || fresh.redirected) return false;
        if (number > (stored.get(request.url) ?? 0)) {
          stored.set(request.url, number);
          await put(request, fresh.clone());
        }
        return true;
      }, () => false).catch((error) => {
        console.warn("Page cache update failed", error);
        return false;
      });
    }

    const strip = (href) => {
      const url = new URL(href);
      url.hash = "";
      for (const name of ignoreParams) url.searchParams.delete(name);
      return url.href;
    };

    // The exact URL first, then the copy stored last among those that differ only in ignoreParams.
    async function lookup(request) {
      const cache = await caches.open(cacheName);
      const exact = await cache.match(request);
      if (exact || !ignoreParams.length) return exact;
      const wanted = strip(request.url);
      const key = (await cache.keys()).filter((entry) => strip(entry.url) === wanted).at(-1);
      return key && cache.match(key);
    }

    // A broken cache must not cost the network response.
    const cached = (request) => lookup(request).catch(() => undefined);

    // The copy says on <html> when the server sent it; what is stored stays unmarked.
    async function marked(request) {
      const copy = await cached(request);
      if (!copy || !copy.headers.get("Content-Type")?.includes("text/html")) return copy;
      const headers = new Headers(copy.headers);
      headers.delete("Content-Length");
      headers.delete("Content-Encoding");
      const sent = (headers.get("Date") || "").replace(/[&"<>]/g, "");
      const body = (await copy.text()).replace(/<html(?=[\s>])/i, (tag) => `${tag} data-saved-copy="${sent}"`);
      return new Response(body, {status: copy.status, statusText: copy.statusText, headers});
    }

    // No time limit: some saves are slow on purpose.
    async function save(event) {
      try {
        const answer = await fetch(event.request);
        if (answer.status < 502 || answer.status > 504) return answer;
      } catch { /* the connection was lost */ }
      (await sender(event))?.postMessage({type: "pages:lost-save"});
      return new Response(null, {status: 204});
    }

    // The page whose form this is. A navigation may come without a client id: then it is the window at the referrer,
    // the one in use where several show that address.
    async function sender(event) {
      if (event.clientId) return self.clients.get(event.clientId);
      const from = event.request.referrer.split("#")[0];
      const windows = await self.clients.matchAll({type: "window", includeUncontrolled: true});
      const there = windows.filter((client) => client.url.split("#")[0] === from);
      return there.find((client) => client.focused)
        || there.find((client) => client.visibilityState === "visible") || there[0];
    }

    async function respond(request, network) {
      let timer;
      const limit = new Promise((resolve) => { timer = setTimeout(resolve, boundMs); });
      try {
        const first = await Promise.race([network, limit]);  // undefined: the limit passed first
        return first || (await marked(request)) || (await network);
      } catch (error) {
        return (await marked(request)) || (await caches.match(offlineUrl)) || Response.error();
      } finally {
        clearTimeout(timer);
      }
    }

    return {
      handle(event) {
        const request = event.request;
        if (request.mode !== "navigate") return false;
        const url = new URL(request.url);
        if (url.origin !== self.location.origin) return false;
        if (request.method === "POST" && url.pathname !== "/login") {
          event.respondWith(save(event));
          return true;
        }
        if (request.method !== "GET" || skip(url)) return false;
        const network = fetch(request);
        event.waitUntil(keep(request, network));
        event.respondWith(respond(request, network));
        return true;
      },

      warm(event) {
        if (event.data?.type !== "pages:warm") return false;
        event.waitUntil(Promise.all(event.data.urls.map((url) => {
          const request = new Request(url);
          return keep(request, fetch(request));
        })).then((kept) => event.ports[0]?.postMessage(kept.every(Boolean))));
        return true;
      },
    };
  },
};
