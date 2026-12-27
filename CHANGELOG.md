# Changelog

## v0.16.1 - 2026-12-27

- **Behavior change**, `saving.js`: a send whose answer the page didn't hear, because the user left it, is taken up by the next page in view, under the same `client_id`, until 30 seconds after the press (`limits.total`). It shows there like any send, and a form refilled with it clears once it is saved. Before, the next page said "Not saved" and sent nothing, also where the server had saved it. Opened after the 30 seconds nothing changes: "Not saved", with Try again. An app needs no code change, but its tests of a page closed during a send do.
- `saving.js`: a value sent as its page was left (`keepalive: true`) is no longer lost when the server is away. The browser drops an IndexedDB write whose page has gone; the entry now stands in `localStorage` until IndexedDB has it. This also covers a press followed at once by leaving.
- `saving.js`: a `keepalive` send that fails on a page that stays is retried when the page is back in view, until the 30 seconds are up. Before, it was one attempt.
- `saving.js`: attempts under one key no longer overlap between tabs, and a tab sends no entry that another has settled or replaced.
- `saving.js`: Back to a page left during a send no longer shows the sent text again in an empty form.
- `saving.js`: a send that the next page goes on with and the server refuses stays on the device as "Not saved: the server refused it", for its own page to show, beside the toast with the error.
- `ui.js`: when several writes under the connection check fail, each keeps its own "Not saved" toast and Try again. Before, a second one with the same words took the first away, so one unsaved change went unmentioned.
- `saving.js`: the toast of a refused save or tap now stays until it is closed. Before, the next successful request cleared it, so an app that redraws after a refusal showed the reason for a moment only.

## v0.16.0 - 2026-12-26

**Incompatible:** the offline write queue is gone. A save that can't reach the server is retried while the page is open, then the user is told; nothing is queued or sent later. Old queue databases on a device are neither read nor deleted, so open each app online once on every device before the upgrade is deployed.

- Removed: `js/write-queue.js`, `js/outbox-sync.js` and the shell's `#queue-status` line. Remove their precache entries and script tags; `check` reports them.
- New `js/saving.js`, global `saving` (README, "Saving"): `form`, `tap`, `send`, `unsaved`, `idle`, with `saved`, `refused` and `discarded` callbacks. Typed text is kept in IndexedDB until it is saved, refused or discarded, or a tap replaces it under its key. The shell has a new `#save-status` line for entries of other pages.
- `ui.js`: every plain `POST` form and every htmx request other than GET that the user starts now waits for `GET /healthz` to answer, so **each app needs `/healthz` without a login**. An `htmx.ajax` POST of the app's own now resolves before its request is sent: wait for `htmx:afterRequest` instead.
- `ui.js`: `ui.refetch(url, {wait: true})` tries again until the region has redrawn.
- `ui.js`: `notify` takes `close: false`; a `sticky` confirmation neither fades nor gives way to the next one.
- New `htmx_foundation.responses` (README, "Server answers"): the htmx and login-return helpers the apps each copied, plus `logged_out_response`.
- `sw-pages.js`: a page served from the cache is marked, and `ui.js` shows "Saved copy from ..." in the shell's new `#saved-copy`. A plain form's POST that loses its connection leaves the user on the form, with a message: **call `pages.handle(event)` before the worker returns for methods other than GET**. `/healthz` is never answered from a cache.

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
