# Changelog

## v0.15.0 - 2026-12-26

- `write-queue.js`: new opt-in `keepSent: true`: a sent entry stays on the page, marked "sent", until a redraw of the page succeeds, so a failed refetch no longer makes it vanish. New `queue.shown(since, kinds)` and `window.ui.refetch(url, context)`. To adopt it, see README, "Keeping a sent entry on the page".
- `ui.js`: a background refresh now also waits for a changed `select`, and for a changed checkbox or radio in a form with a submit button. If your own script saves or sets such a field without a new render, put `data-poll-guard="off"` on it, or the refresh stays held back.
- `ui.js`: focus is kept after a dropdown menu action, when a "queued" mark is drawn again and when it goes; new `window.ui.keepFocus(change)` does the same for a page's own change.
- `write-queue.js`: Remove on an entry that was already sent now says so instead of doing nothing.

## v0.14.0 - 2026-12-25

- `write-queue.js`: `add()` takes `waiting` (and `undo`) and shows the "It will sync when connected." toast itself; new `queue.refused()`, also passed to `paint`; Retry, Discard and a `replaces` drop repaint the other open tabs.
- `filter_disclosure`: a swap keeps the panel open or closed as the user left it. The panel has a new id, `filters` (`panel_id=` changes it); check for an element of your own with that id.

## v0.13.0 - 2026-12-25

- `write-queue.js`: `add()`'s promise has `stored`, which says when the device holds the write; a kind with `replaces: true` drops the refused writes a newer one replaces; a replaced write keeps its "queued" mark; importing an old store keeps the order of old entries and never overwrites a later one; `flush()` sends again after a login pause.
- `outbox-sync.js`: a resume asked for while a pass is running is no longer lost when that pass finds the login expired.
- `ui.js`: new `window.ui.unsavedInput()`. When a swap removes the focused control, focus goes to its row or the neighboring row, never to another row's control. Give list rows a stable `id`.
- Toasts: a long message scrolls inside its toast, so the buttons stay on screen. `#request-feedback` now has padding; check an app that restyles it.

## v0.12.0 - 2026-12-24

- New `js/write-queue.js`: a shared offline write queue (README, "Offline write queue"). Writes are stored on the device first, sent when the server is reachable, parked with Retry and Discard when refused, and counted in the shell's new `#queue-status` line.
- `outbox-sync.js`: `request({hidden: true})` runs one pass on a page that is being hidden.
- `pwa-register.js`: `keepPages(urls)` keeps pages fresh in the worker's page cache.
- `ui.js`: a toast with action buttons stays 8 s, and a GET sent with the event `app:refetch` fails without an error message.

## v0.11.1 - 2026-12-24

- Comboboxes keep focus on the first tap, the web app manifest is no longer read stale, and a toast sits above the on-screen keyboard.

## v0.11.0 - 2026-12-22

- Pages can be kept for offline use without a visit: a page calls `warmPages(urls)` (`pwa-register.js`) and the worker, with `pages.warm(event)` in its `message` listener (`sw-pages.js`), fetches and stores them under the same rules as a visited page. It resolves true when all were stored.
- `sw-pages.js`: a response that arrives late no longer replaces a copy fetched after it.

## v0.10.0 - 2026-12-22

- New `js/sw-pages.js`, the page path of a service worker: full page loads are network-first with a 3 s limit, after which the cached copy is served; the late response still refreshes the cache. Redirected and failed responses are not cached, and htmx requests are left to the network. Load it with `importScripts` (README, "PWA rules").

## v0.9.2 - 2026-12-20

- Dropdowns: a menu opened while the on-screen keyboard is up no longer closes at once. A `visualViewport` or window scroll within 300 ms of the menu opening, or of a `visualViewport` resize, re-places the menu instead of closing it; a later scroll still closes it.

## v0.9.1 - 2026-12-07

First public release.
