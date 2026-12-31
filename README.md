# htmx-foundation

CSS, JavaScript and Jinja components for server-rendered web apps built on FastAPI (or any Starlette app), Jinja2 and
[HTMX](https://htmx.org), ready to install as a PWA.

It gives a small family of apps one look and one set of interaction rules without a front-end build: a page shell with a
navigation drawer, a token-based stylesheet, Jinja macros for the common controls, and a few dependency-free scripts that
make HTMX pages behave well on a phone (scroll position kept across swaps and page trips, focus restored, toasts, a
reload after a long absence, saving on a poor connection). Your app keeps its own palette, layouts and worker.

The package serves the files itself, so upgrading is a version bump, and a command checks that your service worker
still matches.

Requires Python 3.12 or newer. Dependencies: `jinja2`, `starlette`. HTMX is not included; serve your own copy.
The guard on addresses the user types also needs `requests` (see "Addresses the user types").

```
pip install htmx-foundation
pip install "htmx-foundation[requests]"  # requests, for the guard on typed addresses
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
    4s; errors stay until dismissed or a later request succeeds. `sticky: true` keeps a toast (a confirmation then neither
    fades nor gives way to the next one); `close: false` leaves out the x. While the on-screen keyboard is up, the toast sits above it.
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
  - `window.ui.refetch(url, context)`: the page's own refetch of the region `context.target` (`htmx.ajax`'s context),
    which resolves true when it redrew. It holds back while the user has input in the region, as a poll does. With
    `wait: true` it tries again when the user leaves a field, opens or closes a section, another request ends or the app
    comes back, until it has redrawn once: what an app calls after a save.
  - `window.ui.keepFocus(change)`: runs a change of the page's own under the focus rule above.
  - Connection check before every plain `POST` form and every htmx request other than GET that the user starts
    ("Saving", below).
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
    offline, the page did not load as a 200, an element has `data-no-resume-reload`, a form field was edited, or a tap,
    a checked htmx write or a plain form's connection check is still under way (not the plain form's own POST after the check:
    that is the browser's navigation). The "Not saved" of a tap or of an htmx or plain-form write has that attribute
    while its Try again shows. A page that does not reload fires `app:visible` on `body`.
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
- **`saving.js`**: keeps what the user typed or tapped when the connection is poor ("Saving", below).
- **`sw-pages.js`**: not a page script: your service worker loads it for its page path (PWA rules, 4).

## Saving

What a save does when the server can't be reached: retry for `limits.total` from the press, whichever page the user is
on, then say "Not saved" and leave it to the user. Nothing is sent in the background, and after the retry nothing is sent
without a press. Typed text is kept on the device until it is saved, refused or discarded. The times are `saving.limits` (`saving.js`): one
attempt, the pause between attempts, the time after which no attempt starts, the delay before "Connecting...", and the
longest wait for the device's store.

```js
saving.form(form, {
  key: "txn",                               // one unsaved entry per key on this device
  url: "/api/txn",
  body: (form) => ({cents: 450}),           // or null: the app has shown what is wrong with the input
  label: (body) => "Coffee $4.50",
  adds: true,                               // the server adds a row (default); false: it overwrites one value
  saved: (answer, body) => {},              // toast, redraw
  refused: (error, body) => {},             // the server said no: redraw what it judged by
  discarded: (body) => {},                  // the entry is gone unsaved: reset, redraw
});
saving.tap({key, url, body, label, from, to, paint: (state) => {}, saved, refused});
saving.send({key, url, body, label, fields, adds, notice, keepalive,           // for input outside a <form>
             saved, refused, discarded});
await saving.unsaved(prefix, place);        // the unsaved entries, for an app that refills its own boxes
await saving.idle();                        // true when nothing is being sent and nothing has failed
saving.refresh = () => {};                  // the app's redraw of what a lost answer may have changed
```

- **The server** takes the body as JSON with a `client_id` and answers 2xx `{"ok": true}`. A repeat of an id must
  change nothing. A 4xx with `{"error": "..."}` is a refusal: the message is shown (a toast stays until it is closed)
  and the entry forgotten. A 401 or a redirect to `/login` reads "you're logged out", with a "Log in" (below; a link in
  a form's message, a button in a toast). Everything else is tried again.
- **`adds: true`:** the body is built once, at the press, and Try again sends that id and body; from "Connecting..."
  on the fields are locked. **`adds: false`:** the fields stay open, and Try again sends what they hold then, with a new
  id if that differs. After a save only fields that still hold what was sent are cleared. While an added entry is
  unsaved, another press or `send` under its key tries that one again: it never sends a second.
- **A "log now" form** (one press records something new each time): add `data-save-refuse-unsaved` to its `<form>`.
  Without it, a press while the form has an unsaved entry tries that entry again, so what was just pressed is never
  recorded and the old entry's `saved` answers the press. With it, such a press or submit sends and stores nothing, and
  the message reads "Not logged: try again or discard the unsaved one first." Try again and Discard are the way out. It
  also holds for an entry another tab left, which the form then shows. Where the page doesn't know yet what the device
  holds (right after a page load, or after another tab kept something under the key), the press waits for the store;
  with no answer within `limits.store` the message says so, and nothing is sent. A press while the
  entry is still being sent, also one carried over from an earlier page or another tab, counts as a second press of it,
  as on any form: nothing more is sent, and the form shows "Connecting..." from `limits.notice` on. It is for
  `saving.form` only. Known limits: with a store that never answers, the form takes no press; where the store can't be
  read at all, a press goes by what the page and `localStorage` hold.
- **Callbacks** also run for a "Try again", whose result nothing else reports. `saved` runs once the server has taken
  the entry; `refused` after the message stands and a tap has gone back. `discarded` runs after a confirmed Discard,
  and when the entry went in another tab, or while the browser kept this page for Back (discarded, saved or refused
  there, or replaced by a tap): it doesn't say which, so reset and redraw. The form may hold newer text by then: reset
  a hidden input only when the form's fields are empty. The module clears or resets a form's own fields, never a box outside a form or a hidden input:
  those are the app's, in `saved` and `discarded`. A send that a newer one under its key replaced gets no callback.
- **One key for a value and its taps** (an amount box and its row's buttons) keeps them from overlapping. A tap
  replaces what is unsaved under the key: it is no longer remembered, and none of its callbacks run in this tab. A
  `send` takes its key out of the failed taps that Try again would resend.
- **The message** stands in the form, in its `[data-save-notice]`, else at its end. Without a form (`send` with no
  `notice`, and every tap) it is a toast.
- **Taps** are painted at once and go back when not saved; one toast covers all that failed. They are not remembered.
  `paint` must find its row by id each time: it runs again after every htmx swap while the tap is being sent.
- **The store:** an entry is on disk (IndexedDB, database `saving`, `durability: "strict"`) before its first attempt goes
  out, and the reason before "Not saved" shows, so both survive a force-stop. Until it is there, a copy stands in
  `localStorage` (`saving:entry:<key>`): that reaches the disk late, but a page that goes away at once loses its
  IndexedDB write. If IndexedDB can't be written, the copy stays. If neither can, or the store takes longer than
  `limits.store`, the send goes ahead; nothing says the text is remembered.
- **Leaving during a send:** the next page in view goes on with it under the same `client_id`, within `limits.total` of the
  press, and shows it like any send: in its form or box if the page has it, else in the shell's `#save-status`. The page
  that registers the form gets `saved` or `refused`; on another page a refusal is a toast naming the entry, which stays
  on the device as not saved until its own page shows it, and `refresh` runs after a save. Opened after that time, the
  entry reads "Not saved" and waits for a press. Attempts under one key never overlap, also between tabs, and a newer
  entry under the key replaces the older one everywhere.
- **After a reload** `form` refills the fields and shows the message, and fires `saving:restored` (`detail`: the body)
  on the form. It refills the named fields; any other is the app's, from that body. This comes shortly after `form`
  returns, once the store has been read; a press before that waits for it.
  Text typed meanwhile stays: the message then names the entry, and a press tries that one first. A box outside a form is the app's to refill: `unsaved(prefix, place)` calls `place(entry)`, which fills
  the box and returns `{notice, saved, refused, discarded}` (and `body`, a function, where Try again should read the
  box anew) to show the entry there. After a swap, entries this page holds are placed before the call returns; at a
  page load they follow once the store has been read, so `place` must keep text typed in the box meanwhile. Every other page but the login's (`/login`) shows one line in the shell's `#save-status`, with a link that opens the entry's page in a new tab. A page without the shell adds `<p id="save-status" class="shell-note" role="status" hidden></p>`.
- **`keepalive: true`** (a page being hidden) makes its first attempt at the same moment as the write to the store: the
  page may not live long enough to wait for it. The rest is as for any send: no further attempt while the page is hidden.
- **`refresh`** is called once, after a tap failed or an entry was discarded, at the next `online` event, return to the
  app or successful send: the server may have saved what looked lost. It also runs when the page went on with another
  page's entry and saved it, and when one of its entries turns out to have been settled on another page.

### Every other write

`ui.js` asks `GET /healthz` before a plain `POST` form is submitted and before an htmx request other than GET that the
user starts, then sends it once, with the pressed button and its `formaction`. Each app serves `/healthz` without a
login. Browser validation and `confirm` or `hx-confirm` come first. Without an answer the page stays as it is, with
"Not saved" and Try again in the form's `[data-save-notice]`, else in a toast (also for a `saving.form` form, whose
notice is its own). Writes that failed one after the other keep a toast each. If a redraw took the
form or button away meanwhile, a toast says it was not saved. The write itself is never repeated: it has no client id. `saving.*` sends, polls, `ui.refetch` and `/login` are not checked.

