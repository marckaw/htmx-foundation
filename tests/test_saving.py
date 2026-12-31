"""saving.js and ui.js's connection check, saved-copy line and refetch, in Chromium against a real server."""
from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
from urllib.parse import parse_qs, quote, urlsplit

import pytest
from playwright.sync_api import Error, expect, sync_playwright

import htmx_foundation
from htmx_foundation import responses
from htmx_foundation.testing.pwa_lifecycle import wait
from test_foundation import AWAY, HTMX

pytestmark = pytest.mark.browser

# Short limits, so a test need not wait the real 5 s and 30 s.
FAST = {"attempt": 1000, "pause": 100, "total": 1500, "notice": 200}

PAGE = """<!doctype html><html lang="en"__HTML__><head><meta charset="utf-8">
<link rel="stylesheet" href="/static/css/foundation.css">
<script src="/htmx.js"></script>
<script src="/static/js/ui.js" defer></script>
<script src="/static/js/saving.js" defer></script></head>
<body><main>
<p id="saved-copy" class="shell-note" role="status" hidden></p>
<p id="save-status" class="shell-note" role="status" hidden></p>
__MAIN__
</main>
<script>
document.addEventListener("DOMContentLoaded", () => {
  Object.assign(saving.limits, JSON.parse(sessionStorage.getItem("limits") || "{}"));
  window.saved = [];
  window.refreshed = 0;
  saving.refresh = () => { window.refreshed += 1; };
  const add = document.getElementById("add");
  if (add) saving.form(add, {
    key: "add", url: "/api/add",
    body: (form) => (form.what.value ? { what: form.what.value, amount: form.amount.value, kind: form.kind.value } : null),
    label: (body) => `${body.what} $${body.amount}`,
    saved: (answer, body) => window.saved.push(body.what),
  });
  const level = document.getElementById("level");
  if (level) saving.form(level, {
    key: "level", url: "/api/level", adds: false,
    body: (form) => ({ level: form.level.value }),
    label: (body) => `Level ${body.level}`,
    saved: (answer, body) => window.saved.push(body.level),
  });
  window.tap = (id, to = true) => saving.tap({
    key: `tick:${id}`, url: "/api/tick", body: { id, done: to }, label: id, from: !to, to,
    paint: (state) => { const row = document.getElementById(`row-${id}`); if (row) row.textContent = `${id} ${state}`; },
    saved: () => window.saved.push(`${id} ${to}`),
  });
});
</script></body></html>"""

MAIN = """
<form id="add">
  <input name="what" id="what"><input name="amount" id="amount">
  <select name="kind" id="kind"><option>food</option><option>fun</option></select>
  <button type="submit" id="add-button">Add</button>
</form>
<form id="level"><input name="level" id="level-input" value="3"><button type="submit" id="level-button">Save</button></form>
<div id="rows"><p id="row-milk">milk false</p><p id="row-eggs">eggs false</p><p id="row-rice">rice false</p></div>
<form id="plain" method="post" action="/plain" onsubmit="return window.ask ? confirm('Sure?') : true">
  <input name="note" id="note" required>
  <button type="submit" name="act" value="keep" id="plain-keep">Keep</button>
  <button type="submit" name="act" value="other" formaction="/other-plain" id="plain-other">Other</button>
  <p data-save-notice hidden></p>
</form>
<form id="hx" hx-post="/hx" hx-target="#answer" hx-confirm="Send it?">
  <input name="memo" id="memo">
  <button type="submit" name="act" value="go" id="hx-go">Go</button>
</form>
<button type="button" id="hx-button" hx-post="/hx-button" hx-target="#answer">Poke</button>
<div id="answer"></div>
<div id="region"><p id="stamp">stamp 0</p><input id="typed"></div>
<p><a href="/other" id="away">Elsewhere</a></p>
"""


class Site:
    """Records every POST. `script` holds one answer per request, then "ok": (status, body), "ok", "drop" (the
    connection closes), "lose" (recorded, then the connection closes), "stay" (204, so a plain form's page stays) or "hold" (answered when `gate`
    is set)."""

    def __init__(self):
        self.received: list[tuple[str, dict]] = []
        self.script: list = []
        self.gate = Event()
        self.healthy = True
        self.health_requests = 0
        self.health = None  # (status, headers), in place of /healthz's own answer
        self.logged_in = True  # False: /api answers 401, and /healthz carries the header of the app's gate
        self.stamp = 0
        self.main = MAIN
        self.html_attribute = ""
        self.cache_control = "no-store"
        self.static, self.version = "/static", ""  # where a page takes Foundation's files from, and their "?v="
        self.login_in_shell = False  # True: /login is a page with the shell's scripts and line, as some apps' is
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self.handler())
        self.server.daemon_threads = True
        Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server.server_port}"

    def sent(self, path):
        return [payload for where, payload in self.received if where == path]

    def stop(self):
        self.gate.set()
        self.server.shutdown()
        self.server.server_close()

    def handler(self):
        site = self

        class Handler(BaseHTTPRequestHandler):
            def send(self, status, content_type, body, headers=None):
                body = body.encode() if isinstance(body, str) else body
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", site.cache_control)
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

            def page(self, main):
                html = PAGE.replace("/static/", f"{site.static}/").replace('.js" defer', f'.js{site.version}" defer')
                return self.send(200, "text/html",
                                 html.replace("__MAIN__", main).replace("__HTML__", site.html_attribute))

            def do_GET(self):
                url = urlsplit(self.path)
                if url.path.startswith(f"{site.static}/"):
                    asset = htmx_foundation.STATIC_DIR / url.path.removeprefix(f"{site.static}/")
                    kind = {".css": "text/css", ".html": "text/html"}.get(asset.suffix, "text/javascript")
                    return self.send(200, kind, asset.read_bytes())
                if url.path == "/htmx.js":
                    return self.send(200, "text/javascript", HTMX.read_bytes())
                if url.path == "/healthz":
                    site.health_requests += 1
                    if not site.healthy:
                        self.close_connection = True
                        return None
                    if site.health:
                        return self.send(site.health[0], "text/plain", "", site.health[1])
                    gate = None if site.logged_in else {responses.LOGGED_OUT_HEADER: "1"}
                    return self.send(200, "text/plain", "ok", gate)
                if url.path == "/login" and site.login_in_shell:
                    return self.page("<h1>Log in</h1>")
                if url.path == "/login":
                    back = parse_qs(url.query).get("next", ["/"])[0]
                    return self.send(200, "text/html",
                                     f"<!doctype html><title>Login</title><a id='in' href='{back}'>Log in</a>")
                if url.path == "/region":
                    site.stamp += 1
                    return self.send(200, "text/html",
                                     f'<div id="region"><p id="stamp">stamp {site.stamp}</p><input id="typed"></div>')
                if url.path == "/other":
                    return self.page("<h1>Other</h1>")
                return self.page(site.main)

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
                if (self.headers.get("Content-Type") or "").startswith("application/json"):
                    payload = json.loads(raw)
                else:
                    payload = {name: values[0] for name, values in parse_qs(raw).items()}
                path = urlsplit(self.path).path
                answer = site.script.pop(0) if site.script else "ok"
                if answer == "drop":
                    self.close_connection = True
                    return None
                site.received.append((path, payload))
                if answer == "hold":
                    site.gate.wait(30)
                    answer = "ok"
                if answer == "lose":
                    self.close_connection = True
                    return None
                if answer == "stay":
                    return self.send(204, "text/plain", "")
                if path.startswith("/hx"):
                    return self.send(200, "text/html", f"<p id='done'>done {len(site.received)}</p>",
                                     {"HX-Trigger": '{"notify": {"value": "Done", "undo": "/undo"}}'}
                                     if payload.get("memo") == "undoable" else None)
                if path.endswith("plain"):
                    return self.send(303, "text/plain", "", {"Location": "/other?sent=1"})
                if path == "/undo":
                    return self.send(204, "text/plain", "")
                if answer == "ok":
                    answer = (200, {"ok": True}) if site.logged_in else (401, {"error": "not authenticated"})
                status, body, *headers = answer
                if isinstance(body, str):
                    return self.send(status, "text/html", body, headers[0] if headers else None)
                return self.send(status, "application/json", json.dumps(body), headers[0] if headers else None)

            def log_message(self, format, *args):
                pass

        return Handler


@pytest.fixture
def site():
    fixture = Site()
    yield fixture
    fixture.stop()


@pytest.fixture(scope="module")
def playwright():
    with sync_playwright() as instance:
        yield instance


@pytest.fixture(scope="module")
def browser(playwright):
    instance = playwright.chromium.launch()
    yield instance
    instance.close()


@pytest.fixture
def context(browser):
    context = browser.new_context()
    context.add_init_script(
        f"if (!sessionStorage.getItem('limits')) sessionStorage.setItem('limits', JSON.stringify({json.dumps(FAST)}))")
    yield context
    context.close()


def patient(page):
    """Time enough for the next page to load on a busy machine before an entry's time is up. For this page and all that
    open after it in its context."""
    limits = json.dumps(FAST | {"attempt": 10000, "total": 20000})
    page.context.add_init_script(f"sessionStorage.setItem('limits', JSON.stringify({limits}))")
    page.evaluate(f"() => {{ Object.assign(saving.limits, {limits}); }}")


def open_page(context, site, path="/"):
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.errors = errors
    page.goto(site.url + path)
    page.wait_for_function("() => window.saving && window.saved")
    return page


@pytest.fixture
def page(context, site):
    page = open_page(context, site)
    yield page
    assert not page.errors, page.errors


def add(page, what="Coffee", amount="4.50"):
    page.fill("#what", what)
    page.fill("#amount", amount)
    page.click("#add-button")


def message(page, form="#add"):
    return page.locator(f"{form} .save-notice")


# One request on saving.js's store, over a connection of the test's own.
STORE = """async (work) => {
  const db = await new Promise((resolve, reject) => {
    const request = indexedDB.open("saving", 1);
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
  try {
    return await new Promise((resolve, reject) => {
      const request = eval(work)(db.transaction("entries", "readwrite").objectStore("entries"));
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });
  } finally { db.close(); }
}"""


def entry(page, key):
    held = [e for e in page.evaluate(STORE, "(store) => store.getAll()") if e["key"] == key]
    assert len(held) <= 1, held
    return held[0] if held else None


def empty_device(page):
    page.evaluate(STORE, "(store) => store.clear()")


# A device that opens the store and refuses every write, as a full one does.
FULL = "() => { IDBObjectStore.prototype.put = () => { throw new DOMException('full', 'QuotaExceededError'); }; }"


