# htmx-foundation

CSS, JavaScript and Jinja components for server-rendered web apps built on FastAPI (or any Starlette app), Jinja2 and
[HTMX](https://htmx.org), ready to install as a PWA.

It gives a small family of apps one look and one set of interaction rules without a front-end build: a page shell with a
navigation drawer, a token-based stylesheet, Jinja macros for the common controls, and a few dependency-free scripts that
make HTMX pages behave well on a phone (scroll position kept across swaps and page trips, focus restored, toasts, a
reload after a long absence, outbox scheduling for offline writes). Your app keeps its own palette, layouts and worker.

The package serves the files itself, so upgrading is a version bump, and a command checks that your service worker
still matches.

Requires Python 3.12 or newer. Dependencies: `jinja2`, `starlette`. HTMX is not included; serve your own copy.

```
pip install htmx-foundation
pip install "htmx-foundation[testing]"   # Playwright, for the test helpers
```

## Wire it up

```python
from fastapi import FastAPI
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware
from htmx_foundation import configure_templates, static_files

app = FastAPI()
app.add_middleware(SessionMiddleware, secret_key="change me")

# Your own files first, the package's behind them, from one mount.
app.mount("/static", static_files("app/static"), name="static")

templates = configure_templates(
    Jinja2Templates(directory="app/templates"),
    shell={"app_name": "Notes", "theme_color": "#2e7d4f", "icon_url": "/static/icons/icon-192.png"},
)
```

`static_files(directory)` returns a Starlette `StaticFiles` that serves `directory` first and falls back to the package.
The URLs stay plain: `/static/css/foundation.css`, `/static/js/ui.js`. A file of yours with the same name hides the
packaged one (see "Check in CI"). A manifest is sent with `Cache-Control: no-cache`; if a route of your own serves it,
return `manifest_response(path)` for the same header.

`configure_templates(templates, shell, *, signed_in=session_signed_in)` puts your templates first and the package's
behind them, and adds these globals:

| Global | Value |
| --- | --- |
| `shell` | the shell values (below) |
| `shell_signed_in(request)` | the `signed_in` test the shell uses for its navigation |
| `foundation_version` | the installed version |
| `foundation_asset(path)` | `/static/<path>?v=<version>` |
| `foundation_assets(kind="all")` | the `<link>` and `<script>` tags, `kind` `"css"`, `"js"` or `"all"` |

Shell values (all optional; defaults in `htmx_foundation.DEFAULT_SHELL`; an unknown key raises `ValueError`):

| Key | Default | Used for |
| --- | --- | --- |
| `app_name` | `App` | title and the brand link |
| `theme_color` | `#ffffff` | `<meta name="theme-color">` |
| `manifest_url` | `/manifest.json` | the web app manifest |
| `icon_url` | `/static/icons/icon-192.png` | favicon and Apple touch icon |
| `htmx_url` | `/static/js/htmx.min.js` | your HTMX script |
| `home_url` | `/` | the brand link |
| `logout_url` | `/logout` | the log-out form's action (POST) |

## The shell

```jinja
{% extends "htmx_foundation/shell.html" %}
{% block title %}Notes{% endblock %}
{% block head %}<link rel="stylesheet" href="/static/css/app.css?v=3">{% endblock %}
{% block nav_links %}
  <a href="/notes" class="{{ 'active' if active_tab == 'notes' else '' }}">Notes</a>
  <a href="/settings" class="{{ 'active' if active_tab == 'settings' else '' }}">Settings</a>
{% endblock %}
{% block content %}<h1>Notes</h1>{% endblock %}
```

Blocks: `title`, `head` (your stylesheet and extra tags, after the foundation stylesheet), `body_attrs` (attributes on
`<body>`, each with a leading space, such as ` data-role="viewer"`), `nav_links`, `main_class` (the class of `<main>`),
`content`, and `scripts` (after the toast, before `</body>`; put an offline banner or your own scripts here). The shell
loads the stylesheet, your `head`, htmx, then the foundation scripts, and puts `{{ toast() }}` after `</main>`.

The shell renders the topbar, the drawer (`inert` while closed) and the log-out button only when `signed_in(request)`
is true. The default, `session_signed_in`, reads `request.session["authenticated"]` (set it at login with
`SessionMiddleware`; without a session the page renders signed out). Pass your own test for another scheme:

```python
configure_templates(templates, shell, signed_in=lambda request: request.state.user is not None)
configure_templates(templates, shell, signed_in=lambda request: True)   # the app is behind its own gate
```

Define your palette with CSS custom properties in your own stylesheet. At least `--bg`, `--surface`, `--text`, `--muted`,
`--border`, `--accent`, `--accent-text`, `--danger`, `--warning` and `--success`, for light and dark. Optionally
`--danger-text` (the foreground on a filled danger button).

## Components

Import the macros from `ui/components.html`:

```jinja
{% from "ui/components.html" import badge, notice, field, disclosure, segmented, dropdown, combobox_input,
   pill_nav, filter_disclosure, icon_action, carousel, carousel_slide, toast %}
```

| Macro | Renders |
| --- | --- |
| `badge(text, tone, attrs)` | a compact outlined label; tones `accent`, `success`, `warning`, `danger`, `muted` |
| `notice(text, error, attrs)` | an inline message; renders nothing when empty unless it has an `id` |
| `toast()` | the fixed feedback region the shell includes |
| `field(label, control_id, hint, attrs)` | a labelled form field wrapper (call block) |
| `disclosure(title, attrs, variant, footer)` | a `<details>` panel (call block) with a Done footer; variants `flat`, `section` |
| `segmented(label, options, value, name, attrs)` | exclusive-choice buttons with `aria-pressed` |
| `dropdown(label, attrs, ...)` | a `<details>` menu whose panel stays inside the viewport (call block) |
| `combobox_input(name, value, options, id, attrs, browse)` | an input with suggestions from a `<datalist>` |
| `pill_nav(items, current, label)` | link-based filtering; `items` are `(key, text, href)` |
| `filter_disclosure(count, search, label, ...)` | a visible search plus a folded "Filters & sort (n)" panel (call block); a swap keeps the panel open or closed, by its `panel_id` (default `filters`: one per filter bar on a page) |
| `icon_action(symbol, label, attrs)` | an icon-only button with an accessible label |
| `carousel(id, label)` / `carousel_slide(src, alt, ...)` | a scroll-snap photo strip with a lightbox (both call blocks; slides inside the carousel) |

Macros that take `attrs` render it with Jinja's `xmlattr`. Keep `class`, `type`, `role` and labels, which the macro owns,
out of it.

## Styles

`foundation.css` owns the shell, controls, cards, badges, disclosures, toasts, forms, tables and the vertical rhythm.
Your stylesheet owns the palette and the domain layouts. Rules worth knowing:

- **Spacing is gaps, never margins.** `main` is a flex column with a gap, and so are sections, forms, cards and panels:
  16px between page blocks, 12px inside a section or form, 8px inside a card, 4px between a label and its meta. `h1`-`h6`, `p`, `ul`, `dl`,
  `figure`, `pre` and `hr` have no margin. Put free text in `.prose`. Empty containers (`.badge-list`, `.form-actions`,
  `.card-list`, an empty `.notice`) render nothing and take no gap.
- **Controls share one height system**: 40/32px on desktop, 40/36px on a phone or coarse pointer, inputs matching
  buttons, every tappable control with an invisible 44px hit area. Don't add your own `::before` to buttons, summaries or
  nav links.
- **Buttons**: primary by default; `.secondary`, `.danger`, `.quiet`, `.compact`, `.icon-button`, `.link-button`,
  `.split-button`, and toned outlines `.tone-warning`, `.tone-success`, `.tone-danger`.
- **State language**: a chosen value is filled accent (`aria-pressed="true"`, `[aria-current]`, `.selected`); a current
  or highlighted one is the accent tint `--tint` (`.site-nav a.active`, `.card.is-selected`, `input.row-select:checked`).
- **Layout helpers**: `.section`, `.section-title`, `.eyebrow`, `.stack`, `.stack--tight`, `.card`, `.card--compact`,
  `.card--warning`, `.card--danger`, `.card-grid`, `.auto-grid`, `.card-row`, `.field-row`, `.input-group`,
  `.divided-list`, `.detail-grid`, `.chip`, `.callout`, `.code-block`, `.check-options`, `.slot` (hidden while nothing
  visible is inside), `main.page--wide` (1200px), `.visually-hidden`.
- **Tables** scroll inside `.table-wrap`; `.table--stack` (cells with `data-label`) reflows to cards at 600px. The body
  clips horizontal overflow, so an unwrapped wide table is cut, not scrollable.
- **Dialogs** get base styling; in browsers that support it, an open modal dialog keeps the page behind it from scrolling.
- `.offline-banner` and `.spinner` are shared.

## Scripts

All are dependency-free and use delegated events, so HTMX-replaced fragments need no re-initialization.

- **`ui.js`**
  - Disclosures and dropdowns: Escape closes the nearest open one; a swap keeps any `<details id>` that was open, and a filter panel that was closed stays closed.
    A dropdown that closes with the focus inside its panel (an item chosen, a scroll) hands it to its `summary`, unless
    the page's own script moved it elsewhere first.
  - Toasts: `window.ui.notify(message, {error, undo})`, or a response header `HX-Trigger: {"notify": "Saved"}` (or
    `{"notify": {"value": "Approved", "undo": "/path"}}`; Undo POSTs the path through htmx). Confirmations fade after
    4s; errors stay until dismissed or a later request succeeds. While the on-screen keyboard is up, the toast sits above it.
    A long message scrolls inside its toast, so the buttons stay on screen; where they would squeeze the text, they sit
    below it. A stack of toasts taller than the screen scrolls too.
  - Request feedback: pending state on the triggering control; 4xx responses are not swapped unless the server sets
    `X-UI-Partial: 1` (use it for rendered error partials). A `[data-feedback-scope]` or `[data-request-feedback]`
    region keeps its message inline.
  - A page's own refetch after a change (`htmx.ajax("GET", url, {source, target, event: new Event("app:refetch")})`) fails
    without an error message, as a background refresh does, but the poll guard below never skips it.
  - Scroll anchoring across swaps: it records the screen position of the triggering element's id'd ancestors and
    neighbours, and scrolls by the difference afterwards. After a deletion it anchors on what sits above. Give list items
    stable `id`s. Set `htmx.config.defaultFocusScroll = false`.
  - Focus restoration after a swap: the same control by `id`, else by `data-focus-key` or `name` inside the id'd
    element that held it, so rows may share a key. When the control is gone, or its replacement cannot take focus
    (disabled, hidden, in a closed menu), the row itself takes it; when the swap removed the row, the next row does
    (else the previous one, else the list). Enter then does nothing and Tab goes on from there. A link or button never
    takes it in a row's place. A button, checkbox or radio is found by `name` only with its old `value`, and a dropdown's
    `summary` without any of these by its `aria-label` or text, if only one in the row has it. Give every
    row, and any element with an `id` around a control, an `id` that stays the same across renders: a row without one
    lets a shared key find another row's control.
  - `window.ui.refetch(url, context)`: the page's own refetch of a region, which says whether it redrew ("Keeping a sent
    entry on the page", below). `window.ui.keepFocus(change)`: runs a change of the page's own under the focus rule above.
  - Poll guard: a background refresh (`hx-trigger="every 30s"` or `app:visible from:body`, GET only) is skipped while its
    target holds a focused text field, a `[data-editing]` region or unsent input (a changed text box or `select`,
    or a changed checkbox or radio in a form with a submit button). A `select` or box that htmx has sent holds nothing
    back; one that the page's own script saves or sets stays changed until its region is rendered again. Opt out with
    `data-poll-guard="off"`, on the polling element or around it for the whole region, or on one such field.
    A recipe: `hx-get="/list" hx-trigger="every 30s [document.visibilityState=='visible'], app:visible from:body"
    hx-select="#list" hx-swap="outerHTML"`.
  - History: the htmx history cache is off and a history miss reloads, so Back and Forward always render a whole page.
  - Return position: when a plain link or form leaves a page and the user comes back to it, the tapped control's id'd
    ancestor is put back where it was and its `<details id>` reopened (not a filter panel or dropdown). Links inside
    `.topbar`, `nav`, `.drawer` or `[data-fresh-nav]` open fresh. `window.ui.returning` is true on a restored page. A
    load-time `scrollIntoView` of your own should check it. Don't call `scrollTo` or `scrollIntoView` from click
    handlers, or use `hx-swap` `show:`.
  - Resume reload: a page hidden for 10 minutes or more reloads when it becomes visible again, unless the browser is
    offline, the page did not load as a 200, an element has `data-no-resume-reload`, or a form field was edited. Otherwise
    it fires `app:visible` on `body`.
  - `window.ui.unsavedInput()` is that "edited" check, for an app's own reload or leave guard: true when any `input`,
    `textarea` or `select` on the page, inside a form or not, differs from what it loaded with (hidden fields and buttons
    don't count). A value a script sets counts as an edit.
- **`menu.js`**: the drawer toggle; focus is trapped while open and restored on close; `--topbar-height` is measured, so
  never hard-code the drawer's offset.
- **`combobox.js`**: `input[data-combobox]` with a `<datalist>` (options may carry `label` and `data-meta`) or
  `data-suggest-url` returning JSON `[{value, label?, meta?}]`. Keyboard support, `data-combobox-browse` for a typeable
  dropdown, `data-combobox-multiple=","` for a separated list. It fires `input`, `change` and `combobox:select`; without
  JavaScript the native datalist still works. `combobox_input` renders the input inside its `.combobox` wrapper; a
  hand-written input is wrapped on first focus.
- **`carousel.js`**: the counter, previous and next buttons, thumbnails and the lightbox dialog for `carousel` markup. A
  caption block rendered by `carousel_slide` sits in a `<template>`; listen for `carousel:info` on the dialog to adjust it.
- **`pwa-register.js`**: registers `/sw.js` (your worker, served from the site root) and asks the active worker to claim an uncontrolled page (`pwa:claim`). `warmPages(urls)` asks the worker to keep pages for offline use; `keepPages(urls)` does so after load at most hourly and for each new worker (PWA rules, 4).
- **`outbox-sync.js`**: `outboxSync.create({name, flush, pending, onLoginExpired})` schedules replays of queued offline
  writes: serialized passes, retries at 5/10/20/30 s, pauses while hidden or logged out, a 10 s POST deadline
  (`outboxSync.postWithDeadline`). `request({hidden: true})` runs one pass on a page being hidden (`pass.hidden` is
  true: send with `keepalive`). `write-queue.js` is built on it. Create it at or after `DOMContentLoaded`: the script
  is deferred.
- **`write-queue.js`**: the offline write queue (below).
- **`sw-pages.js`**: not a page script: your service worker loads it for its page path (PWA rules, 4).

## Offline write queue

`write-queue.js` stores a write in IndexedDB first, even when the server is reachable, then sends it as JSON. Create it at or after `DOMContentLoaded`:

```js
const queue = writeQueue.create({
  name: "shop",                       // database "shop-queue"
  kinds: {
    price: {
      url: "/api/price",
      body: (entry) => ({item: entry.data.item, cents: entry.data.cents, seen: entry.seen}),
      value: (entry) => entry.data.cents,              // optional: what `seen` compares
      typed: (entry) => `$${entry.data.cents / 100}`,  // optional: what the refusal toast says was entered
      undone: (entry) => null,                         // optional: {data, label} that stays queued after an undo
      replaces: false,                                 // optional: each write holds the whole record (below)
    },
  },
  paint: (entries, refused) => {},    // draw every queued mark, and any for refused writes
  synced: (results) => {},            // [{entry, body}] after a pass that sent something; may return a promise
  refresh: () => {},                  // optional: refetch (as `app:refetch`, see `ui.js`) after a refusal or a send by another tab; on removing an attempted entry (default reload)
  statusNote: "Totals don't include them.",            // optional, appended to the count line
  keepSent: false,                    // optional: a sent entry stays on the page until a redraw shows it (below)
  legacy: [{database: "shop-outbox", queue: "writes", parked: "failed", keepDatabase: false,
            convert: (record, {parked}) => ({kind: "price", data: {}, label: "..."})}],
});
const adding = queue.add({kind: "price", key: "item:7", data: {item: 7, cents: 250}, seen: [200], label: "Milk"});
await adding.stored;      // the device holds it (false: it could not); a page may navigate now
await adding;             // {status, ...}, after the send
await queue.undo(id);     // the user's Undo or Remove: waits for a send in progress, says when it is too late
await queue.remove(id);   // without waiting or messages; false when it is being sent or is gone
await queue.list();       // waiting entries, oldest first
await queue.refused();    // parked entries, oldest first
await queue.flush();      // tries again, also after a login pause; true when nothing is left waiting
await queue.shown(since, kinds); // with keepSent: the app redrew the page itself (below)
```

- **Entries** are `{id, kind, key, data, seen, label, queued_at, queued_on, waiting_since, seq, claimed, attempted}`. `id` is new on every `add` and is sent as `client_id` (a `body` that returns its own `client_id` overrides it). One entry waits per `key`; a new one replaces it and goes to the end. `queued_on` is the device's date. `queued_at` is when the write was made (Retry and Keep mine keep it; what an Undo leaves is a new write); `waiting_since` is when its key began to wait, which a replacement keeps (an entry stored by 0.12.0 or imported from a legacy store may lack it).
- **`add`** resolves `{status, body, error, code}` with `status` `sent`, `queued`, `refused`, `removed` (taken back while `add` waited) or `failed` (not stored; the queue shows the message, the app puts the page back). `waiting` asks for the "will sync" toast (below), and `undo` replaces its Undo action. `urgent: true` sends from a page being hidden. `form`: while that element is connected, a refusal is returned and the entry dropped; without it the entry is parked.
- **`add(...).stored`** resolves true once the write's transaction has committed, false when the device could not store it; it never rejects. Use it when the page must leave right after a write: `add` itself waits for the send, up to the POST deadline (`outboxSync.POST_DEADLINE`). The property is on the promise `add` returns, so it is lost when an `async` wrapper returns that promise: read it from what `add` returned.
- **`waiting`** is what happened, as a sentence (`"Skipped."`). A write still waiting after the show delay (`SHOW_AFTER`), or known to be queued sooner, gets a toast: that sentence plus "It will sync when connected.", or "It will sync after you log in." while logged out, with Undo. It is skipped while a confirmation made since the write is showing: that one keeps its Undo, and the write its "queued" mark's Remove. Undo calls `queue.undo(entry.id)`; pass `undo: (entry) => ...` when taking the write back needs more. The queue closes the toast, in every tab, once the entry stops waiting: sent, refused, replaced or taken back.
- **Refused entries** (`queue.refused()`, and `paint`'s second argument) are entries with what the server answered: `error`, `retry`, `code`, `current`; `superseded: true` once a later write under the key has overtaken one. Use them to give a way back to a refused write; the toast still offers Retry and Discard.
- **`replaces`** is for a kind whose every write is a full snapshot of its record. A new `add` under a key then deletes that key's parked entries, in the transaction that stores it, instead of leaving them with Discard only, and their toast closes or shows the next one. Without it they stay.
- **`seen`** is a list of the values the user was looking at. A replaced entry hands its own on, plus its `value` if it may have reached the server. The value the server last took under the key is added too, since the page may not show it yet.
- **`undone`** runs when the user takes an entry back (`queue.undo` or the Remove button; `queue.remove` never calls it). Return `{data, label}` to keep a part of it waiting under the same kind and key, such as an amount typed before an action that used it, or null to keep nothing.
- **Answers:** a 2xx with JSON `ok: true` removes the entry. 401 or a redirect pauses for login. 408, 429, 5xx, a network error, the POST deadline and any other answer keep it. Any other 4xx parks it: answer `{ok: false, error, code, current, retry}`, `error` a full sentence, `retry: false` when a resend cannot succeed, `code: "changed"` with `current` for a conflict (the toast's Retry then reads "Keep mine" and resends with `seen: [current]`).
- **The server** records each `client_id` once, in the same transaction as the change (Base's `applied_writes` module).
- **`paint`** runs on load, after each htmx settle and after every add, remove, sync, park, Retry and Discard. Another tab's sends, parks, Retry, Discard and `replaces` drops repaint this one; its adds and removes show once something is sent. First clear every mark it made, then draw the current ones; never overwrite a focused field. `writeQueue.badge(entry)` returns the "queued" badge with its Remove button, hidden until the key has waited `SHOW_AFTER`; the queue handles the tap, and a focused Remove button keeps the focus when its mark is drawn again. When the mark goes, its row takes the focus, or the neighbouring row, so give a row with a mark an `id`.
- The shell's `#queue-status` line counts what is waiting. A page without the shell adds `<p id="queue-status" class="queue-status" role="status" hidden></p>`.
- **Legacy:** old entries are imported before the first send, oldest first by `seq`, else `queuedAt` or `queued_at` (a number or an ISO string; `convert` may return `queued_at` as either), under key `<kind>:<id>`, keep their id as `client_id` (`convert` may return `id`), and the old database is deleted once empty unless `keepDatabase`. An import never overwrites a later entry: when the queue already holds one under the same key (a parked one: the same id) with a later `queued_at`, the old record is deleted without being written. Equal times write. A `convert` that returns no `queued_at` counts as 0, so it loses to any entry that has a time: return it. For a kind that `replaces`, a later entry under the key, waiting or parked, wins either way, and earlier parked ones go; for others, a parked one that a later write has overtaken gets no Retry. The old store must hold plain JSON data. An old record is deleted only while it is still what was read: one that an old tab saved again meanwhile is imported too. `convert` can run more than once for a key. Set `keepDatabase` when the app's old code has no `onversionchange` handler that closes its connection: a tab still running it would block the delete, then lose what it queued meanwhile.
- Entries send only while the app is open, or once as it goes to the background.

### Keeping a sent entry on the page (`keepSent`)

Without `keepSent`, an entry leaves the queue, and `paint`, once the server has it: if the refetch then fails, the page shows neither the queued mark nor the saved row, which invites a second entry. With `keepSent: true` the queue holds every sent entry, edits included, until a redraw of the page succeeds. It then needs `refresh`, and these four things from the app:

1. **`synced` and `refresh` say whether the page was redrawn.** Return, or resolve, `false`, or reject, when it was not: nothing is released. An array names the kinds the page redrew, and releases only those. Anything else, also returning nothing, releases every kind, so both must pass on their refetch's result. A release reaches what had been sent when the call began. Without `synced`, `refresh` runs after a send. They run one at a time, and one that takes `REDRAW_EVERY` counts as failed. For a region htmx redraws, `window.ui.refetch(url, context)` (`htmx.ajax`'s context, with a `target` selector) does this: it resolves true only when its own request's 200 answer was swapped in (`htmx.ajax` also resolves on an error answer). It resolves false, and swaps nothing, for a redirected answer (a login page) and while the user has input in the region (the poll guard's rule, `ui.js` above), also input begun while the request is out. A `select`, or a box in a form with a submit button, that saves itself through the queue reads as input until its region is rendered again, so its own save would hold the redraw back for good: put `data-poll-guard="off"` on that field. Refetches run one at a time, so one `refresh` may ask for several regions.

   ```js
   // "item": the kind #list shows. A page without #list redraws nothing ([]); a failed refetch stays false.
   const refresh = async () => document.querySelector("#list")
     ? (await window.ui.refetch("/list", {target: "#list", swap: "outerHTML"})) && ["item"] : [];
   const queue = writeQueue.create({name: "shop", kinds, paint, synced: refresh, refresh, keepSent: true});
   ```

   **Name the kinds when one queue's entries show on different pages.** A release also forgets the entry on the device, and the page that shows it may be opened from an offline copy: without names, one page's redraw makes another page's copy lose what it lacks. Name a kind only where its entries show, or where no page of the app shows them (`paint` draws nothing for it). A name covers every entry of the kind, so entries of one kind that show on different pages are still released together. A page that shows none returns `[]`, or `false`, never `true`. What an array leaves out stays held and says "sent"; after `LEFT_OUT_LIMIT` (`write-queue.js`) such answers the timer stops for it, and a page load, coming back online or a return to the screen still asks. `false` is a failure and is retried without end. So with several regions, ask only for those the page has, and return `false` when any of them was not redrawn; name their kinds only when all were:

   ```js
   const regions = [["#tasks", "/tasks", "task"], ["#notes", "/notes", "note"]]; // target, URL, kind
   const refresh = async () => {
     const here = regions.filter(([target]) => document.querySelector(target));
     const redrawn = await Promise.all(here.map(([target, url]) => window.ui.refetch(url, {target, swap: "outerHTML"})));
     if (redrawn.includes(false)) return false;
     return here.map(([, , kind]) => kind);
   };
   ```

   **A `refresh` that reloads the page** follows this pattern:

   ```js
   const shows = ["status"]; // the kinds this page shows
   const refresh = async ({retry} = {}) => {
     if (retry && !retry.some((kind) => shows.includes(kind))) return [];
     const answer = await fetch(location.href).catch(() => null);
     if (!answer?.ok || answer.redirected || hasUnsavedInput()) return false; // hasUnsavedInput: the app's own
     await queue.shown(Date.now(), shows);
     location.reload();
     return shows;
   };
   ```

   Each part is needed. `retry` lists the kinds held, and comes only with the calls of item 4; without the first line, a page holding only other kinds reloads without end. After a send or a refusal there is no `retry`, and the page reloads whatever is held. Without `shown()` the loaded page finds the entries still held and reloads again. Without the last line the other kinds are released too. An app that names no kinds leaves out `shows`, the first line and the last.

2. **`paint` draws sent entries too.** They come first, with `sent: true` (and `stale: true` once a redraw has failed). Skip one the page already holds, such as a saved row carrying its `client_id`. `writeQueue.badge(entry)` returns a "sent" badge for them: no Remove button, and hidden until `stale`, so code that reaches for the badge's button must check `entry.sent`. Only entries without `sent` are waiting: don't count, merge into or undo a sent one, and keep a control disabled that must not be used twice. An entry with a later one waiting under its key is not painted; it comes back if that one is removed.
3. **The app's own swap releases:** an htmx swap alone releases nothing, so after its Undo, Delete or edit has redrawn the page call `await queue.shown(since, kinds)`, or a row just deleted is painted again. `since` is `Date.now()` from before the request: what was sent later may not be in the answer. `kinds` is what `refresh` would answer (item 1). Without them, everything held is released.
4. **`refresh` is also called without a send:** every `REDRAW_EVERY` (`write-queue.js`) while anything is held that the timer has not stopped for (item 1), when the browser comes back online or the app returns to the screen, and on page load for what an earlier page sent. These calls, and only these, pass `{retry: [...]}`, the kinds held. It can run while the user is typing: a `refresh` of your own returns `false` rather than replace unsaved input.

Sent entries are stored in a database of their own (`<name>-queue-sent`), so a tab still running an older release is not locked out. Each open tab holds them until its own redraw; the first redraw in any tab that releases an entry clears its stored copy, so another tab that then reloads an offline copy no longer shows it. Nothing else clears it: entries stay on the device, also after a logout, until a page that shows them redraws. An app whose devices are shared calls `await queue.shown()`, with no names, as the user logs out. A tab still on an older release holds nothing it sends, for itself or the others. The count line, `queue.list()` and `flush` leave them out.

## PWA rules

You own the manifest and the service worker. The package ships the files your worker must cache and the checks that
keep it honest.

0. `pwa-register.js` registers `/sw.js`, so serve your worker at that URL (a route that returns the file with
   `Service-Worker-Allowed: /` if it lives under `/static`).
1. Precache every packaged static file at its versioned URL, for example `/static/js/ui.js?v=0.9.1` (the list is
   `htmx_foundation.static_paths()`), and your own HTMX copy. Do not rely on a CDN for a core script.
2. Declare a cache version the command can bump: `const CACHE_NAME = "app-shell-v7";` or `const VERSION = "v7";`.
3. Handle the claim request, or recovery after a first load does nothing:
   `self.addEventListener("message", (e) => { if (e.data?.type === "pwa:claim") e.waitUntil(self.clients.claim()); });`
4. Serve pages network-first, so the resume reload fetches fresh HTML, and bound the wait: a network that silently
   drops packets otherwise holds a cached page for minutes. `sw-pages.js` does both:

   ```js
   importScripts("/static/js/sw-pages.js?v=0.11.0");
   const pages = self.foundationPages.create({cacheName: PAGES_CACHE, offlineUrl: OFFLINE_URL});
   self.addEventListener("fetch", (event) => {
     if (pages.handle(event)) return;
     // your static assets
   });
   self.addEventListener("message", (event) => {
     if (pages.warm(event)) return;
     // the claim request (3)
   });
   ```

   Full page loads are served from the network if it answers within `boundMs` (3000), else from the cache; an uncached
   page keeps waiting, and a network error serves the cached copy, else `offlineUrl` (precache it). Only ok,
   non-redirected responses are stored. Other requests, htmx's included, are not touched. Options: `ignoreParams`
   (query parameters that do not change what a page is about, for example `["saved"]`: when the exact URL is not cached,
   the copy stored last among those differing only in them is used), `skip(url)` to leave a URL alone, and
   `store(request, response)` to replace the plain `cache.put`, for example to cap the number of pages.

   Loading `sw-pages.js` also leaves the manifest to the network: its own `fetch` listener stops the event before yours
   sees it. Call `importScripts` before adding your listeners.

   `warmPages(["/list"])` in a page script (from `pwa-register.js`) keeps pages that have not been visited, or refreshes
   their copies after a change htmx made in place, which never reloads the page. It resolves true when every page was
   stored, false when one was not, and never if the active worker does not call `pages.warm`.
   Put the worker's cache version in the page cache's name and delete the old one on activation: a page kept from before
   an update names script URLs the new worker no longer holds, so offline it opens without them.
5. After every upgrade of this package, run `htmx-foundation adopt`. A version change always needs a new cache version.

## The command line

```
htmx-foundation check <app-dir> --worker app/static/js/sw.js
htmx-foundation adopt <app-dir> --worker app/static/js/sw.js
```

Options: `--templates` (default `app/templates`) and `--static` (default `app/static`), both relative to the app
directory.

`check` exits 1 and prints one line per problem:

- a foundation URL in a template or the worker at a version other than the installed one;
- a packaged static file missing from the worker's precache list;
- no `CACHE_NAME` or `VERSION` declaration;
- **an app file that shadows a packaged one** (an old `app/static/css/foundation.css`, an `app/templates/ui/components.html`).
  The app's directories are searched first, so a leftover copy silently wins. Delete it.

`adopt` rewrites foundation URLs to the installed version, adds missing precache entries to the worker's
`PRECACHE_URLS` or `SHELL_ASSETS` array and bumps the cache version once. It refuses to overwrite a file with
uncommitted changes (the app directory must be a git checkout), and writes nothing unless the whole change can be made.
It does not delete shadowing files; `check` runs afterwards and lists them.

### Check in CI

```python
def test_foundation_is_current():
    from htmx_foundation import cli
    assert cli.main(["check", ".", "--worker", "app/static/js/sw.js"]) == 0
```

## Test helpers

`pip install "htmx-foundation[testing]"` adds Playwright. `htmx_foundation.testing` holds helpers for browser tests of
your app; none of it is served or cached.

- `layout_lint.assert_clean(page, coarse=False, ignore=(), label="")` runs `layout_lint.js`, a whitespace and touch-target
  lint. Rules: `margin-in-gap`, `empty-box`, `overflow-x`, `hit-area`, `block-gap`. Run it over populated and empty states
  at 320, 375, 768, 1024 and 1280px. `layout_lint.script_text()` returns the script for your own use.
- `pwa_lifecycle`: service-worker lifecycle helpers (`capture_lifecycle`, `wait`, `wait_for_control`, `prepare_reconnect`,
  `observe_claim`, and `ActivationRace`, which reproduces the navigation and activation race over real HTTP). Write a
  Promise-returning predicate for `wait` as `async () => ...`: it is polled from Python.
- `jump_check.sweep(page, url)`: uses each control on a page, one fresh load at a time, and fails if what was tapped moves.
  Seed enough rows for the page to scroll, and give list items stable ids.

This repository's own tests: `uv run pytest -q -m "not browser"` is the fast set; `uv run playwright install chromium`
then `uv run pytest -q -m browser` drives real Chromium.

## Versioning

The version tracks the CSS, scripts and components together. A release that changes a file changes the URL's `?v=`,
which is what makes installed apps fetch it. Read the changelog before upgrading, then run `adopt` and your tests.

## License

MIT.