**After the login has expired** a write would be refused, and a plain form's text lost on the way to the login page. So
the app's session gate sets the header `X-Logged-Out: 1` (`responses.LOGGED_OUT_HEADER`) on its `/healthz` answer to a
request without a login, and leaves status and body as they are. The shared modules `auth_middleware` and `auth` do; an
app with its own gate sets it itself. Nothing is sent then: the message says "you're logged out", with "Log in" and Try
again. A page that needs no login but holds a write form would be held back while logged out.

**"Log in"**, in every message of `saving.js` and `ui.js`, opens a new tab, so the page, its message and its Try again
stay; the message ends "Log in, then come back here and try again." Its `next` is `logged-in.html`, a packaged page
beside the scripts that says to close the tab and go back: a second copy of the page could send an older value over a
newer one, or one write twice. The app serves it with Foundation's other files, without a login, and its login takes a
path of its own as `next`.

A connection lost while a plain form's own POST is out is the worker's part (PWA rules, 4).

## Server answers

`htmx_foundation.responses` (Python, on Starlette) is what an app's routes answer a page that may have asked through htmx:

- `is_htmx(request)` and `trigger_header(*events, notify=None, error=False, undo=None)`, the `HX-Trigger` value.
- `action_response(request, fallback_url, *events, notify=None, error=False, undo=None)`: 204 with the events and toast
  for htmx, else a 303 to the page that shows the result. `redirect_response(request, url)` goes to `url` either way.