def until(page, check, timeout=5000):
    """Waits for a condition on the Python side, letting the page run."""
    for _ in range(timeout // 50):
        if check():
            return
        page.wait_for_timeout(50)
    assert check()


# ---------------------------------------------------------------- the answer table


def test_saved_clears_the_fields_and_forgets_the_entry(page, site):
    page.select_option("#kind", "fun")
    add(page)
    wait(page, "async () => window.saved.length === 1")
    assert entry(page, "add") is None
    assert page.input_value("#what") == "" and page.input_value("#amount") == ""
    assert page.input_value("#kind") == "food"
    assert [(p["what"], p["kind"]) for p in site.sent("/api/add")] == [("Coffee", "fun")]
    assert site.sent("/api/add")[0]["client_id"]
    expect(message(page)).to_be_hidden()


def test_the_app_may_reject_the_input(page, site):
    page.click("#add-button")
    page.wait_for_timeout(200)
    assert not site.received and entry(page, "add") is None


@pytest.mark.parametrize("answer", [
    (401, {"error": "not authenticated"}),
    (303, "", {"Location": "/login"}),
], ids=["401", "redirect to login"])
def test_logged_out_says_so_at_once(page, site, answer):
    site.script = [answer]
    add(page)
    expect(message(page)).to_contain_text("Not saved: you're logged out.")
    expect(message(page).get_by_role("link", name="Log in")).to_be_visible()
    assert len(site.sent("/api/add")) == 1
    assert entry(page, "add")["reason"] == "login"


@pytest.mark.parametrize("answer, reason", [
    ("drop", "no connection"),
    ((408, {}), "no connection"),
    ((429, {}), "the server has a problem"),
    ((500, {}), "the server has a problem"),
    ((503, "<p>down</p>"), "the server has a problem"),
    ((200, "<p>not JSON</p>"), "the server has a problem"),
    ((200, {"ok": False}), "the server has a problem"),
    ((302, "", {"Location": "/other"}), "the server has a problem"),
], ids=["network", "408", "429", "500", "503", "200 html", "200 not ok", "302"])
def test_answers_that_are_tried_again_until_the_time_is_up(page, site, answer, reason):
    site.script = [answer] * 50
    add(page)
    expect(message(page)).to_contain_text("Connecting...")
    expect(message(page)).to_contain_text(f"Not saved: {reason}.")
    expect(message(page).get_by_role("button", name="Try again")).to_be_visible()
    expect(message(page).get_by_role("button", name="Discard")).to_be_visible()
    assert entry(page, "add")["reason"] == ("offline" if reason == "no connection" else "server")
    if answer != "drop":
        sent = site.sent("/api/add")
        assert len(sent) > 3 and len({p["client_id"] for p in sent}) == 1
    assert page.input_value("#what") == "Coffee"


def test_a_retry_that_gets_through_saves(page, site):
    site.script = [(500, {}), "drop"]
    add(page)
    wait(page, "async () => window.saved.length === 1")
    assert entry(page, "add") is None
    assert len({p["client_id"] for p in site.sent("/api/add")}) == 1


@pytest.mark.parametrize("status", [400, 403, 404, 409, 422])
def test_a_refusal_shows_the_error_and_forgets_the_entry(page, site, status):
    site.script = [(status, {"error": "No such account."})]
    add(page)
    expect(message(page)).to_have_text("No such account.")
    assert entry(page, "add") is None and len(site.sent("/api/add")) == 1
    assert page.input_value("#what") == "Coffee"
    assert page.locator("#what").is_editable()
    add(page, "Tea")
    wait(page, "async () => window.saved.length === 1")
    expect(message(page)).to_be_hidden()


# ---------------------------------------------------------------- time


def test_a_server_that_never_answers_ends_within_35_seconds(context, site):
    context.add_init_script("sessionStorage.setItem('limits', '{}')")  # the real ones
    page = context.new_page()
    start = datetime(2026, 1, 5, 12)
    page.clock.install(time=start)
    page.clock.pause_at(start + timedelta(seconds=1))
    page.goto(site.url)
    page.wait_for_function("() => window.saving && window.saved")
    site.script = ["hold"] * 20
    add(page)
    until(page, lambda: entry(page, "add"))
    elapsed = 0
    while not page.locator("#add button", has_text="Try again").count() and elapsed < 40000:
        page.clock.run_for(500)
        page.wait_for_timeout(30)
        elapsed += 500
    assert 30000 <= elapsed <= 36000, elapsed
    expect(message(page)).to_contain_text("Not saved: no connection.")
    assert len(site.sent("/api/add")) in (5, 6)


def test_nothing_shows_for_the_first_second_and_a_second_press_sends_nothing(context, site):
    context.add_init_script("sessionStorage.setItem('limits', JSON.stringify({notice: 1000}))")
    page = open_page(context, site)
    site.script = ["hold"]
    add(page)
    page.click("#add-button")
    page.wait_for_timeout(300)
    expect(message(page)).to_be_hidden()
    assert page.locator("#what").is_editable()
    expect(message(page)).to_have_text("Connecting...")
    assert not page.locator("#what").is_editable() and page.locator("#kind").is_disabled()
    page.click("#add-button")
    site.gate.set()
    wait(page, "async () => window.saved.length === 1")
    assert len(site.sent("/api/add")) == 1
    assert page.locator("#what").is_editable() and page.locator("#kind").is_enabled()


def test_no_attempt_starts_while_the_page_is_hidden(page, site):
    site.script = [(500, {})] * 50
    add(page)
    until(page, lambda: len(site.received) >= 1)
    page.evaluate("Object.defineProperty(document, 'hidden', {get: () => true, configurable: true})")
    page.wait_for_timeout(300)
    before = len(site.received)
    page.wait_for_timeout(500)
    assert len(site.received) == before
    expect(message(page)).to_contain_text("Not saved: the server has a problem.")  # the time runs on the clock


def test_a_page_being_hidden_makes_one_attempt_and_goes_on_when_it_is_back(page, site):
    page.evaluate("saving.limits.total = 10000")
    site.script = [(500, {})] * 2
    page.evaluate("Object.defineProperty(document, 'hidden', {get: () => !window.back, configurable: true})")
    page.evaluate("""() => { saving.send({key: 'amount', url: '/api/level', adds: false, body: {level: 1},
        label: 'Amount', keepalive: true, saved: () => window.saved.push('amount')}); }""")
    until(page, lambda: len(site.received) == 1)
    page.wait_for_timeout(400)
    assert len(site.received) == 1
    page.evaluate("() => { window.back = true; document.dispatchEvent(new Event('visibilitychange')); }")
    wait(page, "async () => window.saved.length === 1")
    assert len(site.received) == 3 and len({sent["client_id"] for _, sent in site.received}) == 1


# ---------------------------------------------------------------- the same id, or a new one


def test_a_lost_answer_then_try_again_writes_once(page, site):
    site.script = ["lose"] * 50
    add(page)
    expect(message(page)).to_contain_text("Not saved")
    assert not page.locator("#what").is_editable()
    site.script = []
    page.click("#add >> text=Try again")
    wait(page, "async () => window.saved.length === 1")
    sent = site.sent("/api/add")
    assert len(sent) > 1 and all(p == sent[0] for p in sent)  # one id, one body: the server writes it once


def test_an_edited_value_gets_a_new_id(page, site):
    site.script = ["drop"] * 50
    page.fill("#level-input", "4")
    page.click("#level-button")
    expect(message(page, "#level")).to_contain_text("Not saved")
    assert page.locator("#level-input").is_editable()
    first = entry(page, "level")
    site.script = []
    page.fill("#level-input", "5")
    page.click("#level >> text=Try again")
    wait(page, "async () => window.saved.length === 1")
    sent = site.sent("/api/level")
    assert [p["level"] for p in sent] == ["5"] and sent[0]["client_id"] != first["id"]
    assert page.input_value("#level-input") == "5"
    assert not page.evaluate("ui.unsavedInput()")


def test_a_newer_value_waits_for_the_attempt_in_flight(page, site):
    site.script = ["hold"]
    page.fill("#level-input", "4")
    page.click("#level-button")
    until(page, lambda: len(site.received) == 1)
    page.fill("#level-input", "5")
    page.click("#level-button")
    page.wait_for_timeout(300)
    assert len(site.received) == 1
    site.gate.set()
    wait(page, "async () => window.saved.length === 1")
    assert [p["level"] for p in site.sent("/api/level")] == ["4", "5"]
    assert page.evaluate("window.saved") == ["5"]
    assert entry(page, "level") is None


def test_after_saving_only_what_was_sent_is_cleared(page, site):
    site.script = ["hold"]
    page.fill("#level-input", "4")
    page.click("#level-button")
    until(page, lambda: len(site.received) == 1)
    page.fill("#level-input", "7")
    site.gate.set()
    wait(page, "async () => window.saved.length === 1")
    assert page.input_value("#level-input") == "7" and page.evaluate("ui.unsavedInput()")


# ---------------------------------------------------------------- remembering


def fail_add(page, site, what="Coffee"):
    site.script = ["drop"] * 50
    page.select_option("#kind", "fun")
    add(page, what)
    expect(message(page)).to_contain_text("Not saved")
    site.script = []


def test_a_reload_refills_the_form_and_sends_nothing(page, site):
    fail_add(page, site)
    page.reload()
    wait(page, "async () => !!window.saved")
    expect(message(page)).to_contain_text("Not saved: no connection.")
    assert [page.input_value(f"#{name}") for name in ("what", "amount", "kind")] == ["Coffee", "4.50", "fun"]
    assert not page.locator("#what").is_editable()
    expect(page.locator("#save-status")).to_be_hidden()
    assert not site.received
    page.click("#add-button")  # the form's own button tries again, with what was sent
    wait(page, "async () => window.saved.length === 1")
    assert page.input_value("#what") == "" and page.input_value("#kind") == "food"
    assert entry(page, "add") is None


def test_the_next_page_goes_on_with_a_send_cut_off(context, site):
    page = open_page(context, site)
    patient(page)
    site.script = ["hold", (500, {}), "hold"]
    add(page)
    until(page, lambda: len(site.received) == 1)
    page.close()
    again = open_page(context, site)
    expect(again.locator("#what")).to_have_value("Coffee")
    until(again, lambda: len(site.received) == 3)
    site.gate.set()
    wait(again, "async () => window.saved.length === 1")
    sent = site.sent("/api/add")
    assert len(sent) == 3 and all(payload == sent[0] for payload in sent)  # one id, one body
    expect(message(again)).to_be_hidden()
    assert again.input_value("#what") == "" and again.locator("#what").is_editable()
    assert entry(again, "add") is None


def test_a_send_cut_off_reads_not_saved_when_its_time_is_up(context, site):
    page = open_page(context, site)
    site.script = ["hold"]
    add(page)
    until(page, lambda: len(site.received) == 1)
    sent = site.sent("/api/add")[0]
    page.goto("about:blank")
    page.wait_for_timeout(FAST["total"])
    again = open_page(context, site)
    expect(message(again)).to_contain_text("Not saved: the app closed before the server answered.")
    assert again.input_value("#what") == "Coffee"
    again.wait_for_timeout(300)
    assert len(site.received) == 1  # nothing without a press
    again.click("#add >> text=Try again")
    wait(again, "async () => window.saved.length === 1")
    assert site.sent("/api/add") == [sent, sent]


def test_discard_asks_first(page, site):
    fail_add(page, site)
    asked = []
    page.once("dialog", lambda dialog: (asked.append(dialog.message), dialog.dismiss()))
    page.click("#add >> text=Discard")
    expect(message(page)).to_contain_text("Not saved")
    assert asked == ["Discard?"] and entry(page, "add")
    page.once("dialog", lambda dialog: dialog.accept())
    page.click("#add >> text=Discard")
    expect(message(page)).to_be_hidden()
    assert entry(page, "add") is None and page.input_value("#what") == ""
    assert page.input_value("#kind") == "food" and page.locator("#what").is_editable()
    assert page.evaluate("saving.idle()")


def test_another_page_shows_a_line_that_opens_the_entrys_page_in_a_new_tab(page, site, context):
    fail_add(page, site)
    page.goto(f"{site.url}/other")
    line = page.locator("#save-status")
    expect(line).to_contain_text("Not saved: Coffee $4.50.")
    link = line.get_by_role("link", name="Open")
    expect(link).to_have_attribute("target", "_blank")
    expect(link).to_have_attribute("rel", "noopener")
    with context.expect_page() as opened:
        link.click()
    tab = opened.value
    expect(message(tab)).to_contain_text("Not saved: no connection.")
    assert page.url == f"{site.url}/other"
    expect(line).to_contain_text("Not saved: Coffee $4.50.")
    tab.click("#add >> text=Try again")
    wait(tab, "async () => window.saved.length === 1")
    expect(line).to_be_hidden()  # saved over there: nothing left to open
    assert len(site.sent("/api/add")) == 1


def test_the_logins_own_page_offers_no_open(page, site):
    """It stands in the tab that "Log in" opened, which must not be led to a second copy of the page."""
    fail_add(page, site)
    site.login_in_shell = True
    page.goto(f"{site.url}/login")
    page.wait_for_function("() => window.saving && window.saved")
    page.wait_for_timeout(300)
    expect(page.locator("#save-status")).to_be_hidden()
    page.goto(f"{site.url}/other")
    expect(page.locator("#save-status")).to_contain_text("Coffee")


def test_another_tab_releases_what_is_discarded_or_saved_there(context, site):
    first = open_page(context, site)
    fail_add(first, site)
    other = open_page(context, site, "/other")
    expect(other.locator("#save-status")).to_contain_text("Coffee")
    second = open_page(context, site)
    expect(message(second)).to_contain_text("Not saved")
    second.click("#add >> text=Try again")
    wait(second, "async () => window.saved.length === 1")
    expect(message(first)).to_be_hidden()
    expect(other.locator("#save-status")).to_be_hidden()
    assert first.input_value("#what") == "" and first.locator("#what").is_editable()


@pytest.mark.parametrize("button, answer, shown, unsaved", [
    ("Discard", "ok", "3", False),
    ("Try again", (409, {"error": "Too high."}), "4", True),
], ids=["discarded", "refused"])
def test_a_value_another_tab_gave_up_is_not_taken_as_saved(context, site, button, answer, shown, unsaved):
    first = open_page(context, site)
    site.script = ["drop"] * 50
    first.fill("#level-input", "4")
    first.click("#level-button")
    expect(message(first, "#level")).to_contain_text("Not saved")
    second = open_page(context, site)
    expect(message(second, "#level")).to_contain_text("Not saved")
    site.script = [answer]
    second.once("dialog", lambda dialog: dialog.accept())
    second.click(f"#level >> text={button}")
    expect(message(first, "#level")).to_be_hidden()
    assert first.input_value("#level-input") == shown
    assert first.evaluate("ui.unsavedInput()") is unsaved


# What the browser does on Back to a page it kept: its scripts go on, and no storage event told them anything.
BACK = "() => window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}))"


def test_back_to_a_kept_page_drops_the_entry_settled_on_another(page, site):
    fail_add(page, site)
    page.evaluate(BACK)
    expect(message(page)).to_contain_text("Not saved")
    empty_device(page)
    page.evaluate(BACK)
    expect(message(page)).to_be_hidden()
    assert page.input_value("#what") == "" and page.locator("#what").is_editable()


def test_back_to_a_kept_page_takes_away_the_line_of_a_settled_entry(page, site):
    fail_add(page, site)
    page.goto(f"{site.url}/other")
    expect(page.locator("#save-status")).to_contain_text("Coffee")
    empty_device(page)
    page.evaluate(BACK)
    expect(page.locator("#save-status")).to_be_hidden()


def test_back_to_a_kept_page_keeps_what_the_device_could_not_store(page, site):
    page.evaluate(FULL)
    fail_add(page, site)
    page.evaluate(BACK)
    expect(message(page)).to_contain_text("Not saved")
    assert page.input_value("#what") == "Coffee"


def test_a_full_device_still_sends(page, site):
    page.evaluate(FULL)
    add(page)
    wait(page, "async () => window.saved.length === 1")


def test_an_app_shows_a_remembered_entry_in_its_own_box(page, site):
    site.script = [(500, {})] * 50
    page.evaluate("""() => saving.send({key: 'amount:rent', url: '/api/level', adds: false, body: {level: 9},
        label: 'Rent 9'})""")
    expect(page.locator("#request-feedback")).to_contain_text("Not saved")
    page.goto(f"{site.url}/other")
    site.script = []
    assert page.evaluate("saving.unsaved('amount:').then((all) => all.map((e) => [e.key, e.body.level]))") == [
        ["amount:rent", 9]]
    page.evaluate("""() => {
      const notice = document.body.appendChild(document.createElement('p'));
      notice.id = 'own';
      saving.unsaved('amount:', () => ({notice, saved: () => window.saved.push('rent')}));
    }""")
    expect(page.locator("#own")).to_contain_text("Not saved: the server has a problem.")
    expect(page.locator("#save-status")).to_be_hidden()
    assert len(site.sent("/api/level")) > 0
    before = len(site.received)
    page.click("#own >> text=Try again")
    wait(page, "async () => window.saved.length === 1")
    assert len(site.received) == before + 1


def test_a_page_opened_after_the_login_reads_you_were_logged_out(page, site):
    site.logged_in = False
    add(page)
    expect(message(page)).to_contain_text("Not saved: you're logged out.")
    site.logged_in = True
    page.reload()
    expect(message(page)).to_contain_text("Not saved: you were logged out.")
    expect(message(page).get_by_role("link")).to_have_count(0)
    expect(message(page)).not_to_contain_text("come back")
    assert page.input_value("#what") == "Coffee"
    page.click("#add >> text=Try again")
    wait(page, "async () => window.saved.length === 1")


# ---------------------------------------------------------------- the device's store


# Writes down, in order: each finished write to the store with its durability, each send, each "Not saved".
TRACE = """
window.trace = [];
const transaction = IDBDatabase.prototype.transaction;
IDBDatabase.prototype.transaction = function (...args) {
  const tx = transaction.apply(this, args);
  if (tx.mode === 'readwrite') tx.addEventListener('complete', () => window.trace.push(`${tx.durability} write`));
  return tx;
};
const send = window.fetch;
window.fetch = (...args) => { window.trace.push('send'); return send(...args); };
document.addEventListener('DOMContentLoaded', () => new MutationObserver(() => {
  if (document.getElementById('add')?.textContent.includes('Not saved') && window.trace.at(-1) !== 'told') {
    window.trace.push('told');
  }
}).observe(document.body, {subtree: true, childList: true, characterData: true}));
"""

# A write of another tab that takes its time: until `letGo()` nothing else reads or writes the store.
HOLD_STORE = """() => new Promise((resolve) => {
  indexedDB.open('saving', 1).onsuccess = ({target: {result: db}}) => {
    const store = db.transaction('entries', 'readwrite').objectStore('entries');
    const spin = () => { resolve(); if (!window.free) store.count().onsuccess = spin; else db.close(); };
    window.letGo = () => { window.free = true; };
    spin();
  };
})"""


@pytest.fixture
def busy(context, site):
    """Another tab that holds the store until `busy.evaluate("letGo()")`."""
    other = open_page(context, site, "/other")
    yield other
    other.evaluate("window.letGo?.()")


def test_the_entry_is_on_disk_before_the_first_attempt_and_the_reason_before_the_message(context, site):
    context.add_init_script(TRACE)
    page = open_page(context, site)
    site.script = [(401, {})]
    add(page)
    expect(message(page)).to_contain_text("Not saved: you're logged out.")
    assert page.evaluate("window.trace") == ["strict write", "send", "strict write", "told"]
    assert entry(page, "add")["reason"] == "login"


def test_a_killed_browser_keeps_the_entry(playwright, tmp_path, site):
    def killed(act):
        context = playwright.chromium.launch_persistent_context(tmp_path / "profile")
        page = open_page(context, site)
        page.evaluate("(limits) => Object.assign(saving.limits, limits)", FAST)
        result = act(page)
        for pid in subprocess.check_output(["pgrep", "-f", f"user-data-dir={tmp_path}"], text=True).split():
            try:
                os.kill(int(pid), signal.SIGKILL)
            except ProcessLookupError:
                pass
        with contextlib.suppress(Error):  # it went before the call did
            context.close()
        return result

    def press(page):
        site.script = ["hold"] + ["drop"] * 100
        add(page)
        until(page, lambda: site.received)

    def look(page):  # its time not up, the page that opens has gone on with it
        expect(message(page)).to_contain_text("Not saved: no connection.")
        assert page.input_value("#what") == "Coffee"
        site.script = ["drop"] * 50
        page.click("#add >> text=Try again")
        expect(message(page)).to_contain_text("Not saved: no connection.")

    killed(press)
    killed(look)
    killed(lambda page: expect(message(page)).to_contain_text("Not saved: no connection."))


def test_a_second_press_while_the_write_is_pending_sends_nothing_more(page, site, busy):
    busy.evaluate(HOLD_STORE)
    add(page)
    page.click("#add-button")
    page.wait_for_timeout(400)
    assert not site.received
    page.click("#add-button")
    busy.evaluate("letGo()")
    wait(page, "async () => window.saved.length === 1 && saving.idle()")
    assert len(site.received) == 1


def test_a_store_that_does_not_answer_holds_a_send_up_only_so_long(page, site, busy):
    page.evaluate("saving.limits.store = 300")
    busy.evaluate(HOLD_STORE)
    add(page)
    wait(page, "async () => window.saved.length === 1")
    busy.evaluate("letGo()")
    assert entry(page, "add") is None  # the late write is followed by its removal


@pytest.mark.parametrize("broken", [
    "indexedDB.constructor.prototype.open = () => { throw new DOMException('denied', 'SecurityError'); };",
    "indexedDB.constructor.prototype.open = () => ({});",
], ids=["refused", "hangs"])
def test_a_store_that_does_not_open_still_sends_and_keeps_the_page_right(context, site, broken):
    context.add_init_script(broken)
    page = open_page(context, site)
    page.evaluate("saving.limits.store = 200")
    fail_add(page, site)
    page.evaluate(BACK)
    page.wait_for_timeout(300)
    expect(message(page)).to_contain_text("Not saved: no connection.")
    assert page.evaluate("saving.unsaved().then((all) => all.map((entry) => entry.key))") == ["add"]
    page.click("#add >> text=Try again")
    wait(page, "async () => window.saved.length === 1")
    assert not page.errors, page.errors


def test_a_full_device_leaves_no_older_value_behind(page, site):
    site.script = [(500, {})] * 100
    send(page)
    expect(page.locator("#own")).to_contain_text("Not saved")
    assert entry(page, "amount:rent")["body"] == {"level": 9}
    page.evaluate(FULL)
    send(page, level=8)
    expect(page.locator("#own")).to_contain_text("Connecting...")
    expect(page.locator("#own")).to_contain_text("Not saved")
    assert entry(page, "amount:rent") is None


LEAVE = """(sent) => (sent === 'pagehide' ? window : document).addEventListener(sent, () =>
    saving.send({key: 'amount', url: '/api/level', adds: false, body: {level: 7}, label: 'Amount 7', keepalive: true}))"""
leaving = pytest.mark.parametrize("sent", ["pagehide", "visibilitychange"])


@leaving
def test_a_page_being_left_keeps_the_entry_and_makes_its_attempt(page, site, sent):
    site.script = ["lose"] * 50
    page.evaluate(LEAVE, sent)
    page.goto(f"{site.url}/other")
    expect(page.locator("#save-status")).to_contain_text("Not saved: Amount 7.")
    assert entry(page, "amount")["reason"] == "offline"
    assert len({payload["client_id"] for payload in site.sent("/api/level")}) == 1


@leaving
def test_a_value_saved_as_the_page_was_left_is_not_reported(page, site, sent):
    patient(page)
    page.add_init_script("""document.addEventListener('DOMContentLoaded', () => {
      window.said = [];
      const status = document.getElementById('save-status');
      if (status) new MutationObserver(() => { if (status.textContent) window.said.push(status.textContent); })
        .observe(status, {childList: true, subtree: true, characterData: true});
    })""")
    page.evaluate(LEAVE, sent)
    page.goto(f"{site.url}/other")
    page.wait_for_function("() => window.saving && window.saved")
    wait(page, "async () => saving.idle()")
    page.wait_for_timeout(500)
    assert page.evaluate("window.said") == [] and page.evaluate("saving.unsaved()") == []
    assert page.evaluate("Object.keys(localStorage)") == []
    assert len({payload["client_id"] for payload in site.sent("/api/level")}) == 1


@leaving
def test_an_entry_survives_a_page_that_goes_before_the_disk_has_it(page, site, busy, sent):
    # The browser drops a transaction still waiting when its page goes: here behind another tab's.
    site.script = ["drop"] * 50
    busy.evaluate(HOLD_STORE)
    page.evaluate(LEAVE, sent)
    page.goto(f"{site.url}/other")
    busy.evaluate("letGo()")
    expect(page.locator("#save-status")).to_contain_text("Not saved: Amount 7.")
    until(page, lambda: page.evaluate("Object.keys(localStorage)") == [])  # moved to the disk
    assert entry(page, "amount")["body"] == {"level": 7}


def test_a_press_cut_off_before_the_disk_has_it_is_sent_by_the_next_page(page, site, busy):
    patient(page)
    busy.evaluate(HOLD_STORE)
    add(page)
    page.goto(f"{site.url}/other")
    assert not site.received
    busy.evaluate("letGo()")
    until(page, lambda: len(site.received) == 1)
    wait(page, "async () => saving.idle()")
    assert page.evaluate("window.refreshed") == 1  # it may have been drawn before the save
    assert entry(page, "add") is None


def test_the_next_page_shows_a_send_as_any_page_does(page, site):
    page.evaluate("sessionStorage.setItem('limits', JSON.stringify({attempt: 1000, pause: 100, total: 5000, notice: 400}))")
    site.script = ["hold", "hold"]
    add(page)
    until(page, lambda: len(site.received) == 1)
    page.goto(f"{site.url}/other")
    line = page.locator("#save-status")
    until(page, lambda: len(site.received) == 2)
    expect(line).to_be_hidden()
    expect(line).to_have_text("Connecting...")
    site.gate.set()
    expect(line).to_be_hidden()
    assert page.evaluate("saving.idle()") and entry(page, "add") is None


def test_a_refusal_the_next_page_gets_names_the_entry_and_keeps_the_text(context, page, site):
    patient(page)
    site.script = ["hold", (409, {"error": "Too much."})]
    add(page)
    until(page, lambda: len(site.received) == 1)
    page.goto(f"{site.url}/other")
    expect(page.locator("#request-feedback")).to_contain_text("Coffee $4.50: Too much.")
    line = page.locator("#save-status")
    expect(line).to_contain_text("Not saved: Coffee $4.50.")
    with context.expect_page() as opened:
        line.get_by_role("link", name="Open").click()
    page = opened.value  # the entry's own page, in a tab of its own
    expect(message(page)).to_contain_text("Not saved: the server refused it.")
    assert page.input_value("#what") == "Coffee" and len(site.received) == 2  # nothing without a press
    site.script = [(409, {"error": "Too much."})]
    page.click("#add >> text=Try again")
    expect(message(page)).to_have_text("Too much.")
    assert page.input_value("#what") == "Coffee" and page.locator("#what").is_editable()
    assert entry(page, "add") is None


def test_a_newer_value_on_the_next_page_is_the_last_to_arrive(page, site):
    patient(page)
    site.script = ["hold", "hold"]
    page.fill("#level-input", "4")
    page.click("#level-button")
    until(page, lambda: len(site.received) == 1)
    page.reload()
    until(page, lambda: len(site.received) == 2)
    expect(page.locator("#level-input")).to_have_value("4")
    page.fill("#level-input", "5")
    page.click("#level-button")
    page.wait_for_timeout(200)
    assert len(site.received) == 2  # waits for the older one
    site.gate.set()
    wait(page, "async () => window.saved.length === 1 && saving.idle()")
    page.reload()
    page.wait_for_function("() => window.saving && window.saved")
    page.wait_for_timeout(300)
    assert [sent["level"] for sent in site.sent("/api/level")] == ["4", "4", "5"]
    assert page.evaluate("saving.unsaved()") == []


def test_an_older_entry_left_in_another_tab_gives_way_to_a_newer_one(context, site):
    first = open_page(context, site)
    patient(first)
    site.script = ["drop"]
    first.fill("#level-input", "4")
    first.evaluate("Object.defineProperty(document, 'hidden', {get: () => !window.back, configurable: true})")
    first.evaluate("document.getElementById('level').requestSubmit()")
    second = open_page(context, site, "/other")
    second.evaluate("""() => saving.send({key: 'level', url: '/api/level', adds: false, body: {level: '5'},
        label: 'Level 5'})""")
    first.evaluate("() => { window.back = true; document.dispatchEvent(new Event('visibilitychange')); }")
    first.wait_for_timeout(500)
    assert site.sent("/api/level")[-1]["level"] == "5"
    assert [sent["level"] for sent in site.sent("/api/level")].count("5") == 1
    assert first.evaluate("saving.idle()") and entry(first, "level") is None


def test_two_tabs_send_an_entry_once(context, site):
    first = open_page(context, site)
    patient(first)
    site.script = ["hold"]
    add(first)
    until(first, lambda: len(site.received) == 1)
    second = open_page(context, site)
    expect(second.locator("#what")).to_have_value("Coffee")  # it knows of it, and waits for the attempt under way
    second.wait_for_timeout(200)
    site.gate.set()
    wait(first, "async () => window.saved.length === 1")
    wait(second, "async () => saving.idle()")
    assert len(site.received) == 1 and second.evaluate("window.saved") == []
    assert second.input_value("#what") == "" and second.locator("#what").is_editable()
    expect(message(second)).to_be_hidden()


def test_a_saved_value_is_not_taken_as_discarded_while_it_leaves_the_device(page, site, busy):
    add(page)
    wait(page, "async () => window.saved.length === 1")
    site.script = ["hold"]
    page.fill("#level-input", "4")
    page.click("#level-button")
    until(page, lambda: len(site.received) == 2)
    busy.evaluate(HOLD_STORE)
    site.gate.set()
    page.wait_for_timeout(200)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    page.wait_for_timeout(200)
    busy.evaluate("letGo()")
    wait(page, "async () => window.saved.length === 2")
    assert page.input_value("#level-input") == "4" and not page.evaluate("ui.unsavedInput()")


def test_a_form_already_open_shows_the_entry_the_page_goes_on_with(context, site):
    second = open_page(context, site)
    first = open_page(context, site)
    patient(first)
    patient(second)
    site.script = [(500, {})] * 3
    add(first)
    until(first, lambda: len(site.received) >= 1)
    first.close()
    second.fill("#what", "Tea")
    second.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    wait(second, "async () => window.saved.length === 1")
    assert second.evaluate("saved") == ["Coffee"] and second.input_value("#what") == "Tea"  # its own text stays
    second.click("#add-button")
    wait(second, "async () => window.saved.length === 2")
    assert [sent["what"] for sent in site.sent("/api/add")][-2:] == ["Coffee", "Tea"]


def test_an_entry_only_the_slot_could_keep_is_shown_by_the_next_page(context, site):
    context.add_init_script("indexedDB.constructor.prototype.open = () => { throw new DOMException('no', 'UnknownError'); };")
    page = open_page(context, site)
    fail_add(page, site)
    page.reload()
    expect(message(page)).to_contain_text("Not saved: no connection.")
    page.click("#add >> text=Try again")
    wait(page, "async () => window.saved.length === 1")
    assert page.evaluate("Object.keys(localStorage)") == []


def test_a_kept_page_is_redrawn_when_its_entry_went_unseen(page, site):
    fail_add(page, site)
    empty_device(page)
    page.evaluate(BACK)
    page.wait_for_function("() => window.refreshed === 1")


def test_the_line_waits_for_an_attempt_begun_before_the_time_was_up(page, site):
    page.evaluate("sessionStorage.setItem('limits', JSON.stringify({attempt: 10000, pause: 100, total: 3000, notice: 200}))")
    site.script = ["hold", "hold"]
    add(page)
    until(page, lambda: len(site.received) == 1)
    page.goto(f"{site.url}/other")
    until(page, lambda: len(site.received) == 2)
    page.wait_for_timeout(3500)
    expect(page.locator("#save-status")).to_have_text("Connecting...")
    site.gate.set()
    expect(page.locator("#save-status")).to_be_hidden()
    assert page.evaluate("saving.idle()")


def test_waiting_for_another_tab_takes_nothing_from_an_attempt(page, site):
    page.evaluate("Object.assign(saving.limits, {attempt: 500, total: 5000})")
    page.evaluate("""() => { navigator.locks.request('saving:level', () => new Promise((r) => { window.pass = r; })); }""")
    page.fill("#level-input", "4")
    page.click("#level-button")
    page.wait_for_timeout(1000)
    assert not site.received
    page.evaluate("pass()")
    wait(page, "async () => window.saved.length === 1")
    assert len(site.received) == 1


def test_the_tab_in_view_goes_on_for_one_in_the_background(context, site):
    first = open_page(context, site)
    patient(first)
    site.script = [(500, {})]
    add(first)
    until(first, lambda: len(site.received) == 1)
    first.evaluate("Object.defineProperty(document, 'hidden', {get: () => true, configurable: true})")
    second = open_page(context, site, "/other")
    until(second, lambda: len(site.received) >= 2)
    wait(first, "async () => saving.idle()")
    assert len({sent["client_id"] for sent in site.sent("/api/add")}) == 1
    assert first.input_value("#what") == "" and entry(first, "add") is None


def test_an_entry_too_big_for_the_slot_still_reaches_the_disk(page, site):
    site.script = [(500, {})] * 50
    page.evaluate("localStorage.setItem('saving:entry:amount', JSON.stringify({key: 'amount', id: 'older', since: 1}))")
    page.evaluate("""() => { saving.send({key: 'amount', url: '/api/level', adds: false, label: 'Long',
        body: {level: 'x'.repeat(6e6)}}); }""")
    assert page.evaluate("Object.keys(localStorage)") == []
    until(page, lambda: entry(page, "amount"))
    page.goto(f"{site.url}/other")
    expect(page.locator("#save-status")).to_contain_text("Not saved: Long.")
    assert len(entry(page, "amount")["body"]["level"]) == 6_000_000


def test_a_send_cut_off_then_logged_out_says_so(page, site):
    patient(page)
    site.script = ["hold"]
    add(page)
    until(page, lambda: len(site.received) == 1)
    site.logged_in = False
    page.reload()
    expect(message(page)).to_contain_text("Not saved: you're logged out.")
    page.reload()
    expect(message(page)).to_contain_text("Not saved: you were logged out.")
    assert len(site.received) == 2 and page.input_value("#what") == "Coffee"


def test_an_entry_is_gone_also_when_the_app_leaves_the_page_in_saved(page, site):
    for _ in range(5):
        page.evaluate("""() => { saving.send({key: 'amount', url: '/api/level', adds: false, body: {level: 7},
            label: 'Amount 7', saved: () => location.assign('/other?left')}); }""")
        page.wait_for_url("**/other?left")
        page.wait_for_function("() => window.saving && window.saved")
        assert page.evaluate("saving.unsaved()") == []
        page.goto(site.url)


def test_an_answer_removes_only_its_own_entry(page, site):
    site.script = ["hold"]
    page.fill("#level-input", "4")
    page.click("#level-button")
    until(page, lambda: site.received)
    page.evaluate(STORE, "(store) => { store.clear(); return store.put({key: 'level', id: 'newer', label: 'Level 5'}); }")
    site.gate.set()
    wait(page, "async () => window.saved.length === 1")
    assert entry(page, "level")["id"] == "newer"


def test_the_reason_does_not_bring_back_an_entry_that_went_meanwhile(page, site):
    site.script = ["hold"]
    page.fill("#level-input", "4")
    page.click("#level-button")
    until(page, lambda: site.received)
    empty_device(page)
    page.evaluate("saving.limits.total = 100")  # the attempt under way is the last
    expect(message(page, "#level")).to_contain_text("Not saved")
    assert entry(page, "level") is None


def test_typing_before_the_refill_is_kept_and_the_entry_is_named(page, site, busy):
    fail_add(page, site)
    busy.evaluate(HOLD_STORE)
    page.reload()
    page.wait_for_function("() => window.saving && window.saved")
    assert page.input_value("#what") == ""
    page.fill("#what", "Tea")
    busy.evaluate("letGo()")
    expect(message(page)).to_contain_text("Not saved: no connection. Coffee $4.50")
    assert page.input_value("#what") == "Tea" and page.locator("#what").is_editable()
    page.click("#add-button")  # the unsaved entry first: one per form
    wait(page, "async () => window.saved.length === 1")
    assert page.input_value("#what") == "Tea" and page.evaluate("saved") == ["Coffee"]
    page.click("#add-button")
    wait(page, "async () => window.saved.length === 2")
    assert [sent["what"] for _, sent in site.received] == ["Coffee", "Tea"]


def test_a_value_typed_before_the_refill_is_what_try_again_sends(page, site, busy):
    site.script = ["drop"] * 50
    page.fill("#level-input", "4")
    page.click("#level-button")
    expect(message(page, "#level")).to_contain_text("Not saved")
    site.script = []
    busy.evaluate(HOLD_STORE)
    page.reload()
    page.wait_for_function("() => window.saving && window.saved")
    page.fill("#level-input", "5")
    busy.evaluate("letGo()")
    expect(message(page, "#level")).to_contain_text("Not saved")
    page.click("#level >> text=Try again")
    wait(page, "async () => window.saved.length === 1")
    assert [sent["level"] for _, sent in site.received] == ["5"] and entry(page, "level") is None


@pytest.fixture
def named(page, site, busy):
    """A form with newer text, and an unsaved entry that was read too late to be shown in it."""
    fail_add(page, site)
    busy.evaluate(HOLD_STORE)
    page.reload()
    page.wait_for_function("() => window.saving && window.saved")
    page.fill("#what", "Tea")
    page.select_option("#kind", "fun")  # as in the entry
    busy.evaluate("letGo()")
    expect(message(page)).to_contain_text("Coffee $4.50")
    return page


def test_discarding_a_named_entry_leaves_the_newer_text_alone(named):
    named.once("dialog", lambda dialog: dialog.accept())
    named.click("#add >> text=Discard")
    expect(message(named)).to_be_hidden()
    assert named.input_value("#what") == "Tea" and named.input_value("#kind") == "fun"
    assert entry(named, "add") is None


def test_a_refused_named_entry_is_named_with_the_error(named, site):
    site.script = [(400, {"error": "Too much."})]
    named.click("#add >> text=Try again")
    expect(message(named)).to_have_text("Coffee $4.50: Too much.")
    assert named.input_value("#what") == "Tea"


def test_a_press_before_the_refill_waits_for_it(page, site, busy):
    fail_add(page, site)
    busy.evaluate(HOLD_STORE)
    page.reload()
    page.wait_for_function("() => window.saving && window.saved")
    add(page, "Tea", "2")
    page.click("#add-button")
    page.wait_for_timeout(200)
    assert not site.received
    busy.evaluate("letGo()")
    wait(page, "async () => window.saved.length === 1 && saving.idle()")
    assert [sent["what"] for _, sent in site.received] == ["Coffee"]  # not replaced unseen, and sent once
    assert page.input_value("#what") == "Tea"


def test_a_send_before_the_page_knows_an_unsaved_row_does_not_replace_it(page, site, busy):
    site.script = [(500, {})] * 50
    send(page, "x:1", 9, adds=True)
    expect(page.locator("#own")).to_contain_text("Not saved")
    site.script = []
    before = len(site.received)
    busy.evaluate(HOLD_STORE)
    page.reload()
    page.wait_for_function("() => window.saving && window.saved")
    page.evaluate("() => { saving.unsaved('x:', () => ({})); }")
    send(page, "x:1", 8, adds=True)
    busy.evaluate("letGo()")
    wait(page, "async () => saving.idle()")
    assert [sent["level"] for _, sent in site.received[before:]] == [9]


def test_a_press_on_a_page_hidden_right_after_still_makes_its_attempt(page, site, busy):
    busy.evaluate(HOLD_STORE)
    add(page)
    page.wait_for_timeout(100)
    page.evaluate("Object.defineProperty(document, 'hidden', {get: () => true, configurable: true})")
    busy.evaluate("letGo()")
    until(page, lambda: len(site.received) == 1)


def test_a_failed_write_does_not_take_away_a_newer_value(page, site, busy):
    page.evaluate("""() => {
      const put = IDBObjectStore.prototype.put;
      IDBObjectStore.prototype.put = function (...args) {
        if (!window.fail) { this.transaction.commit = () => {}; window.fail = () => this.transaction.abort(); }
        return put.apply(this, args);
      };
    }""")
    site.script = [(500, {})] * 50
    busy.evaluate(HOLD_STORE)
    send(page, level=9)
    page.wait_for_function("() => window.fail")
    send(page, level=8)
    page.evaluate("fail()")
    busy.evaluate("letGo()")
    expect(page.locator("#own")).to_contain_text("Not saved")
    assert entry(page, "amount:rent")["body"] == {"level": 8}


def test_an_app_callback_that_throws_does_not_stop_later_presses(context, site):
    page = open_page(context, site)
    site.script = ["drop"] * 50
    page.evaluate("""() => { saving.send({key: 'x', url: '/api/level', adds: false, body: {level: 1}, label: 'X',
        discarded: () => { throw new Error('the app broke'); }}); }""")
    expect(page.locator("#request-feedback")).to_contain_text("Not saved")
    site.script = []
    empty_device(page)
    page.evaluate(BACK)
    until(page, lambda: page.errors)
    assert page.errors == ["the app broke"]
    add(page)
    wait(page, "async () => window.saved.length === 1")


def test_a_replaced_value_is_not_taken_as_discarded(page, site, context):
    site.script = ["drop"] * 50
    send(page)
    expect(page.locator("#own")).to_contain_text("Not saved")
    site.script = []
    other = open_page(context, site, "/other")
    # Saved and gone before this tab has looked.
    other.evaluate("""() => saving.send({key: 'amount:rent', url: '/api/level', adds: false, body: {level: 8},
        label: 'Level 8'})""")
    expect(page.locator("#own")).to_be_hidden()
    assert page.evaluate("window.saved") == []


def test_returning_to_a_tab_that_missed_a_message_releases_its_entry(page, site):
    fail_add(page, site)
    empty_device(page)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(message(page)).to_be_hidden()
    assert page.input_value("#what") == ""


def test_idle_counts_an_entry_that_is_still_being_read(page, site, busy):
    fail_add(page, site)
    busy.evaluate(HOLD_STORE)
    page.reload()
    page.wait_for_function("() => window.saving && window.saved")
    page.evaluate("() => { window.answer = 'waiting'; saving.idle().then((ok) => { window.answer = ok; }); }")
    page.wait_for_timeout(200)
    assert page.evaluate("window.answer") == "waiting"
    busy.evaluate("letGo()")
    wait(page, "async () => window.answer !== 'waiting'")
    assert page.evaluate("window.answer") is False


def test_a_redraw_shows_an_entry_at_once_also_where_the_device_could_not_keep_it(page, site):
    page.evaluate(FULL)
    site.script = [(500, {})] * 50
    send(page)
    expect(page.locator("#own")).to_contain_text("Not saved")
    shown = page.evaluate("""() => {
      const notice = document.body.appendChild(document.createElement('p'));
      saving.unsaved('amount:', () => ({notice}));
      return notice.textContent;
    }""")
    assert shown.startswith("Not saved: the server has a problem.")


def test_a_new_entry_shows_in_the_line_of_an_open_tab(page, site, context):
    other = open_page(context, site, "/other")
    fail_add(page, site)
    expect(other.locator("#save-status")).to_contain_text("Not saved: Coffee $4.50.")


@pytest.fixture
def keeping(playwright, site):
    """A page in a browser that keeps pages for Back. The headless shell keeps none, nor does any browser one marked
    no-store."""
    try:
        browser = playwright.chromium.launch(channel="chromium", ignore_default_args=["--disable-back-forward-cache"])
    except Error:
        pytest.skip("needs the full Chromium: playwright install chromium")
    site.cache_control = "no-cache"
    page = open_page(browser.new_context(), site)
    page.evaluate("(limits) => { Object.assign(saving.limits, limits); window.kept = true; }", FAST)
    yield page
    browser.close()


def back(page, site):
    # Not go_back(): it waits for a load that never comes. Delayed, so evaluate() returns before the page goes.
    page.evaluate("setTimeout(() => history.back())")
    page.wait_for_url(site.url + "/", wait_until="commit")


def test_back_to_a_page_the_browser_really_kept(keeping, site):
    fail_add(keeping, site)
    keeping.goto(f"{site.url}/other")
    empty_device(keeping)
    back(keeping, site)
    expect(message(keeping)).to_be_hidden()
    assert keeping.evaluate("window.kept") is True and keeping.input_value("#what") == ""


@pytest.mark.parametrize("answer", ["hold", (500, {})], ids=["mid-send", "between-tries"])
def test_back_to_a_page_left_while_it_was_sending(keeping, site, answer):
    keeping.evaluate("Object.assign(saving.limits, {total: 10000, pause: 1000})")
    site.script = [answer]
    add(keeping)
    until(keeping, lambda: len(site.received) == 1)
    keeping.goto(f"{site.url}/other")
    until(keeping, lambda: len(site.received) == 2)
    wait(keeping, "async () => saving.idle()")
    back(keeping, site)
    keeping.wait_for_function("() => window.saving && window.saved")
    keeping.wait_for_timeout(1500)
    assert keeping.input_value("#what") == "" and keeping.locator("#what").is_editable()
    expect(message(keeping)).to_be_hidden()
    assert len(site.received) == 2



@leaving
def test_back_to_a_kept_page_that_sent_a_value_as_it_was_left(keeping, site, sent):
    keeping.evaluate("Object.assign(saving.limits, {total: 10000, pause: 1000})")
    keeping.evaluate("sessionStorage.setItem('limits', JSON.stringify({total: 10000}))")
    site.script = ["hold"]
    keeping.evaluate(LEAVE, sent)
    keeping.goto(f"{site.url}/other")
    until(keeping, lambda: len(site.received) == 2)  # the page kept for Back holds nothing up
    wait(keeping, "async () => saving.idle()")
    back(keeping, site)
    keeping.wait_for_function("() => window.saving && window.saved")
    keeping.wait_for_timeout(1500)
    assert keeping.evaluate("saving.unsaved()") == [] and keeping.evaluate("saving.idle()")
    assert len({payload["client_id"] for payload in site.sent("/api/level")}) == 1


# ---------------------------------------------------------------- taps


def row(page, name):
    return page.locator(f"#row-{name}")


def test_a_tap_paints_at_once_and_is_not_remembered(page, site):
    site.script = ["hold"]
    page.evaluate("void tap('milk')")
    expect(row(page, "milk")).to_have_text("milk true")
    assert entry(page, "tick:milk") is None
    site.gate.set()
    wait(page, "async () => window.saved.length === 1")


def test_three_failed_taps_go_back_into_one_message(page, site):
    site.script = ["drop"] * 100
    page.evaluate("for (const id of ['milk', 'eggs', 'rice']) void tap(id)")
    toast = page.locator("#request-feedback .toast")
    expect(toast).to_have_count(1)
    expect(toast).to_contain_text("Not saved: no connection. milk and 2 more went back.")
    expect(toast.get_by_role("button", name="Discard")).to_have_count(0)
    for name in ("milk", "eggs", "rice"):
        expect(row(page, name)).to_have_text(f"{name} false")
    assert page.evaluate("saving.idle()") is False
    site.script = []
    toast.get_by_role("button", name="Try again").click()
    wait(page, "async () => window.saved.length === 3")
    expect(toast).to_have_count(0)
    expect(row(page, "rice")).to_have_text("rice true")
    assert page.evaluate("window.refreshed") == 1


def test_closing_the_tap_message_drops_them_and_the_app_refreshes_on_return(page, site):
    site.script = ["drop"] * 50
    page.evaluate("void tap('milk')")
    page.click("#request-feedback [data-toast-close]")
    assert page.evaluate("saving.idle()") is True
    assert page.evaluate("window.refreshed") == 0
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    assert page.evaluate("window.refreshed") == 1


def stays_after_ten_minutes_away(page):
    page.evaluate("window.stayed = true")
    page.evaluate(AWAY, 11)
    page.wait_for_timeout(300)
    assert page.evaluate("window.stayed === true"), "reloaded"


def reloads_after_ten_minutes_away(page):
    with page.expect_navigation():
        page.evaluate(AWAY, 11)


@pytest.mark.parametrize("end", ["sent", "closed"])
def test_a_failed_taps_message_holds_off_the_resume_reload(page, site, end):
    site.script = ["drop"] * 50
    page.evaluate("void tap('milk')")
    toast = page.locator("#request-feedback .toast")
    expect(toast).to_contain_text("Not saved: no connection.")
    stays_after_ten_minutes_away(page)
    site.script = []
    if end == "sent":
        toast.get_by_role("button", name="Try again").click()
        wait(page, "async () => window.saved.length === 1")
    else:
        toast.locator("[data-toast-close]").click()
    reloads_after_ten_minutes_away(page)


# A button without fields: nothing else on the page would hold the reload. Its message is in a toast, or in its form.
BARE_BUTTONS = pytest.mark.parametrize("button, where", [
    ("#hx-button", "#request-feedback .toast"), ("#bare-button", "#bare .save-notice"),
], ids=["toast", "notice"])


def open_with_a_bare_form(context, site):
    site.main = MAIN + '''<form id="bare" method="post" action="/plain">
      <button type="submit" id="bare-button">Clear</button><p data-save-notice hidden></p></form>'''
    return open_page(context, site)


@BARE_BUTTONS
def test_a_button_that_could_not_send_holds_off_the_resume_reload(context, site, button, where):
    page = open_with_a_bare_form(context, site)
    site.healthy = False
    page.click(button)
    expect(page.locator(where)).to_contain_text("Not saved: no connection.")
    stays_after_ten_minutes_away(page)
    site.healthy, site.script = True, ["stay"]  # the page that sent stays, to be looked at
    page.locator(where).get_by_role("button", name="Try again").click()
    until(page, lambda: len(site.received) == 1)
    expect(page.locator(where)).to_be_hidden()
    reloads_after_ten_minutes_away(page)


# Back after 10 minutes, a send's time is up: a reload before its message shows would lose it without a trace.
def test_a_tap_still_retrying_holds_off_the_resume_reload(page, site):
    patient(page)
    site.script = ["drop"] * 1000
    page.evaluate("void tap('milk')")
    stays_after_ten_minutes_away(page)
    toast = page.locator("#request-feedback .toast")
    expect(toast).to_contain_text("Not saved: no connection.")
    site.script = []
    toast.get_by_role("button", name="Try again").click()
    wait(page, "async () => window.saved.length === 1")
    assert [p["id"] for p in site.sent("/api/tick")] == ["milk"]
    reloads_after_ten_minutes_away(page)


def test_a_tap_on_its_way_holds_off_the_resume_reload_until_it_is_saved(page, site):
    patient(page)
    site.script = ["hold"]
    page.evaluate("void tap('milk')")
    until(page, lambda: site.received)
    stays_after_ten_minutes_away(page)
    site.gate.set()
    wait(page, "async () => window.saved.length === 1")
    reloads_after_ten_minutes_away(page)


@BARE_BUTTONS
def test_a_write_still_being_checked_holds_off_the_resume_reload(context, site, button, where):
    page = open_with_a_bare_form(context, site)
    patient(page)
    site.healthy = False
    page.click(button)
    expect(page.locator(where)).to_contain_text("Connecting...")
    stays_after_ten_minutes_away(page)
    expect(page.locator(where)).to_contain_text("Not saved: no connection.")
    assert not site.received
    site.healthy, site.script = True, ["stay"]
    page.locator(where).get_by_role("button", name="Try again").click()
    until(page, lambda: len(site.received) == 1)
    expect(page.locator(where)).to_be_hidden()
    reloads_after_ten_minutes_away(page)


@pytest.mark.parametrize("end", ["saved", "dropped"])
def test_a_checked_write_on_its_way_holds_off_the_resume_reload_until_it_ends(page, site, end):
    site.script = ["hold"]
    page.click("#hx-button")
    until(page, lambda: site.received)
    stays_after_ten_minutes_away(page)
    if end == "saved":
        site.gate.set()
        page.wait_for_selector("#done")
    else:
        page.evaluate("htmx.trigger('#hx-button', 'htmx:abort')")
    reloads_after_ten_minutes_away(page)


def test_two_taps_under_one_key_keep_the_order_and_the_confirmed_state(page, site):
    site.script = ["hold"]
    page.evaluate("void tap('milk', true)")
    until(page, lambda: len(site.received) == 1)
    site.script = ["drop"] * 50
    page.evaluate("void tap('milk', false)")
    expect(row(page, "milk")).to_have_text("milk false")
    page.wait_for_timeout(300)
    assert len(site.received) == 1  # the second waits for the first
    site.gate.set()
    expect(page.locator("#request-feedback")).to_contain_text("went back")
    expect(row(page, "milk")).to_have_text("milk true")  # what the server confirmed last


def test_the_second_of_two_taps_that_both_fail_goes_back_to_the_first_state(page, site):
    site.script = ["hold"] + ["drop"] * 50
    page.evaluate("void tap('milk', true)")
    until(page, lambda: len(site.received) == 1)
    page.evaluate("void tap('milk', false)")
    expect(page.locator("#request-feedback")).to_contain_text("went back")
    expect(row(page, "milk")).to_have_text("milk false")


def test_a_swap_during_a_send_keeps_the_taps_state(page, site):
    site.script = ["hold"]
    page.evaluate("void tap('milk')")
    page.evaluate("""() => htmx.swap('#rows', '<p id="row-milk">milk false</p>', {swapStyle: 'innerHTML'})""")
    expect(row(page, "milk")).to_have_text("milk true")
    site.gate.set()


# ---------------------------------------------------------------- data-save-refuse-unsaved


REFUSED = "Not logged: try again or discard the unsaved one first."
REFUSING = (MAIN.replace('<form id="add">', '<form id="add" data-save-refuse-unsaved>')
            .replace('<form id="level">', '<form id="level" data-save-refuse-unsaved>'))


@pytest.fixture
def refusing(page, site):
    """The page's forms take no press over an unsaved entry."""
    site.main = REFUSING
    page.reload()
    page.wait_for_function("() => window.saving && window.saved")
    return page


@pytest.mark.parametrize("way_out", ["Try again", "Discard"])
def test_a_press_over_an_unsaved_entry_sends_nothing_and_says_so(refusing, site, way_out):
    fail_add(refusing, site)
    held = entry(refusing, "add")
    refusing.click("#add-button")
    expect(message(refusing)).to_contain_text(REFUSED)
    expect(message(refusing)).to_have_attribute("role", "status")
    refusing.evaluate("document.getElementById('add').requestSubmit()")
    refusing.wait_for_timeout(300)
    assert not site.received and entry(refusing, "add") == held
    refusing.once("dialog", lambda dialog: dialog.accept())
    refusing.click(f"#add button >> text={way_out}")
    expect(message(refusing)).to_be_hidden()
    add(refusing, "Tea", "2")
    expected = ["Coffee", "Tea"] if way_out == "Try again" else ["Tea"]
    wait(refusing, f"async () => window.saved.length === {len(expected)}")
    assert [sent["what"] for _, sent in site.received] == expected


def test_a_refused_value_can_still_be_changed_and_tried_again(refusing, site):
    site.script = ["drop"] * 50
    refusing.click("#level-button")
    expect(message(refusing, "#level")).to_contain_text("Not saved")
    site.script = []
    refusing.fill("#level-input", "9")
    refusing.click("#level-button")
    expect(message(refusing, "#level")).to_contain_text(REFUSED)
    refusing.wait_for_timeout(300)
    assert not site.received
    refusing.click("#level button >> text=Try again")
    wait(refusing, "async () => window.saved.length === 1")
    assert [sent["level"] for _, sent in site.received] == ["9"]


def test_a_refusing_form_waits_for_the_refill_and_then_refuses(refusing, site, busy):
    fail_add(refusing, site)
    busy.evaluate(HOLD_STORE)
    refusing.reload()
    refusing.wait_for_function("() => window.saving && window.saved")
    add(refusing, "Tea", "2")
    refusing.wait_for_timeout(200)
    assert not site.received
    expect(message(refusing)).to_be_hidden()
    busy.evaluate("letGo()")
    expect(message(refusing)).to_contain_text(f"{REFUSED} Coffee $4.50")  # the form shows what was typed since
    refusing.wait_for_timeout(300)
    assert not site.received and entry(refusing, "add")["body"]["what"] == "Coffee"


def test_a_refusing_form_sends_nothing_while_the_store_does_not_answer(refusing, site, busy):
    fail_add(refusing, site)
    busy.evaluate(HOLD_STORE)
    refusing.reload()
    refusing.wait_for_function("() => window.saving && window.saved")
    refusing.evaluate("saving.limits.store = 200")
    add(refusing, "Tea", "2")
    expect(message(refusing)).to_have_text("Not logged: this device didn't answer in time. Press again.")
    refusing.wait_for_timeout(300)
    assert not site.received
    busy.evaluate("letGo()")
    expect(message(refusing)).to_contain_text("Not saved: no connection. Coffee $4.50")
    assert not site.received and entry(refusing, "add")["body"]["what"] == "Coffee"


def test_a_press_over_another_tabs_unsaved_entry_shows_it_and_sends_nothing(refusing, site, context):
    other = open_page(context, site)
    fail_add(refusing, site)
    held = entry(refusing, "add")
    add(other, "Tea", "2")
    expect(message(other)).to_contain_text(f"{REFUSED} Coffee $4.50")
    other.wait_for_timeout(300)
    assert not site.received and entry(other, "add") == held
    other.click("#add button >> text=Try again")
    expect(message(refusing)).to_be_hidden()
    assert [sent["what"] for _, sent in site.received] == ["Coffee"]
    assert other.input_value("#what") == "Tea" and not other.errors


def test_a_press_while_another_tab_sends_adds_nothing(refusing, site, context):
    other = open_page(context, site)
    patient(other)
    patient(refusing)
    site.script = ["hold"]
    add(refusing)
    until(refusing, lambda: len(site.received) == 1)
    add(other, "Tea", "2")
    other.wait_for_timeout(300)
    site.gate.set()
    wait(refusing, "async () => window.saved.length === 1")
    wait(other, "async () => saving.idle()")
    assert [sent["what"] for _, sent in site.received] == ["Coffee"]
    assert other.input_value("#what") == "Tea" and not other.errors


def test_a_refusing_form_with_nothing_unsaved_takes_the_press_at_once(refusing, site):
    wait(refusing, "async () => saving.idle()")  # the device has been read
    for what in ("Coffee", "Tea"):  # also after a save
        # What the fields hold at the press is sent, and a copy is on the device before the submit event is over.
        assert refusing.evaluate("""(what) => {
          const form = document.getElementById('add');
          form.what.value = what;
          form.requestSubmit();
          form.reset();
          return localStorage.getItem('saving:entry:add') !== null;
        }""", what)
        wait(refusing, f"async () => window.saved.includes('{what}')")
    assert [sent["what"] for _, sent in site.received] == ["Coffee", "Tea"]


def test_a_form_without_the_attribute_tries_its_unsaved_entry_on_a_press(page, site):
    fail_add(page, site)
    page.click("#add-button")
    wait(page, "async () => window.saved.length === 1")
    assert [sent["what"] for _, sent in site.received] == ["Coffee"]
    expect(message(page)).to_be_hidden()


# ---------------------------------------------------------------- what the app is told, and one key shared


def send(page, key="amount:rent", level=9, adds=False):
    """A box outside a form, with its own notice and the app's callbacks."""
    page.evaluate("""([key, level, adds]) => {
      const notice = document.getElementById('own')
        || Object.assign(document.body.appendChild(document.createElement('p')), {id: 'own'});
      void saving.send({key, url: '/api/level', adds, notice, body: {level}, label: `Level ${level}`,
        discarded: (body) => window.saved.push(`discarded ${body.level}`),
        refused: (error, body) => window.saved.push(`refused ${body.level}: ${error} [${notice.textContent}]`)});
    }""", [key, level, adds])


def discard(page):
    page.once("dialog", lambda dialog: dialog.accept())
    page.click("#own >> text=Discard")


def test_discard_tells_the_app(page, site):
    site.script = ["drop"] * 50
    send(page)
    expect(page.locator("#own")).to_contain_text("Not saved")
    page.once("dialog", lambda dialog: dialog.dismiss())
    page.click("#own >> text=Discard")
    assert page.evaluate("window.saved") == []
    discard(page)
    expect(page.locator("#own")).to_be_hidden()
    assert page.evaluate("window.saved") == ["discarded 9"]


def test_a_discard_in_another_tab_tells_the_app(context, site):
    first = open_page(context, site)
    site.script = ["drop"] * 50
    send(first)
    expect(first.locator("#own")).to_contain_text("Not saved")
    second = open_page(context, site)
    second.evaluate("""() => {
      const notice = document.body.appendChild(document.createElement('p'));
      notice.id = 'own';
      saving.unsaved('amount:', () => ({notice}));
    }""")
    discard(second)
    wait(first, "async () => window.saved.length === 1")
    assert first.evaluate("window.saved") == ["discarded 9"]
    expect(first.locator("#own")).to_be_hidden()


def test_a_refusal_after_try_again_tells_the_app(page, site):
    site.script = ["drop"] * 50
    send(page)
    expect(page.locator("#own")).to_contain_text("Not saved")
    site.script = [(409, {"error": "The amount changed."})]
    page.click("#own >> text=Try again")
    wait(page, "async () => window.saved.length === 1")
    assert page.evaluate("window.saved") == ["refused 9: The amount changed. [The amount changed.]"]


def test_a_refused_tap_tells_the_app_also_from_the_message(page, site):
    page.evaluate("""() => {
      window.retap = () => saving.tap({key: 'tick:milk', url: '/api/tick', body: {id: 'milk'}, label: 'milk',
        from: false, to: true, paint: (state) => { document.getElementById('row-milk').textContent = `milk ${state}`; },
        refused: (error, body) => window.saved.push(`${body.id}: ${error} [${document.getElementById('row-milk').textContent}]`)});
    }""")
    site.script = ["drop"] * 50
    page.evaluate("void retap()")
    toast = page.locator("#request-feedback .toast")
    expect(toast).to_contain_text("went back")
    site.script = [(409, {"error": "Gone."})]
    toast.get_by_role("button", name="Try again").click()
    wait(page, "async () => window.saved.length === 1")
    assert page.evaluate("window.saved") == ["milk: Gone. [milk false]"]


def test_a_refusal_toast_stays_through_the_redraw_after_it(page, site):
    site.script = [(409, {"error": "It is no longer on the list."})]
    page.evaluate("void tap('milk')")
    toast = page.locator("#request-feedback .toast--error")
    expect(toast).to_contain_text("It is no longer on the list.")
    # What ui.js does at the end of any request that succeeded, such as the redraw.
    page.evaluate("""() => document.body.dispatchEvent(new CustomEvent('htmx:afterRequest',
      { bubbles: true, detail: { elt: document.body, successful: true, failed: false, xhr: { status: 200, getResponseHeader: () => null } } }))""")
    expect(toast).to_contain_text("It is no longer on the list.")
    toast.get_by_role("button").click()
    expect(toast).to_have_count(0)


def test_a_tap_clears_the_unsaved_value_under_its_key(page, site):
    site.script = ["drop"] * 50
    send(page, "tick:milk")
    expect(page.locator("#own")).to_contain_text("Not saved")
    site.script = []
    page.evaluate("void tap('milk')")
    wait(page, "async () => window.saved.length === 1")
    assert entry(page, "tick:milk") is None
    expect(page.locator("#own")).to_be_hidden()
    page.goto(f"{site.url}/other")
    expect(page.locator("#save-status")).to_be_hidden()


def test_a_tap_that_replaces_an_added_entry_unlocks_its_form(page, site):
    fail_add(page, site)
    assert not page.locator("#what").is_editable()
    page.evaluate("""void saving.tap({key: 'add', url: '/api/tick', body: {id: 'add'}, label: 'add',
        from: false, to: true, paint: () => {}})""")
    expect(message(page)).to_be_hidden()
    assert page.locator("#what").is_editable() and page.locator("#kind").is_enabled()


def test_a_tap_after_a_reload_clears_the_value_no_one_holds(page, site):
    site.script = ["drop"] * 50
    send(page, "tick:milk")
    expect(page.locator("#own")).to_contain_text("Not saved")
    page.reload()
    wait(page, "async () => !!window.saved")
    expect(page.locator("#save-status")).to_contain_text("Level 9")
    site.script = ["drop"] * 50
    page.evaluate("void tap('milk')")
    expect(page.locator("#save-status")).to_be_hidden()
    assert entry(page, "tick:milk") is None


def test_a_tap_that_replaces_a_send_in_flight_goes_back_to_its_own_state(page, site):
    site.script = ["hold"]
    send(page, "tick:milk")
    until(page, lambda: len(site.received) == 1)
    site.script = ["drop"] * 50
    page.evaluate("void tap('milk')")
    site.gate.set()
    expect(page.locator("#request-feedback")).to_contain_text("went back")
    expect(row(page, "milk")).to_have_text("milk false")
    assert entry(page, "tick:milk") is None


@pytest.mark.parametrize("adds", [False, True], ids=["sets", "adds"])
def test_a_send_takes_its_key_out_of_the_failed_taps(page, site, adds):
    site.script = ["drop"] * 100
    page.evaluate("for (const id of ['milk', 'eggs']) void tap(id)")
    toast = page.locator("#request-feedback .toast")
    expect(toast).to_contain_text("milk and 1 more went back.")
    site.script = []
    send(page, "tick:milk", adds=adds)
    expect(toast).to_contain_text("eggs went back.")
    until(page, lambda: len(site.sent("/api/level")) == 1)
    toast.get_by_role("button", name="Try again").click()
    wait(page, "async () => window.saved.length === 1")
    assert [p["id"] for p in site.sent("/api/tick")] == ["eggs"]


# ---------------------------------------------------------------- refetch with wait


def refetch(page):
    page.evaluate("""() => { window.drawn = false;
      ui.refetch('/region', {target: '#region', swap: 'outerHTML', wait: true}).then((ok) => { window.drawn = ok; }); }""")


def test_a_waiting_refetch_never_replaces_typed_text(page, site):
    page.fill("#typed", "half a word")
    refetch(page)
    page.wait_for_timeout(200)
    page.locator("#typed").blur()
    page.wait_for_timeout(200)
    assert page.input_value("#typed") == "half a word" and site.stamp == 0
    page.fill("#typed", "")
    page.locator("#typed").blur()
    wait(page, "async () => window.drawn === true")
    assert site.stamp == 1 and page.inner_text("#stamp") == "stamp 1"


def test_a_waiting_refetch_drops_an_answer_that_arrives_after_typing_began(page, site):
    page.route("**/region", lambda route: (page.wait_for_timeout(300), route.continue_()))
    refetch(page)
    page.fill("#typed", "typed meanwhile")
    page.wait_for_timeout(600)
    assert page.input_value("#typed") == "typed meanwhile" and page.inner_text("#stamp") == "stamp 0"
    page.fill("#typed", "")
    page.locator("#typed").blur()
    wait(page, "async () => window.drawn === true")


def test_a_waiting_refetch_tries_again_after_a_lost_connection(page, site, context):
    context.set_offline(True)
    refetch(page)
    page.wait_for_timeout(400)
    assert not page.evaluate("window.drawn")
    context.set_offline(False)
    page.evaluate("document.body.dispatchEvent(new CustomEvent('app:visible'))")
    wait(page, "async () => window.drawn === true")


def test_a_refetch_asked_again_shares_the_wait_and_draws_the_later_state(page, site):
    refetch(page)
    refetch(page)
    wait(page, "async () => window.drawn === true")
    page.wait_for_timeout(200)
    assert site.stamp in (1, 2) and page.inner_text("#stamp") == f"stamp {site.stamp}"


def test_a_refetch_without_the_region_does_not_wait(page, site):
    assert page.evaluate("ui.refetch('/region', {target: '#nowhere', wait: true})") is False


# ---------------------------------------------------------------- the connection check


def test_a_plain_form_keeps_its_text_while_the_server_is_away(page, site):
    site.healthy = False
    page.fill("#note", "keep me")
    page.click("#plain-keep")
    expect(message(page, "#plain")).to_have_text("Connecting...")
    expect(message(page, "#plain")).to_contain_text("Not saved: no connection.")
    assert not site.received and page.input_value("#note") == "keep me" and page.url == f"{site.url}/"
    assert page.locator("#note").is_editable()
    site.healthy = True
    page.click("#plain >> text=Try again")
    page.wait_for_url("**/other?sent=1")
    assert site.received == [("/plain", {"note": "keep me", "act": "keep"})]


def test_a_plain_form_is_sent_once_with_the_pressed_button_after_a_short_gap(page, site):
    site.healthy = False
    page.evaluate("window.ask = true")
    asked = []
    page.on("dialog", lambda dialog: (asked.append(dialog.message), dialog.accept()))
    page.fill("#note", "n")
    page.click("#plain-other")
    page.click("#plain-other")
    page.click("#plain-keep")
    page.wait_for_timeout(300)
    site.healthy = True
    page.wait_for_url("**/other?sent=1")
    page.wait_for_timeout(300)
    assert site.received == [("/other-plain", {"note": "n", "act": "other"})]
    assert asked == ["Sure?"]


def test_a_refused_confirmation_checks_nothing(page, site):
    page.evaluate("window.ask = true")
    page.on("dialog", lambda dialog: dialog.dismiss())
    page.fill("#note", "n")
    page.click("#plain-keep")
    page.wait_for_timeout(300)
    assert not site.received and site.health_requests == 0


def test_an_invalid_form_checks_nothing(page, site):
    page.click("#plain-keep")
    page.wait_for_timeout(300)
    assert not site.received and site.health_requests == 0


def test_an_htmx_form_asks_once_and_is_sent_once_with_the_button(page, site):
    site.healthy = False
    asked = []
    page.on("dialog", lambda dialog: (asked.append(dialog.message), dialog.accept()))
    page.fill("#memo", "m")
    page.click("#hx-go")
    page.click("#hx-go")
    expect(page.locator("#request-feedback")).to_contain_text("Connecting...")
    page.locator("#memo").focus()  # htmx forgets the pressed button when it loses the focus
    page.locator("#memo").blur()
    site.healthy = True
    page.wait_for_selector("#done")
    page.wait_for_timeout(300)
    assert site.received == [("/hx", {"memo": "m", "act": "go"})]
    assert asked == ["Send it?"]
    expect(page.locator("#request-feedback")).not_to_contain_text("Connecting...")


def test_an_htmx_write_without_a_server_keeps_the_text_and_offers_try_again(page, site):
    site.healthy = False
    page.on("dialog", lambda dialog: dialog.accept())
    page.fill("#memo", "m")
    page.click("#hx-go")
    toast = page.locator("#request-feedback .toast")
    expect(toast).to_contain_text("Not saved: no connection.")
    assert not site.received and page.input_value("#memo") == "m"
    site.healthy = True
    toast.get_by_role("button", name="Try again").click()
    page.wait_for_selector("#done")
    assert site.received == [("/hx", {"memo": "m", "act": "go"})]


def test_an_htmx_button_is_checked_too(page, site):
    site.healthy = False
    page.click("#hx-button")
    expect(page.locator("#request-feedback")).to_contain_text("Not saved: no connection.")
    assert not site.received
    site.healthy = True
    page.click("#hx-button")
    page.wait_for_selector("#done")
    assert [path for path, _ in site.received] == ["/hx-button"]
    expect(page.locator("#request-feedback")).not_to_contain_text("Not saved")


def test_two_writes_not_saved_keep_a_message_each(page, site):
    page.on("dialog", lambda dialog: dialog.accept())
    site.healthy = False
    page.fill("#memo", "m")
    page.click("#hx-go")
    toasts = page.locator("#request-feedback .toast--error")
    expect(toasts).to_have_count(1)
    page.click("#hx-button")
    expect(toasts).to_have_count(2)
    page.click("#hx-button")  # pressed again, a write replaces its own message only
    expect(page.locator("#request-feedback")).to_contain_text("Connecting...")
    expect(page.locator("#request-feedback")).not_to_contain_text("Connecting...")
    expect(toasts).to_have_count(2)
    site.healthy = True
    toasts.first.get_by_role("button", name="Try again").click()
    until(page, lambda: len(site.received) == 1)
    expect(toasts).to_have_count(1)
    toasts.get_by_role("button", name="Try again").click()
    until(page, lambda: len(site.received) == 2)
    expect(toasts).to_have_count(0)
    page.wait_for_timeout(300)
    assert site.received == [("/hx", {"memo": "m", "act": "go"}), ("/hx-button", {})]


def test_two_writes_from_script_not_saved_keep_a_message_each(page, site):
    # Without a source both come from <body>.
    site.healthy = False
    toasts = page.locator("#request-feedback .toast--error")
    for count, path in enumerate(["/hx-one", "/hx-two"], 1):
        page.evaluate("(path) => { htmx.ajax('POST', path, {target: '#answer'}); }", path)
        expect(toasts).to_have_count(count)
    site.healthy = True
    toasts.first.get_by_role("button", name="Try again").click()
    until(page, lambda: len(site.received) == 1)
    expect(toasts).to_have_count(1)
    toasts.get_by_role("button", name="Try again").click()
    until(page, lambda: len(site.received) == 2)
    expect(toasts).to_have_count(0)
    assert [path for path, _ in site.received] == ["/hx-one", "/hx-two"]


@pytest.mark.parametrize("gone, press", [("#hx-button", "#hx-button"), ("#plain", "#plain-keep")], ids=["htmx", "plain"])
def test_a_write_whose_control_a_redraw_removed_says_it_was_not_sent(page, site, gone, press):
    page.fill("#note", "hello")
    site.healthy = False
    page.click(press)
    until(page, lambda: site.health_requests > 0)
    page.evaluate("(gone) => document.querySelector(gone).remove()", gone)
    site.healthy = True
    expect(page.locator("#request-feedback .toast--error")).to_contain_text("Not saved: the page was updated meanwhile.")
    assert site.received == []


def test_undo_in_a_toast_waits_for_the_connection(page, site):
    page.on("dialog", lambda dialog: dialog.accept())
    page.fill("#memo", "undoable")
    page.click("#hx-go")
    undo = page.get_by_role("button", name="Undo")
    undo.wait_for()
    site.healthy = False
    undo.click()
    expect(page.locator("#request-feedback")).to_contain_text("Not saved: no connection.")
    expect(undo).to_be_visible()
    site.healthy = True
    page.get_by_role("button", name="Try again").click()
    until(page, lambda: len(site.sent("/undo")) == 1)
    expect(undo).to_have_count(0)


def test_gets_and_saving_sends_are_not_checked(page, site):
    refetch(page)
    wait(page, "async () => window.drawn === true")
    add(page)
    wait(page, "async () => window.saved.length === 1")
    page.evaluate("void tap('milk')")
    wait(page, "async () => window.saved.length === 2")
    assert site.health_requests == 0


COME_BACK = "Log in, then come back here and try again."
LOGGED_OUT = f"Not saved: you're logged out. {COME_BACK}"
LOGGED_IN = "You're logged in. Close this tab and go back to try again."


def log_in_from(context, site, link_or_button, page="/static/logged-in.html"):
    """Presses "Log in", which opens a tab of its own, and logs in there. The tab then holds no form."""
    with context.expect_page() as opened:
        link_or_button.click()
    tab = opened.value
    tab.wait_for_url(f"{site.url}/login?next={quote(page, safe='')}")
    site.logged_in = True
    tab.click("#in")
    tab.wait_for_url(site.url + page)
    expect(tab.locator("body")).to_have_text(LOGGED_IN)
    expect(tab.locator("form, input, select, textarea, button, a")).to_have_count(0)
    return tab


def test_a_plain_form_sent_after_the_login_expired_keeps_its_text(context, site):
    page = open_page(context, site, "/?month=2")
    site.logged_in = False
    page.fill("#note", "keep me")
    page.click("#plain-other")
    expect(message(page, "#plain")).to_contain_text(LOGGED_OUT)
    link = message(page, "#plain").get_by_role("link", name="Log in")
    expect(link).to_have_attribute("target", "_blank")
    expect(link).to_have_attribute("href", "/login?next=%2Fstatic%2Flogged-in.html")
    assert not site.received and site.health_requests == 1
    assert page.url == f"{site.url}/?month=2" and page.input_value("#note") == "keep me"
    log_in_from(context, site, link)
    assert page.url == f"{site.url}/?month=2" and page.input_value("#note") == "keep me"
    message(page, "#plain").get_by_role("button", name="Try again").click()
    page.wait_for_url("**/other?sent=1")
    assert site.received == [("/other-plain", {"note": "keep me", "act": "other"})]


def test_after_the_login_the_forms_own_button_sends_it_once(context, page, site):
    site.logged_in = False
    page.fill("#note", "n")
    page.click("#plain-keep")
    log_in_from(context, site, message(page, "#plain").get_by_role("link", name="Log in"))
    site.script = ["stay"]  # the page that sent stays, to be looked at
    page.click("#plain-keep")
    until(page, lambda: len(site.received) == 1)
    expect(message(page, "#plain")).to_be_hidden()
    page.wait_for_timeout(300)
    assert site.received == [("/plain", {"note": "n", "act": "keep"})]


def test_a_logged_out_toast_stays_after_log_in(context, page, site):
    page.evaluate("document.querySelector('#plain [data-save-notice]').remove()")
    site.logged_in = False
    page.fill("#note", "n")
    page.click("#plain-keep")
    toast = page.locator("#request-feedback .toast--error")
    expect(toast).to_contain_text(LOGGED_OUT)
    log_in_from(context, site, toast.get_by_role("button", name="Log in"))
    expect(toast).to_have_count(1)
    assert not site.received
    toast.get_by_role("button", name="Try again").click()
    page.wait_for_url("**/other?sent=1")
    assert site.received == [("/plain", {"note": "n", "act": "keep"})]


def test_an_htmx_write_after_the_login_expired_is_not_sent(context, page, site):
    page.on("dialog", lambda dialog: dialog.accept())
    site.logged_in = False
    page.fill("#memo", "m")
    page.click("#hx-go")
    toast = page.locator("#request-feedback .toast--error")
    expect(toast).to_contain_text(LOGGED_OUT)
    assert not site.received and page.input_value("#memo") == "m"
    log_in_from(context, site, toast.get_by_role("button", name="Log in"))
    toast.get_by_role("button", name="Try again").click()
    page.wait_for_selector("#done")
    expect(toast).to_have_count(0)
    assert site.received == [("/hx", {"memo": "m", "act": "go"})]


@pytest.mark.parametrize("health", [(401, {}), (303, {"Location": "/login"})], ids=["401", "redirect to login"])
def test_a_health_check_behind_the_login_reads_logged_out(page, site, health):
    site.health = health
    page.fill("#note", "n")
    page.click("#plain-keep")
    expect(message(page, "#plain")).to_contain_text(LOGGED_OUT)
    assert not site.received and page.input_value("#note") == "n"


@pytest.mark.parametrize("kind", ["saving form", "tap"])
def test_after_the_login_try_again_saves_once(context, page, site, kind):
    """A plain and an htmx form: the tests above."""
    site.logged_in = False
    if kind == "tap":
        page.evaluate("void tap('milk')")
        path, box = "/api/tick", page.locator("#request-feedback .toast--error")
        log_in, text = box.get_by_role("button", name="Log in"), "Not saved: you're logged out. milk went back."
    else:
        add(page)
        path, box = "/api/add", message(page)
        log_in, text = box.get_by_role("link", name="Log in"), "Not saved: you're logged out."
        expect(log_in).to_have_attribute("target", "_blank")
    expect(box).to_contain_text(f"{text} {COME_BACK}")
    log_in_from(context, site, log_in)
    assert page.url == f"{site.url}/" and len(site.sent(path)) == 1  # the refused one
    expect(box).to_contain_text(f"{text} {COME_BACK}")
    box.get_by_role("button", name="Try again").click()
    wait(page, "async () => window.saved.length === 1")
    expect(box).to_be_hidden()
    page.wait_for_timeout(300)
    assert len(site.sent(path)) == 2


@pytest.mark.parametrize("kind", ["saving form", "plain form"])
def test_the_login_ends_beside_the_scripts_wherever_they_are_served(context, site, kind):
    site.static, site.version = "/own/files", "?v=9"
    page = open_page(context, site)
    site.logged_in = False
    if kind == "plain form":
        page.fill("#note", "n")
        page.click("#plain-keep")
        box = message(page, "#plain")
    else:
        add(page)
        box = message(page)
    log_in_from(context, site, box.get_by_role("link", name="Log in"), "/own/files/logged-in.html?v=9")


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_logged_in_page_needs_no_script(browser, site, scheme):
    context = browser.new_context(java_script_enabled=False, color_scheme=scheme, is_mobile=True,
                                  viewport={"width": 320, "height": 640})
    try:
        page = context.new_page()
        page.goto(f"{site.url}/static/logged-in.html")
        expect(page.locator("body")).to_have_text(LOGGED_IN)
        expect(page).to_have_title("Logged in")  # no app's name
        assert page.evaluate("document.scripts.length") == 0
        assert page.evaluate("document.documentElement.scrollWidth") <= 320
        dark_text = page.evaluate("getComputedStyle(document.body).color") == "rgb(0, 0, 0)"
        assert dark_text is (scheme == "light")
    finally:
        context.close()


def test_the_entrys_name_stands_before_the_come_back_sentence(page, site):
    site.logged_in = False
    page.evaluate("void saving.send({key: 'rent', url: '/api/level', body: {level: 9}, label: 'Rent $9'})")
    expect(page.locator("#request-feedback .toast--error")).to_contain_text(
        f"Not saved: you're logged out. Rent $9. {COME_BACK}")


# ---------------------------------------------------------------- the saved copy and the lost save


@pytest.mark.parametrize("sent, words", [
    ("Fri, 25 Dec 2026 20:12:00 GMT", "Saved copy from Dec 25, 3:12 pm."),
    ("", "Saved copy."),
], ids=["dated", "no date"])
def test_a_marked_page_says_it_is_a_saved_copy(browser, site, sent, words):
    context = browser.new_context(timezone_id="America/New_York")
    try:
        site.html_attribute = f' data-saved-copy="{sent}"'
        page = open_page(context, site)
        expect(page.locator("#saved-copy")).to_contain_text(words)
        site.html_attribute = ""
        page.click("#saved-copy >> text=Reload")
        expect(page.locator("#saved-copy")).to_be_hidden()
    finally:
        context.close()


def test_todays_copy_names_only_the_time(page, site):
    page.evaluate("document.documentElement.dataset.savedCopy = new Date().toUTCString()")
    site.html_attribute = ""
    words = page.evaluate("""async () => {
      const script = document.createElement('script');
      script.src = '/static/js/ui.js?again';
      await new Promise((resolve) => { script.onload = resolve; document.head.append(script); });
      return document.getElementById('saved-copy').textContent;
    }""")
    assert words.startswith("Saved copy from ") and "," not in words and words.split()[4] in ("am.", "pm.")


def test_another_write_in_a_saving_form_leaves_its_message_alone(page, site):
    page.evaluate("""() => {
      const form = document.getElementById('level');
      form.insertAdjacentHTML('beforeend', '<button type="button" id="inner" hx-post="/hx-button" hx-swap="none">x</button>');
      form.querySelector('.save-notice, p[hidden]').dataset.saveNotice = '';
      htmx.process(form);
    }""")
    site.script = [(500, {})] * 50
    page.click("#level-button")
    expect(message(page, "#level")).to_contain_text("Not saved: the server has a problem.")
    site.healthy = False
    page.click("#inner")
    expect(page.locator("#request-feedback")).to_contain_text("Not saved: no connection.")
    expect(message(page, "#level")).to_contain_text("Not saved: the server has a problem.")
