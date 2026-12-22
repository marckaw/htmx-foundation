"use strict";

// The page path of an app's service worker. Load it with importScripts("/static/js/sw-pages.js?v=<version>"), then call
// handle(event) first in the fetch listener; it returns false for everything that is not its business.
//
// Full page loads are network-first with a time limit: a response within boundMs is served; at the limit the cached
// copy is served if there is one, else the worker keeps waiting. A network error serves the cached copy, else the
// offline page. The fetch always finishes in the background and refreshes the cache, which holds only ok,
// non-redirected responses. Other requests, htmx's included, are left to the network.
self.foundationPages = {
  create({cacheName, offlineUrl, boundMs = 3000, ignoreParams = [], skip = () => false, store = null}) {
    const put = store || (async (request, response) => (await caches.open(cacheName)).put(request, response));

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
      const key = (await cache.keys()).filter((stored) => strip(stored.url) === wanted).at(-1);
      return key && cache.match(key);
    }

    // A broken cache must not cost the network response.
    const cached = (request) => lookup(request).catch(() => undefined);

    async function respond(request, network) {
      let timer;
      const limit = new Promise((resolve) => { timer = setTimeout(resolve, boundMs); });
      try {
        const first = await Promise.race([network, limit]);  // undefined: the limit passed first
        return first || (await cached(request)) || (await network);
      } catch (error) {
        return (await cached(request)) || (await caches.match(offlineUrl)) || Response.error();
      } finally {
        clearTimeout(timer);
      }
    }

    return {
      handle(event) {
        const request = event.request;
        if (request.method !== "GET" || request.mode !== "navigate") return false;
        const url = new URL(request.url);
        if (url.origin !== self.location.origin || skip(url)) return false;
        const network = fetch(request);
        // This reaction is registered before respond() reads the response, so the clone is taken from an unused body.
        event.waitUntil(network.then((fresh) => {
          if (fresh.ok && !fresh.redirected) return put(request, fresh.clone());
        }, () => {}).catch((error) => console.warn("Page cache update failed", error)));
        event.respondWith(respond(request, network));
        return true;
      },
    };
  },
};