- `rejected_response(message)`: a 400 that is shown as its own error toast.
- `logged_out_response(request)`: for an htmx request with no valid session, a toast and no swap. A write answers 401
  and says it wasn't saved; a read answers 286, which stops a poll.
- `LOGGED_OUT_HEADER`: what a session gate sets on `/healthz` without a login ("Saving", "Every other write").
- `login_return_path(request)`: the `next` for the login page. A GET or HEAD returns to itself; any other method to the
  page of its `Referer`, if that is on this host, else to `/`.
- `safe_return_path(value, prefixes, default)`: `value` if it is a same-origin path under one of `prefixes` (`"/"` allows
  any), else `default`: for a `next` after login.

## Addresses the user types

An app that fetches an address a user typed, or one it stored, can be made to read its own network.
`htmx_foundation.public_fetch` (extra `requests`) reads only http and https addresses on public hosts.

```python
from htmx_foundation import public_fetch

link = public_fetch.typed_link(text).geturl()   # "Example.org/a" -> "https://example.org/a"
response = public_fetch.get(link, user_agent="notes/1.0", headers={"Accept": "text/calendar"})
response.raise_for_status()
```

- `get(url, *, user_agent, headers=None, allow_private=False, max_bytes, timeout_s, deadline_s)` returns a
  `requests.Response` with the body already read and unpacked; `response.url` is where redirects ended. The connection
  goes to the address that was checked, on every redirect, so a name that answers differently the second time (DNS
  rebinding) doesn't get past. Defaults: `MAX_BODY_BYTES` (of the unpacked body, on every redirect too), `TIMEOUT_S`
  (one connect or read) and `DEADLINE_S` (the whole fetch).
- It raises `Refused`, whose message is for the user and names the host at most (`TooLarge`, a subclass, for the size
  cap), or a `requests.RequestException`, whose message holds the whole address (`requests.Timeout` past the deadline,
  which names the host only). `Refused` is a `ValueError`.
- `allow_private=True` admits private addresses. Leave it to the operator, off by default.
- Proxy, netrc and CA bundle settings in the environment (`HTTP_PROXY`, `REQUESTS_CA_BUNDLE` and the like) are ignored.
- The deadline does not cut a DNS lookup short.
- `check_url(url, allow_private=False)` checks an address for a request the module doesn't make, such as a browser's
  (Playwright's `page.route`). That request resolves the name again, so DNS rebinding gets past it. Playwright
  also doesn't call a route handler for a redirect's target, so the handler can't check where a redirect goes.
- `typed_link(text)` puts what the user typed into one form, and raises `ValueError` with a message for the user.
  `host_key(url)` is a link's host without "www.".
- A test substitutes `public_fetch.get`; `requests.get` is not called.

## PWA rules

You own the manifest and the service worker. The package ships the files your worker must cache and the checks that
keep it honest.

0. `pwa-register.js` registers `/sw.js`, so serve your worker at that URL (a route that returns the file with
   `Service-Worker-Allowed: /` if it lives under `/static`).
1. Precache every packaged static file at its versioned URL, for example `/static/js/ui.js?v=0.19.0` (the list is
   `htmx_foundation.static_paths()`), and your own HTMX copy. Do not rely on a CDN for a core script.
2. Declare a cache version the command can bump: `const CACHE_NAME = "app-shell-v7";` or `const VERSION = "v7";`.
3. Handle the claim request, or recovery after a first load does nothing:
   `self.addEventListener("message", (e) => { if (e.data?.type === "pwa:claim") e.waitUntil(self.clients.claim()); });`
4. Serve pages network-first, so the resume reload fetches fresh HTML, and bound the wait: a network that silently
   drops packets otherwise holds a cached page for minutes. `sw-pages.js` does both:

   ```js
   importScripts("/static/js/sw-pages.js?v=0.19.0");
   const pages = self.foundationPages.create({cacheName: PAGES_CACHE, offlineUrl: OFFLINE_URL});
   self.addEventListener("fetch", (event) => {
     if (pages.handle(event)) return;  // before any return for a method other than GET
     // your static assets
   });
   self.addEventListener("message", (event) => {
     if (pages.warm(event)) return;
     // the claim request (3)
   });
   ```

   Full page loads are served from the network if it answers within `boundMs` (3000), else from the cache; an uncached
   page keeps waiting, and a network error serves the cached copy, else `offlineUrl` (precache it). Only ok,
   non-redirected responses are stored. A page served from the cache says so: `data-saved-copy` on `<html>` holds the
   response's `Date`, and `ui.js` shows "Saved copy from ..." with a Reload button in the shell's `#saved-copy`.

   A plain form's POST that fails, or answers 502 to 504, is answered with 204, so the browser stays on the form with its
   text, and that page says the save may or may not have happened. Every other answer passes through, redirects
   included, and there is no time limit. `/login` is left alone.

   Other requests, htmx's included, are not touched. Options: `ignoreParams`
   (query parameters that do not change what a page is about, for example `["saved"]`: when the exact URL is not cached,
   the copy stored last among those differing only in them is used), `skip(url)` to leave a URL alone, and
   `store(request, response)` to replace the plain `cache.put`, for example to cap the number of pages.

   Loading `sw-pages.js` also leaves the manifest and `/healthz` to the network: its own `fetch` listener stops the
   event before yours sees it. Call `importScripts` before adding your listeners.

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
- a template or the worker naming a file the package no longer has (a precache entry for it stops the worker installing);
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
