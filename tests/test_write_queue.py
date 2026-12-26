"""write-queue.js: the shared offline write queue, in Chromium against a real server."""
from __future__ import annotations

import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright

import htmx_foundation
from test_foundation import HTMX

pytestmark = pytest.mark.browser

SCRIPTS = ("js/ui.js", "js/outbox-sync.js", "js/write-queue.js")
PAGE = """<!doctype html><html><head><meta charset="utf-8">
<link rel="stylesheet" href="/static/css/foundation.css">%s</head>
<body><main><p id="queue-status" class="queue-status" role="status" hidden></p>
<form id="form"></form><div id="rows"></div></main>
<script>
document.addEventListener("DOMContentLoaded", () => {
  window.synced = [];
  window.refreshed = 0;
  const options = new URLSearchParams(location.search);
  const legacy = options.has("legacy") ? [{
    database: "old-outbox", queue: "writes", parked: "failed",
    convert: (record, {parked}) => {
      window.beforeConvert?.(record);
      return {kind: "set", label: record.label, data: {amount: record.amount},
        ...(record.queuedAt ? {queued_at: record.queuedAt} : {}), ...(parked ? {error: record.error} : {})};
    },
  }] : [];
  // What the app's redraw answers, per tab and across a reload.
  window.redraws = [];
  sessionStorage.setItem("loads", Number(sessionStorage.getItem("loads") ?? 0) + 1);
  // The README's `refresh` that reloads, on a page that shows only "set".
  const reload = async ({retry} = {}) => {
    const shows = ["set"];
    if (retry && !retry.some((kind) => shows.includes(kind))) return [];
    const answer = await fetch(location.href).catch(() => null);
    if (!answer?.ok || answer.redirected) return false;
    await window.queue.shown(Date.now(), shows);
    location.reload();
    return shows;
  };
  const redraw = (asked) => {
    const mode = sessionStorage.getItem("redraw");
    if (mode === "reload") return reload(asked);
    if (mode?.startsWith("[")) return JSON.parse(mode); // the kinds it says it redrew
    if (mode === "fail") return false;
    if (mode === "reject") return Promise.reject(new Error("no redraw"));
    if (mode === "wait") return new Promise((resolve) => window.redraws.push(resolve));
    if (mode === "slow") return new Promise((resolve) => setTimeout(resolve, 12000, [])); // past REDRAW_EVERY
    return true;
  };
  window.queue = writeQueue.create({
    keepSent: options.has("keep"),
    name: "test",
    legacy,
    statusNote: "Totals don't include them.",
    kinds: {other: {url: "/api/set", body: (e) => ({name: e.key, amount: e.data.amount, seen: e.seen})}, set: {
      replaces: options.has("replaces"),
      url: "/api/set",
      body: (e) => ({name: e.key, amount: e.data.amount, seen: e.seen}),
      value: (e) => e.data.amount,
      typed: (e) => `$${e.data.amount}`,
      undone: (e) => (e.data.keep ? {data: {amount: e.data.keep}, label: `Kept ${e.label}`} : null),
    }},
    paint: (entries, refused) => {
      window.paintedRefused = refused.map((r) => r.data.amount);
      const rows = document.getElementById("rows");
      rows.replaceChildren(...entries.map((entry) => {
        const row = document.createElement("div");
        row.id = `row-${entry.key}`;
        row.append(`${entry.key} ${entry.data.amount} `, writeQueue.badge(entry));
        return row;
      }));
    },
    synced: (results) => { window.synced.push(...results.map((r) => r.entry.data.amount)); return redraw(results); },
    refresh: (asked) => { window.refreshed += 1; return redraw(asked); },
  });
});
</script></body></html>""" % "".join(f'<script src="/static/{path}" defer></script>' for path in SCRIPTS)


class Site:
    """POST /api/set answers from `script` (one item per request, then "ok") and records what arrived."""

    def __init__(self):
        self.received: list[dict] = []
        self.script: list = []  # "ok", "drop", or (status, body)
        self.hold: Event | None = None
        self.gate = Event()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self.handler())
        self.server.daemon_threads = True
        Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server.server_port}"

    def amounts(self):
        return [payload["amount"] for payload in self.received]

    def stop(self):
        if self.hold:
            self.hold.set()
        self.gate.set()
        self.server.shutdown()
        self.server.server_close()

    def handler(self):
        site = self

        class Handler(BaseHTTPRequestHandler):
            def send(self, status, content_type, body):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                path = urlsplit(self.path).path
                if path.startswith("/static/"):
                    asset = htmx_foundation.STATIC_DIR / path.removeprefix("/static/")
                    kind = "text/css" if path.endswith(".css") else "text/javascript"
                    return self.send(200, kind, asset.read_bytes())
                if path == "/moved":
                    self.send_response(303)
                    self.send_header("Location", "/elsewhere")
                    self.send_header("Content-Length", "0")
                    return self.end_headers()
                return self.send(200, "text/html", PAGE.encode())

            def do_POST(self):
                site.received.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                answer = site.script.pop(0) if site.script else "ok"
                if site.hold:
                    site.hold.wait(30)
                if answer == "hold":
                    site.gate.wait(30)
                    answer = "ok"
                if answer == "drop":
                    self.close_connection = True
                    return None
                status, body = (200, {"ok": True}) if answer == "ok" else answer
                return self.send(status, "application/json", json.dumps(body).encode())

            def log_message(self, format, *args):
                pass

        return Handler


@pytest.fixture
def site():
    fixture = Site()
    yield fixture
    fixture.stop()


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as playwright:
        instance = playwright.chromium.launch()
        yield instance
        instance.close()


@pytest.fixture
def context(browser):
    context = browser.new_context()
    yield context
    context.close()


@pytest.fixture
def page(context, site):
    return open_page(context, site)


def open_page(context, site, query=""):
    page = context.new_page()
    page.goto(f"{site.url}/{query}")
    page.wait_for_function("() => window.queue")
    return page


def add(page, amount, key="a", **extra):
    return page.evaluate(
        "(options) => window.queue.add(options)",
        {"kind": "set", "key": key, "data": {"amount": amount}, "label": f"Row {key}", "seen": [1], **extra},
    )


def entries(page):
    return page.evaluate("() => window.queue.list()")


def parked(page):
    return page.evaluate("""() => new Promise((resolve) => {
        const open = indexedDB.open('test-queue');
        open.onsuccess = () => {
            const read = open.result.transaction('parked').objectStore('parked').getAll();
            read.onsuccess = () => { open.result.close(); resolve(read.result); };
        };
    })""")


def wait_until(condition, timeout=10):
    end = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < end, "condition not met"
        time.sleep(0.05)


def set_hidden(page, hidden):
    page.evaluate("""(hidden) => {
        Object.defineProperty(document, 'hidden', {configurable: true, get: () => hidden});
        document.dispatchEvent(new Event('visibilitychange'));
    }""", hidden)


def reconnect(context, page):
    context.set_offline(False)
    wait_until(lambda: not entries(page))


def toast(page):
    return page.locator(".toast--error")


def test_an_online_write_is_sent_at_once_and_shows_no_mark(page, site):
    assert add(page, 5)["status"] == "sent"
    assert site.received == [{"client_id": site.received[0]["client_id"], "name": "a", "amount": 5, "seen": [1]}]
    page.wait_for_timeout(1200)
    assert entries(page) == []
    assert page.evaluate("window.synced") == [5]
    expect(page.locator("#queue-status")).to_be_hidden()
    expect(page.locator(".queued-mark")).to_have_count(0)


def test_offline_writes_show_the_mark_and_count_after_a_second(context, page, site):
    context.set_offline(True)
    assert add(page, 5)["status"] == "queued"
    expect(page.locator(".queued-mark")).to_be_hidden()
    expect(page.locator("#queue-status")).to_be_hidden()
    expect(page.locator(".queued-mark")).to_be_visible()
    expect(page.locator("#queue-status")).to_have_text("1 change is waiting to sync. Totals don't include them.")
    add(page, 6, key="b")
    expect(page.locator("#queue-status")).to_have_text("2 changes are waiting to sync. Totals don't include them.")
    reconnect(context, page)
    assert site.amounts() == [5, 6]
    expect(page.locator("#queue-status")).to_be_hidden()
    expect(page.locator(".queued-mark")).to_have_count(0)


def test_the_latest_write_under_a_key_replaces_the_waiting_one(context, page, site):
    context.set_offline(True)
    add(page, 5)
    add(page, 7, key="b")
    add(page, 6, seen=[99])
    assert [(e["key"], e["data"]["amount"], e["seen"]) for e in entries(page)] == [("b", 7, [1]), ("a", 6, [1])]
    reconnect(context, page)
    assert site.amounts() == [7, 6]


def test_replacing_an_entry_while_it_is_being_sent_sends_both_in_order(page, site):
    site.hold = Event()
    page.evaluate("() => { window.first = window.queue.add({kind: 'set', key: 'a', data: {amount: 5}, seen: [1]}); }")
    wait_until(lambda: site.amounts() == [5])
    page.evaluate("() => { window.second = window.queue.add({kind: 'set', key: 'a', data: {amount: 6}, seen: [1]}); }")
    wait_until(lambda: [e["data"]["amount"] for e in entries(page)] == [6])
    site.hold.set()
    wait_until(lambda: not entries(page))
    assert site.amounts() == [5, 6]
    assert site.received[1]["seen"] == [1, 5]
    assert page.evaluate("() => window.second.then((r) => r.status)") == "sent"


@pytest.mark.parametrize("answer", ["drop", (401, {}), (408, {}), (429, {}), (500, {}), (200, {"ok": False})])
def test_an_answer_that_says_neither_yes_nor_no_keeps_the_entry(page, site, answer):
    site.script = [answer]
    assert add(page, 5)["status"] == "queued"
    assert [e["claimed"] for e in entries(page)] == [False]
    assert parked(page) == []


def test_a_lost_answer_then_a_second_edit_compares_against_both_values(context, page, site):
    site.script = [(500, {})]
    add(page, 5)
    context.set_offline(True)
    add(page, 6)
    reconnect(context, page)
    assert site.received[-1]["seen"] == [1, 5]


def test_logged_out_keeps_the_entry_and_says_so(page, site):
    site.script = [(401, {})]
    add(page, 5)
    expect(toast(page)).to_contain_text("You're logged out.")
    expect(page.locator("#queue-status")).to_have_text("1 change will sync after you log in. Totals don't include them.")


REFUSAL = {"ok": False, "error": "It changed to $9 on the server.", "code": "changed", "current": 9, "retry": True}


def test_a_refused_write_is_parked_and_keep_mine_compares_with_the_current_value(page, site):
    site.script = [(409, REFUSAL)]
    assert add(page, 5)["status"] == "refused"
    expect(toast(page)).to_contain_text("Row a was not saved. You entered $5. It changed to $9 on the server.")
    assert entries(page) == []
    assert page.evaluate("window.refreshed") == 1  # the page shows what the server holds
    page.get_by_role("button", name="Keep mine").click()
    wait_until(lambda: len(site.received) == 2)
    assert site.received[1]["seen"] == [9]
    assert site.received[1]["client_id"] == site.received[0]["client_id"]
    wait_until(lambda: not parked(page))
    expect(toast(page)).to_have_count(0)


def test_parked_writes_show_one_at_a_time_and_survive_a_reload(context, site):
    page = open_page(context, site)
    site.script = [(404, {"ok": False, "error": "That row is gone.", "retry": False}), (422, {"ok": False, "error": "Too big."})]
    context.set_offline(True)
    add(page, 5)
    add(page, 6, key="b")
    reconnect(context, page)
    expect(toast(page)).to_contain_text("1 of 2. Row a was not saved.")
    expect(page.get_by_role("button", name="Retry")).to_have_count(0)
    page.reload()
    expect(toast(page)).to_contain_text("That row is gone.")
    page.get_by_role("button", name="Discard").click()
    expect(toast(page)).to_contain_text("Row b was not saved. You entered $6. Too big.")
    page.get_by_role("button", name="Retry").click()
    wait_until(lambda: len(site.received) == 3 and not parked(page))
    assert site.amounts() == [5, 6, 6]


def test_retry_is_not_offered_once_a_newer_write_holds_the_key(page, site):
    site.script = [(422, {"ok": False, "error": "No."})]
    add(page, 5)
    expect(page.get_by_role("button", name="Retry")).to_have_count(1)
    assert add(page, 6)["status"] == "sent"
    page.reload()
    expect(toast(page)).to_contain_text("No.")
    expect(page.get_by_role("button", name="Retry")).to_have_count(0)


def test_a_refusal_is_returned_to_an_open_form_and_not_parked(page, site):
    site.script = [(409, REFUSAL)]
    result = page.evaluate("""() => window.queue.add({kind: 'set', key: 'a', data: {amount: 5},
                              form: document.getElementById('form')})""")
    assert (result["status"], result["code"], result["error"]) == ("refused", "changed", REFUSAL["error"])
    assert entries(page) == [] and parked(page) == []
    expect(toast(page)).to_have_count(0)
    assert page.evaluate("window.refreshed") == 0  # the open form keeps what was typed


def test_remove_takes_back_a_waiting_write(context, page, site):
    context.set_offline(True)
    add(page, 5)
    page.get_by_role("button", name="Remove queued change: Row a").click()
    wait_until(lambda: not entries(page))
    expect(page.locator(".queued-mark")).to_have_count(0)
    expect(page.locator("#queue-status")).to_be_hidden()
    assert page.evaluate("window.refreshed") == 0
    context.set_offline(False)
    page.wait_for_timeout(300)
    assert site.received == []


def test_removing_an_attempted_write_refreshes_from_the_server(page, site):
    site.script = [(500, {})]
    add(page, 5)
    page.get_by_role("button", name="Remove queued change: Row a").click()
    wait_until(lambda: page.evaluate("window.refreshed") == 1)
    assert entries(page) == []


def test_remove_during_the_send_says_it_was_already_sent(page, site):
    site.hold = Event()
    page.evaluate("() => { window.queue.add({kind: 'set', key: 'a', data: {amount: 5}, label: 'Row a'}); }")
    button = page.get_by_role("button", name="Remove queued change: Row a")
    expect(button).to_be_visible()
    assert page.evaluate("async () => window.queue.remove((await window.queue.list())[0].id)") is False
    button.click()
    wait_for_waiting_tap(page)
    site.hold.set()
    expect(page.locator(".toast")).to_contain_text("Already sent.")


def test_remove_on_a_mark_whose_entry_is_gone_says_so(page):
    """The mark stays until the refetch after the send ends: a tap then must not look like a removal."""
    redraws(page, "wait")
    page.evaluate("() => { window.queue.add({kind: 'set', key: 'a', data: {amount: 5}, label: 'Row a'}); }")
    page.wait_for_function("() => window.redraws.length === 1")
    page.locator("[data-queue-remove]").evaluate("(button) => button.click()")  # its first second is hidden
    expect(page.locator(".toast")).to_have_text("That change is no longer waiting.")
    expect(page.locator("[data-queue-remove]")).to_have_count(0)


def test_undo_while_a_hanging_send_fails_takes_the_write_back(page, site):
    """The tap waits for the request in flight, and no further pass may send the write first."""
    site.hold = Event()
    site.script = [(503, {})]
    page.evaluate("""() => {
        window.adding = window.queue.add({kind: 'set', key: 'a', data: {amount: 5}, label: 'Row a'});
    }""")
    wait_until(lambda: site.amounts() == [5])
    page.evaluate("async () => { window.undoing = window.queue.undo((await window.queue.list())[0].id); }")
    wait_for_waiting_tap(page)
    site.hold.set()
    assert page.evaluate("window.undoing") is True
    assert page.evaluate("window.adding.then((r) => r.status)") in ("removed", "queued")  # never "sent"
    assert page.evaluate("window.refreshed") == 1  # the server may hold it after all
    page.wait_for_timeout(300)
    assert entries(page) == [] and site.amounts() == [5]
    expect(page.locator(".toast")).to_have_count(0)


def test_undo_of_a_write_that_is_gone_does_not_claim_it_was_sent(context, page, site):
    context.set_offline(True)
    add(page, 5)
    entry_id = entries(page)[0]["id"]
    assert page.evaluate("(id) => window.queue.undo(id)", entry_id) is True
    assert page.evaluate("(id) => window.queue.undo(id)", entry_id) is False
    expect(page.locator(".toast")).to_have_text("That change is no longer waiting.")


@pytest.mark.parametrize("way", ["undo", "button"])
def test_undoing_a_write_leaves_what_its_kind_keeps(context, page, site, way):
    context.set_offline(True)
    page.evaluate("() => window.queue.add({kind: 'set', key: 'a', data: {amount: 9, keep: 5}, seen: [1], label: 'Row a'})")
    old = entries(page)[0]
    if way == "undo":
        assert page.evaluate("(id) => window.queue.undo(id)", old["id"]) is True
    else:
        page.get_by_role("button", name="Remove queued change: Row a").click()
        wait_until(lambda: entries(page)[0]["id"] != old["id"])
    [kept] = entries(page)
    assert (kept["data"], kept["label"], kept["seen"]) == ({"amount": 5}, "Kept Row a", [1])
    assert kept["id"] != old["id"]  # the server must not take it for the one taken back
    context.set_offline(False)
    wait_until(lambda: not entries(page))
    assert site.amounts() == [5]


def test_what_an_undo_during_a_failing_send_leaves_is_sent_and_compares_with_both(page, site):
    site.hold = Event()
    site.script = [(503, {})]
    page.evaluate("""() => {
        window.queue.add({kind: 'set', key: 'a', data: {amount: 9, keep: 5}, seen: [1], label: 'Row a'});
    }""")
    wait_until(lambda: site.amounts() == [9])
    page.evaluate("async () => { window.undoing = window.queue.undo((await window.queue.list())[0].id); }")
    wait_for_waiting_tap(page)
    site.hold.set()
    assert page.evaluate("window.undoing") is True
    wait_until(lambda: not entries(page))
    assert site.amounts() == [9, 5]
    assert site.received[-1]["seen"] == [1, 9]


def test_an_edit_made_before_the_page_hears_of_the_first_one_compares_against_it_too(context, page, site):
    """`synced` runs after the whole pass, so the page still shows the old value while later entries are sent."""
    context.set_offline(True)
    add(page, 5)
    add(page, 7, key="b")
    page.evaluate("""() => {
        const post = window.outboxSync.postWithDeadline;
        window.gate = new Promise((resolve) => { window.open_gate = resolve; });
        window.outboxSync.postWithDeadline = async (...args) => {
            if (JSON.parse(args[1].body).name === 'b') await window.gate;
            return post(...args);
        };
    }""")
    context.set_offline(False)
    wait_until(lambda: [e["key"] for e in entries(page)] == ["b"])
    page.evaluate("() => { window.queue.add({kind: 'set', key: 'a', data: {amount: 6}, seen: [1]}); }")
    wait_until(lambda: len(entries(page)) == 2)
    page.evaluate("window.open_gate()")
    wait_until(lambda: not entries(page))
    assert site.amounts() == [5, 7, 6]
    assert site.received[-1]["seen"] == [1, 5]


def test_a_claim_left_by_a_killed_page_does_not_block_remove(context, page, site):
    context.set_offline(True)
    add(page, 5)
    page.evaluate("""() => new Promise((resolve) => {
        const open = indexedDB.open('test-queue');
        open.onsuccess = () => {
            const tx = open.result.transaction('entries', 'readwrite');
            tx.objectStore('entries').getAll().onsuccess = (event) =>
                tx.objectStore('entries').put({...event.target.result[0], claimed: true});
            tx.oncomplete = () => { open.result.close(); resolve(); };
        };
    })""")
    assert page.evaluate("async () => window.queue.remove((await window.queue.list())[0].id)") is True


def test_an_urgent_write_is_sent_from_a_hidden_page_and_others_wait(page, site):
    set_hidden(page, True)
    assert add(page, 5)["status"] == "queued"
    page.wait_for_timeout(300)
    assert site.received == []
    add(page, 6, key="b", urgent=True)
    wait_until(lambda: not entries(page))
    assert site.amounts() == [5, 6]
    add(page, 7, key="c")
    page.wait_for_timeout(300)
    assert site.amounts() == [5, 6]


def test_flush_reports_whether_anything_is_still_waiting(context, page):
    context.set_offline(True)
    add(page, 5)
    assert page.evaluate("() => window.queue.flush()") is False
    context.set_offline(False)
    assert page.evaluate("() => window.queue.flush()") is True


def test_flush_after_a_login_elsewhere_sends_what_waits(page, site):
    site.script = [(401, {})]
    assert add(page, 5)["status"] == "queued"
    assert page.evaluate("() => window.queue.flush()") is True
    assert site.amounts() == [5, 5]


def test_flush_during_a_send_that_finds_the_login_expired_tries_again(page, site):
    """The user logged in elsewhere while the request was out: its 401 must not undo the flush."""
    site.hold = Event()
    site.script = [(401, {})]
    page.evaluate("() => { window.queue.add({kind: 'set', key: 'a', data: {amount: 5}, seen: [1]}); }")
    wait_until(lambda: site.amounts() == [5])
    page.evaluate("() => { window.flushing = window.queue.flush(); }")
    page.wait_for_timeout(200)
    site.hold.set()
    assert page.evaluate("window.flushing") is True
    assert site.amounts() == [5, 5]
    expect(toast(page)).to_have_count(0)


def remove_button(page, key="a"):
    return page.get_by_role("button", name=f"Remove queued change: Row {key}")


def test_a_redrawn_mark_takes_the_focus_back(context, page):
    context.set_offline(True)
    add(page, 5)
    remove_button(page).focus()
    page.evaluate("window.before = document.activeElement")
    add(page, 7, key="b")  # every mark is cleared and drawn again
    expect(page.locator("#rows > div")).to_have_count(2)
    assert page.evaluate("!window.before.isConnected")
    expect(remove_button(page)).to_be_focused()


def test_a_redraw_leaves_focus_that_is_elsewhere(context, page):
    context.set_offline(True)
    add(page, 5)
    page.locator("#form").evaluate("(form) => form.innerHTML = '<input>'")
    remove_button(page).focus()
    page.locator("#form input").focus()
    add(page, 7, key="b")
    expect(page.locator("#rows > div")).to_have_count(2)
    expect(page.locator("#form input")).to_be_focused()


@pytest.mark.parametrize("acts", [False, True], ids=["waits", "moves-on"])
def test_a_mark_drawn_again_after_a_swap_takes_the_focus_back_from_its_row(page, site, acts):
    site.script = [(503, {})] * 20  # the write keeps waiting while the page stays online
    add(page, 5)
    page.add_script_tag(path=str(HTMX))
    # The server renders the region without marks, and the first swap's repaint is held: it takes the focus.
    page.route("**/rows", lambda route: route.fulfill(content_type="text/html", body='<div id="rows"></div>'))
    remove_button(page).focus()
    page.evaluate("""() => {
        const hold = (event) => event.stopImmediatePropagation();
        window.addEventListener('htmx:afterSettle', hold, {capture: true, once: true});
    }""")
    page.evaluate("htmx.ajax('GET', '/rows', {target: '#rows', swap: 'outerHTML'})")
    expect(page.locator("#rows")).to_be_focused()
    if acts:
        page.keyboard.press("Shift")
    add(page, 7, key="b")  # a later repaint draws the marks
    expect(page.locator("#rows > div")).to_have_count(2)
    expect(remove_button(page) if not acts else page.locator("#rows")).to_be_focused()


def wait_for_waiting_tap(page):
    """Until a tap on Remove (or an undo) waits for the pass that is sending its entry."""
    # Not `wait_for_function`, which takes an async predicate's promise for a yes.
    wait_until(lambda: page.evaluate("""async () => (await navigator.locks.query()).pending.some(
        (lock) => lock.name === 'write-queue:test')"""))


def press_remove(page, key="a"):
    remove_button(page, key).focus()
    page.keyboard.press("Enter")


def test_removing_a_mark_focuses_the_neighbouring_row_then_the_list(context, page):
    context.set_offline(True)
    add(page, 5)
    add(page, 7, key="b")
    press_remove(page)
    expect(page.locator("#rows > div")).to_have_count(1)
    expect(page.locator("#row-b")).to_be_focused()
    press_remove(page, "b")
    expect(page.locator("#rows > div")).to_have_count(0)
    expect(page.locator("#rows")).to_be_focused()


@pytest.mark.parametrize("query", ["", "?keep"], ids=["gone", "kept-as-sent"])
def test_a_focused_mark_that_is_sent_with_no_swap_leaves_its_row_focused(context, site, query):
    page = open_page(context, site, query)
    redraws(page, "fail")
    context.set_offline(True)
    add(page, 5)
    remove_button(page).focus()
    context.set_offline(False)
    expect(remove_button(page)).to_have_count(0)
    expect(page.locator("#row-a" if query else "#rows")).to_be_focused()


def test_the_remove_button_keeps_the_focus_while_its_tap_waits(page, site):
    site.script = ["hold"]
    page.evaluate("() => { window.queue.add({kind: 'set', key: 'a', data: {amount: 5}, label: 'Row a'}); }")
    expect(remove_button(page)).to_be_visible()
    press_remove(page)
    expect(remove_button(page)).to_have_attribute("aria-disabled", "true")
    expect(remove_button(page)).to_be_focused()
    page.keyboard.press("Enter")  # a second press while it waits does nothing
    # `aria-disabled` comes first: an answer before the tap waits makes it "no longer waiting", not "already sent".
    wait_for_waiting_tap(page)
    site.gate.set()
    expect(page.locator(".toast").filter(has_text="Already sent.")).to_be_visible()
    expect(page.locator("#rows > div")).to_have_count(0)
    expect(page.locator("#rows")).to_be_focused()
    assert site.amounts() == [5]


def mark_and_count_show_now(page, row_text):
    """Once the row is redrawn, one look without waiting: a restarted delay would still be hiding both."""
    expect(page.locator("#rows > div")).to_contain_text(row_text)
    assert page.locator(".queued-mark").is_visible()
    assert page.locator("#queue-status").is_visible()


@pytest.mark.parametrize("stored_by", ["this release", "0.12.0"])
def test_replacing_a_waiting_write_keeps_its_mark_and_count(context, page, stored_by):
    context.set_offline(True)
    add(page, 5)
    expect(page.locator(".queued-mark")).to_be_visible()
    if stored_by == "0.12.0":
        page.evaluate("""() => new Promise((resolve) => {
            const open = indexedDB.open('test-queue');
            open.onsuccess = () => {
                const tx = open.result.transaction('entries', 'readwrite');
                tx.objectStore('entries').getAll().onsuccess = (event) => {
                    const {waiting_since, ...entry} = event.target.result[0];
                    tx.objectStore('entries').put(entry);
                };
                tx.oncomplete = () => { open.result.close(); resolve(); };
            };
        })""")
    [first] = entries(page)
    add(page, 6)
    mark_and_count_show_now(page, "a 6")
    [second] = entries(page)
    assert second["waiting_since"] == first["queued_at"] < second["queued_at"]


def test_what_an_undo_leaves_keeps_the_mark_and_count(context, page):
    context.set_offline(True)
    add(page, 9, data={"amount": 9, "keep": 5})
    expect(page.locator(".queued-mark")).to_be_visible()
    page.get_by_role("button", name="Remove queued change: Row a").click()
    mark_and_count_show_now(page, "a 5")


def test_a_retried_write_starts_its_delay_again(context, page, site):
    site.script = [(422, {"ok": False, "error": "No."})]
    context.set_offline(True)
    add(page, 5)
    [first] = entries(page)
    reconnect(context, page)
    expect(toast(page)).to_contain_text("No.")
    context.set_offline(True)
    page.get_by_role("button", name="Retry").click()
    wait_until(lambda: entries(page))
    [retried] = entries(page)
    assert retried["waiting_since"] > first["queued_at"]
    # Still the write the user made then: an app may send that instant.
    assert (retried["queued_at"], retried["queued_on"]) == (first["queued_at"], first["queued_on"])


def test_two_tabs_send_an_entry_once(context, page, site):
    other = open_page(context, site)
    context.set_offline(True)
    add(page, 5)
    context.set_offline(False)
    wait_until(lambda: not entries(page))
    other.wait_for_timeout(500)
    assert site.amounts() == [5]


def test_a_tab_whose_entry_another_tab_sent_refreshes_and_drops_the_mark(context, page, site):
    other = open_page(context, site)
    set_hidden(page, True)  # so that only the other tab sends
    add(page, 5)
    expect(page.locator(".queued-mark")).to_be_visible()
    other.evaluate("() => window.queue.flush()")
    expect(page.locator(".queued-mark")).to_have_count(0)
    assert site.amounts() == [5]
    assert (page.evaluate("window.refreshed"), other.evaluate("window.refreshed")) == (1, 0)


OLD_DATA = """() => new Promise((resolve) => {
    const open = indexedDB.open('old-outbox', 1);
    open.onupgradeneeded = () => {
        open.result.createObjectStore('writes', {keyPath: 'key'});
        open.result.createObjectStore('failed', {keyPath: 'id'});
    };
    open.onsuccess = () => {
        const tx = open.result.transaction(['writes', 'failed'], 'readwrite');
        tx.objectStore('writes').put({key: 'k2', id: 'old-second', seq: 2, amount: 2, label: 'Two'});
        tx.objectStore('writes').put({key: 'k1', id: 'old-first', seq: 1, amount: 1, label: 'One'});
        tx.objectStore('failed').put({id: 'old-refused', seq: 3, amount: 3, label: 'Three', error: 'Refused then.'});
        tx.oncomplete = () => { open.result.close(); resolve(); };
    };
})"""


def test_an_old_store_is_imported_once_with_nothing_lost(context, site):
    seed = context.new_page()
    seed.goto(f"{site.url}/static/css/foundation.css")
    seed.evaluate(OLD_DATA)
    context.set_offline(False)
    page = open_page(context, site, "?legacy")
    wait_until(lambda: site.amounts() == [1, 2] and not entries(page))
    assert [p["client_id"] for p in site.received] == ["old-first", "old-second"]
    expect(toast(page)).to_contain_text("Three was not saved. You entered $3. Refused then.")
    assert [p["id"] for p in parked(page)] == ["old-refused"]
    assert "old-outbox" not in page.evaluate("async () => (await indexedDB.databases()).map((d) => d.name)")
    page.reload()
    page.wait_for_timeout(500)
    assert site.amounts() == [1, 2]
    assert [p["id"] for p in parked(page)] == ["old-refused"]
    assert "old-outbox" not in page.evaluate("async () => (await indexedDB.databases()).map((d) => d.name)")


# Keys in another order than the times, as random ids are: an app's old store may hold ISO strings or numbers.
OLD_TIMED_DATA = """() => new Promise((resolve) => {
    const open = indexedDB.open('old-outbox', 1);
    open.onupgradeneeded = () => open.result.createObjectStore('writes', {keyPath: 'id'});
    open.onsuccess = () => {
        const tx = open.result.transaction('writes', 'readwrite');
        const put = (id, amount, queuedAt) => tx.objectStore('writes').put({id, amount, queuedAt, label: id});
        put('old-a-newest', 3, '2026-01-03T00:00:00.000Z');
        put('old-b-oldest', 1, '2026-01-01T00:00:00.000Z');
        put('old-c-middle', 2, String(Date.parse('2026-01-02T00:00:00Z')));
        tx.oncomplete = () => { open.result.close(); resolve(); };
    };
})"""


def test_old_entries_are_imported_by_their_times_whether_numbers_or_iso_strings(context, site):
    seed = context.new_page()
    seed.goto(f"{site.url}/static/css/foundation.css")
    seed.evaluate(OLD_TIMED_DATA)
    site.script = [(503, {})]  # keeps all three waiting
    page = open_page(context, site, "?legacy")
    wait_until(lambda: site.amounts() == [1])
    waiting = entries(page)
    assert [e["data"]["amount"] for e in waiting] == [1, 2, 3]
    assert [e["queued_at"] for e in waiting] == [1767225600000, 1767312000000, 1767398400000]
    expect(page.locator("#queue-status")).to_contain_text("3 changes are waiting to sync.")
    assert page.evaluate("() => window.queue.flush()") is True
    assert site.amounts() == [1, 1, 2, 3]


# --- add().stored --------------------------------------------------------------------------------

START = """(amount) => {
    window.answered = false;
    window.adding = window.queue.add({kind: 'set', key: 'a', data: {amount}, label: 'Row a', seen: [1]});
    window.adding.then(() => { window.answered = true; });
    return window.adding.stored;
}"""


def test_add_says_it_is_stored_while_the_send_is_still_out(page, site):
    site.hold = Event()
    assert page.evaluate(START, 5) is True
    assert [e["data"]["amount"] for e in entries(page)] == [5]
    assert page.evaluate("window.answered") is False
    site.hold.set()
    assert page.evaluate("async () => (await window.adding).status") == "sent"


def test_a_page_may_leave_as_soon_as_the_write_is_stored(page, site):
    site.hold = Event()
    assert page.evaluate(START, 5) is True
    page.goto(f"{site.url}/?next")
    page.wait_for_function("() => window.queue")
    site.hold.set()
    wait_until(lambda: not entries(page))
    assert set(site.amounts()) == {5}
    assert len({payload["client_id"] for payload in site.received}) == 1


def test_add_says_when_the_device_could_not_store_the_write(page, site):
    page.evaluate("() => { IDBObjectStore.prototype.put = () => { throw new DOMException('full', 'QuotaExceededError'); }; }")
    assert page.evaluate(START, 5) is False
    assert page.evaluate("async () => (await window.adding).status") == "failed"
    expect(toast(page)).to_contain_text("Could not save this on your device.")
    assert site.received == []


# --- kinds that replace the whole record ---------------------------------------------------------

NO = (422, {"ok": False, "error": "No."})


def test_a_replacing_write_takes_the_parked_one_and_its_toast_with_it(context, site):
    page = open_page(context, site, "?replaces")
    site.script = [NO]
    add(page, 5)
    expect(toast(page)).to_contain_text("Row a was not saved.")
    assert add(page, 6)["status"] == "sent"
    expect(toast(page)).to_have_count(0)
    assert parked(page) == []
    assert site.amounts() == [5, 6]


def test_a_replacing_write_leaves_the_parked_writes_of_other_keys(context, site):
    page = open_page(context, site, "?replaces")
    site.script = [NO, NO]
    add(page, 5)
    add(page, 6, key="b")
    expect(toast(page)).to_contain_text("1 of 2. Row a was not saved.")
    context.set_offline(True)
    add(page, 7)
    expect(toast(page)).to_have_text("Row b was not saved. You entered $6. No.RetryDiscard×")
    assert [p["key"] for p in parked(page)] == ["b"]


def test_what_a_replacing_write_removed_stays_removed_after_a_reload(context, site):
    page = open_page(context, site, "?replaces")
    site.script = [NO, (503, {}), (503, {}), (503, {})]
    add(page, 5)
    expect(toast(page)).to_contain_text("No.")
    assert add(page, 6)["status"] == "queued"
    page.reload()
    page.wait_for_function("() => window.queue")
    page.wait_for_timeout(500)
    assert parked(page) == []
    assert [e["data"]["amount"] for e in entries(page)] == [6]
    expect(toast(page)).to_have_count(0)


# --- the "will sync" toast ------------------------------------------------------------------------

LATER = " It will sync when connected."


def waiting_toast(page):
    return page.locator(".toast:not(.toast--error)")


def start(page, amount, key="a", undo="null"):
    """Adds a write that asks for the toast, without waiting for its answer."""
    page.evaluate(f"""() => {{ window.queue.add({{kind: 'set', key: '{key}', data: {{amount: {amount}}},
        label: 'Row {key}', seen: [1], waiting: 'Saved.', undo: {undo}}}); }}""")


def test_a_queued_write_says_so_until_it_is_sent(context, page, site):
    context.set_offline(True)
    start(page, 5)
    expect(waiting_toast(page)).to_have_text("Saved." + LATER + "Undo")
    reconnect(context, page)
    expect(waiting_toast(page)).to_have_count(0)


def test_a_write_sent_at_once_says_nothing(page, site):
    start(page, 5)
    wait_until(lambda: not entries(page) and site.received)
    page.wait_for_timeout(1300)
    expect(waiting_toast(page)).to_have_count(0)


def test_a_slow_send_says_so_after_a_second_and_closes_when_answered(page, site):
    site.hold = Event()
    start(page, 5)
    expect(waiting_toast(page)).to_contain_text("Saved." + LATER)
    site.hold.set()
    expect(waiting_toast(page)).to_have_count(0)


def test_a_sent_write_closes_its_toast_while_a_later_one_is_still_out(context, page, site):
    context.set_offline(True)
    add(page, 6, key="b")
    start(page, 5)  # goes after b
    add(page, 7, key="c")
    expect(waiting_toast(page)).to_contain_text("Saved.")
    holds = []
    page.route("**/api/set", lambda route: holds.append(route) if route.request.post_data_json["name"] == "c"
               else route.continue_())
    context.set_offline(False)
    wait_until(lambda: page.evaluate("1") and holds)  # evaluate lets the route handler run
    expect(waiting_toast(page)).to_have_count(0, timeout=3000)
    holds[0].continue_()


def test_a_refused_write_closes_its_toast(page, site):
    site.hold = Event()
    site.script = [NO]
    start(page, 5)
    expect(waiting_toast(page)).to_contain_text("Saved.")
    site.hold.set()
    expect(toast(page)).to_contain_text("Row a was not saved.")
    expect(waiting_toast(page)).to_have_count(0)


@pytest.mark.parametrize("way", ["replaced", "removed"])
def test_a_replaced_or_removed_write_closes_its_toast(context, page, way):
    context.set_offline(True)
    start(page, 5)
    expect(waiting_toast(page)).to_contain_text("Saved.")
    if way == "replaced":
        add(page, 6)
    else:
        page.get_by_role("button", name="Remove queued change: Row a").click()
    expect(waiting_toast(page)).to_have_count(0)


def test_a_write_replaced_within_the_delay_says_nothing(page, site):
    site.hold = Event()
    start(page, 5)
    page.evaluate("""() => { window.queue.add({kind: 'set', key: 'a', data: {amount: 6}, label: 'Row a'}); }""")
    page.wait_for_timeout(1300)
    expect(waiting_toast(page)).to_have_count(0)


def start_two(page, between=""):
    """Two writes that ask for the toast, the second made before the first one's is due."""
    page.evaluate(f"""() => {{
        const write = (key, waiting) => window.queue.add(
            {{kind: 'set', key, data: {{amount: 5}}, label: `Row ${{key}}`, seen: [1], waiting}});
        write('a', 'First.'); {between} write('b', 'Second.');
    }}""")


@pytest.mark.parametrize("sends", ["offline", "hanging"])
def test_a_newer_confirmation_is_not_replaced_by_the_waiting_toast(context, page, site, sends):
    if sends == "offline":
        context.set_offline(True)  # known to be queued at once
    else:
        site.hold = Event()  # said after a second
    page.evaluate("""() => {
        window.queue.add({kind: 'set', key: 'a', data: {amount: 5}, label: 'Row a', seen: [1], waiting: 'Saved.'});
        window.ui.notify('Newer.');
    }""")
    page.wait_for_timeout(1300)
    expect(waiting_toast(page)).to_have_text("Newer.")
    expect(page.get_by_role("button", name="Remove queued change: Row a")).to_be_visible()


def test_an_older_confirmation_is_replaced_by_the_waiting_toast(context, page):
    context.set_offline(True)
    page.evaluate("() => window.ui.notify('Older.')")
    start(page, 5)
    expect(waiting_toast(page)).to_have_text("Saved." + LATER + "Undo")


@pytest.mark.parametrize("sends", ["offline", "hanging"])
def test_the_newer_of_two_waiting_writes_has_the_toast(context, page, site, sends):
    if sends == "offline":
        context.set_offline(True)
    else:
        site.hold = Event()
    start_two(page)
    expect(waiting_toast(page)).to_contain_text("Second.")
    page.wait_for_timeout(300)
    expect(waiting_toast(page)).to_contain_text("Second.")


def test_the_toasts_undo_takes_the_write_back(context, page, site):
    context.set_offline(True)
    start(page, 5)
    waiting_toast(page).get_by_role("button", name="Undo").click()
    wait_until(lambda: not entries(page))


def test_an_apps_own_undo_replaces_the_plain_one(context, page, site):
    context.set_offline(True)
    start(page, 5, undo="(entry) => { window.taken = [entry.key, entry.data.amount]; }")
    waiting_toast(page).get_by_role("button", name="Undo").click()
    page.wait_for_function("() => window.taken")
    assert page.evaluate("window.taken") == ["a", 5]
    assert [e["data"]["amount"] for e in entries(page)] == [5]


@pytest.mark.parametrize("way", ["replaced", "removed"])
def test_what_another_tab_replaces_or_removes_closes_the_toast(context, page, site, way):
    other = open_page(context, site)
    context.set_offline(True)
    start(page, 5)
    expect(waiting_toast(page)).to_contain_text("Saved.")
    if way == "replaced":
        add(other, 6)
    else:
        assert other.evaluate("async () => window.queue.remove((await window.queue.list())[0].id)") is True
    expect(waiting_toast(page)).to_have_count(0)


def test_an_undo_that_fails_says_so(context, page):
    context.set_offline(True)
    start(page, 5, undo="() => Promise.reject(new Error('no'))")
    waiting_toast(page).get_by_role("button", name="Undo").click()
    expect(toast(page)).to_contain_text("Could not undo that.")


def test_logged_out_the_toast_says_to_log_in(page, site):
    site.script = [(401, {})]
    start(page, 5)
    expect(waiting_toast(page)).to_have_text("Saved. It will sync after you log in.Undo")
    site.hold = Event()
    site.script = [(401, {})]
    page.evaluate("() => { window.queue.flush(); }")  # a resumed pass still out: nothing learned yet
    wait_until(lambda: len(site.received) == 2)
    page.evaluate("document.body.dispatchEvent(new Event('htmx:afterSettle', {bubbles: true}))")
    page.wait_for_timeout(300)
    expect(waiting_toast(page)).to_contain_text("after you log in")
    site.hold.set()
    site.hold = None
    assert page.evaluate("window.queue.flush()") is True
    expect(waiting_toast(page)).to_have_count(0)


def test_a_login_found_expired_after_the_toast_rewords_it(page, site):
    site.hold = Event()
    site.script = [(401, {})]
    start(page, 5)
    expect(waiting_toast(page)).to_contain_text("Saved." + LATER)
    site.hold.set()
    expect(waiting_toast(page)).to_contain_text("Saved. It will sync after you log in.")


def test_another_tabs_send_closes_the_toast(context, page, site):
    site.script = [(503, {})]
    start(page, 5)
    expect(waiting_toast(page)).to_contain_text("Saved.")
    other = open_page(context, site)  # its first pass sends the entry, before this tab's retry
    wait_until(lambda: not entries(other))
    expect(waiting_toast(page)).to_have_count(0, timeout=3000)


# --- refused entries -----------------------------------------------------------------------------

def refused(page):
    return page.evaluate("() => window.queue.refused()")


def painted_refused(page, amounts):
    page.wait_for_function("(amounts) => JSON.stringify(window.paintedRefused) === amounts",
                           arg=json.dumps(amounts, separators=(",", ":")))


def test_refused_lists_the_parked_entries_and_paint_gets_them(context, page, site):
    site.script = [NO, (422, {"ok": False, "error": "Never.", "retry": False})]
    assert refused(page) == []
    add(page, 5)
    add(page, 6, key="b")
    assert [(r["data"]["amount"], r["error"], r["retry"], r.get("superseded", False)) for r in refused(page)] == [
        (5, "No.", True, False), (6, "Never.", False, False)]
    assert entries(page) == []
    painted_refused(page, [5, 6])
    context.set_offline(True)
    add(page, 7)
    assert [r.get("superseded", False) for r in refused(page)] == [True, False]


@pytest.mark.parametrize("button, left", [("Discard", []), ("Retry", [])])
def test_another_tab_is_repainted_when_a_refused_write_goes(context, page, site, button, left):
    site.script = [NO]
    add(page, 5)
    other = open_page(context, site)
    painted_refused(other, [5])
    toast(page).get_by_role("button", name=button).click()
    painted_refused(other, left)
    expect(toast(other)).to_have_count(0)


def test_another_tab_is_repainted_when_a_replacing_write_drops_a_refused_one(context, site):
    page = open_page(context, site, "?replaces")
    site.script = [NO, (503, {}), (503, {}), (503, {})]
    add(page, 5)
    other = open_page(context, site, "?replaces")
    painted_refused(other, [5])
    assert add(page, 6)["status"] == "queued"
    painted_refused(other, [])


# --- legacy import and records replaced in place -------------------------------------------------

OLD_ONE = """(records) => new Promise((resolve) => {
    const open = indexedDB.open('old-outbox', 1);
    open.onupgradeneeded = () => {
        open.result.createObjectStore('writes', {keyPath: 'id'});
        open.result.createObjectStore('failed', {keyPath: 'id'});
    };
    open.onsuccess = () => {
        const tx = open.result.transaction(['writes', 'failed'], 'readwrite');
        for (const [store, record] of records) tx.objectStore(store).put(record);
        tx.oncomplete = () => { open.result.close(); resolve(); };
    };
})"""

# Puts records straight into the queue's own database, as an earlier load left them.
ALREADY_THERE = """(records) => new Promise((resolve) => {
    const open = indexedDB.open('test-queue', 1);
    open.onupgradeneeded = () => {
        open.result.createObjectStore('entries', {keyPath: 'key'});
        open.result.createObjectStore('parked', {keyPath: 'id'});
    };
    open.onsuccess = () => {
        const tx = open.result.transaction(['entries', 'parked'], 'readwrite');
        for (const [store, record] of records) {
            tx.objectStore(store).put({kind: 'set', seen: [], label: 'Kept', error: 'Refused since.', retry: true,
                queued_on: '2026-01-01', seq: 1, claimed: false, attempted: false, ...record});
        }
        tx.oncomplete = () => { open.result.close(); resolve(); };
    };
})"""

OLD_LEFT = """() => new Promise((resolve) => {
    const open = indexedDB.open('old-outbox');
    open.onsuccess = async () => {
        const names = [...open.result.objectStoreNames];
        const counts = await Promise.all(names.map((name) => new Promise((done) => {
            const read = open.result.transaction(name).objectStore(name).count();
            read.onsuccess = () => done(read.result);
        })));
        open.result.close();
        resolve(counts.reduce((sum, count) => sum + count, 0));
    };
})"""


GONE = "async () => (await indexedDB.databases()).every((d) => d.name !== 'old-outbox')"


def old(amount, queued_at=None, store="writes", id="old-x"):
    record = {"id": id, "amount": amount, "label": "Old"}
    if queued_at:
        record["queuedAt"] = queued_at
    if store == "failed":
        record["error"] = "Refused then."
    return [store, record]


def kept(amount, queued_at, store="entries", id="new-id"):
    return [store, {"id": id, "key": "set:old-x", "data": {"amount": amount}, "queued_at": queued_at}]


def seeded(context, site, records, already=()):
    """A page on the same origin that has written the old store (and the queue's own) and holds the import lock."""
    seed = context.new_page()
    seed.goto(f"{site.url}/static/css/foundation.css")
    seed.evaluate(OLD_ONE, records)
    if already:
        seed.evaluate(ALREADY_THERE, list(already))
    seed.evaluate("() => { navigator.locks.request('write-queue:test', () => new Promise((r) => { window.release = r; })); }")
    return seed


LONG_AGO = "2000-01-01T00:00:00.000Z"
FAR_OFF = "2100-01-01T00:00:00.000Z"


@pytest.mark.parametrize("queued_at, sent", [(LONG_AGO, 9), (None, 9), (FAR_OFF, 1)])
def test_an_import_does_not_overwrite_a_later_write_made_while_it_waited(context, site, queued_at, sent):
    seed = seeded(context, site, [old(1, queued_at)])
    page = open_page(context, site, "?legacy")
    page.evaluate("""() => {
        window.adding = window.queue.add({kind: 'set', key: 'set:old-x', data: {amount: 9}, label: 'Mine'});
        return window.adding.stored;
    }""")
    seed.evaluate("release()")
    wait_until(lambda: site.received and not entries(page))
    assert site.amounts() == [sent]
    assert seed.evaluate(OLD_LEFT) == 0


def test_an_import_with_the_same_time_writes_again(context, site):
    seed = seeded(context, site, [old(1)], [kept(9, 0)])
    page = open_page(context, site, "?legacy")
    seed.evaluate("release()")
    wait_until(lambda: site.received and not entries(page))
    assert site.amounts() == [1]


def test_an_import_does_not_overwrite_a_later_parked_record(context, site):
    seed = seeded(context, site, [old(1, LONG_AGO, "failed")], [kept(9, 4102444800000, "parked", id="old-x")])
    page = open_page(context, site, "?legacy")
    seed.evaluate("release()")
    expect(toast(page)).to_contain_text("Kept was not saved. You entered $9. Refused since.")
    assert [p["data"]["amount"] for p in parked(page)] == [9]
    assert seed.evaluate(OLD_LEFT) == 0


@pytest.mark.parametrize("store", ["entries", "parked"])
def test_an_old_parked_record_is_dropped_when_a_later_replacing_entry_holds_its_key(context, site, store):
    seed = seeded(context, site, [old(1, LONG_AGO, "failed")], [kept(9, 4102444800000, store)])
    site.script = [(503, {})]
    page = open_page(context, site, "?legacy&replaces")
    seed.evaluate("release()")
    wait_until(lambda: page.evaluate(GONE))
    assert [p["data"]["amount"] for p in parked(page)] == ([9] if store == "parked" else [])


def test_an_old_waiting_record_is_dropped_when_a_later_replacing_entry_was_parked(context, site):
    seed = seeded(context, site, [old(1, LONG_AGO)], [kept(9, 4102444800000, "parked")])
    page = open_page(context, site, "?legacy&replaces")
    seed.evaluate("release()")
    expect(toast(page)).to_contain_text("Refused since.")
    expect(page.get_by_role("button", name="Retry")).to_have_count(1)
    assert entries(page) == [] and site.received == []


def test_a_later_imported_replacing_entry_takes_the_earlier_parked_one(context, site):
    seed = seeded(context, site, [old(2, FAR_OFF)], [kept(9, 1, "parked")])
    page = open_page(context, site, "?legacy&replaces")
    seed.evaluate("release()")
    wait_until(lambda: site.received and not entries(page))
    assert site.amounts() == [2]
    assert parked(page) == []
    expect(toast(page)).to_have_count(0)


# A second connection, open before the import runs: what it writes from `convert` commits before the delete.
OLD_TAB = """(newer) => new Promise((resolve) => {
    const open = indexedDB.open('old-outbox');
    open.onsuccess = () => {
        const other = open.result;
        other.onversionchange = () => other.close();
        let saved = false;
        window.beforeConvert = (record) => {
            record.label = 'Changed by convert';  // must not look like a newer record
            if (saved || !newer) return;
            saved = true;
            other.transaction('writes', 'readwrite').objectStore('writes').put(newer);
        };
        resolve();
    };
})"""


@pytest.mark.parametrize("newer, sent", [(old(2, "2001-01-01T00:00:00.000Z")[1], 2), (old(2)[1], 2), (None, 1)])
def test_only_the_old_record_that_was_read_is_deleted(context, site, newer, sent):
    seed = seeded(context, site, [old(1, None if newer and "queuedAt" not in newer else LONG_AGO)])
    page = open_page(context, site, "?legacy")
    page.evaluate(OLD_TAB, newer)
    seed.evaluate("release()")
    wait_until(lambda: site.received and not entries(page))
    assert site.amounts() == [sent]
    wait_until(lambda: page.evaluate(GONE))


def test_a_replacing_write_closes_the_toast_in_other_tabs_too(context, site):
    page = open_page(context, site, "?replaces")
    site.script = [NO]
    add(page, 5)
    expect(toast(page)).to_contain_text("No.")
    other = open_page(context, site, "?replaces")
    expect(toast(other)).to_contain_text("No.")
    context.set_offline(True)
    add(page, 6)
    expect(toast(other)).to_have_count(0)


@pytest.mark.parametrize("way", ["add", "import"])
def test_an_overtaken_parked_record_is_imported_without_retry(context, site, way):
    """A later write under its key waits: once that one is sent, Retry must not put the old value over it."""
    records = [old(1, LONG_AGO, "failed")] + ([old(2, FAR_OFF)] if way == "import" else [])
    seed = seeded(context, site, records)
    page = open_page(context, site, "?legacy")
    if way == "add":
        page.evaluate("""() => window.queue.add(
            {kind: 'set', key: 'set:old-x', data: {amount: 2}, label: 'Mine'}).stored""")
    seed.evaluate("release()")
    wait_until(lambda: site.amounts() == [2] and not entries(page))
    page.reload()
    expect(toast(page)).to_contain_text("Refused then.")
    expect(page.get_by_role("button", name="Retry")).to_have_count(0)


# --- keepSent: a sent entry stays on the page until a redraw shows it ---


def rows(page):
    return page.locator("#rows > div")


def redraws(page, mode):
    page.evaluate("(mode) => sessionStorage.setItem('redraw', mode)", mode)


def sent_store(page):
    return page.evaluate("""async () => {
        if (!(await indexedDB.databases()).some((d) => d.name === 'test-queue-sent')) return null;
        return new Promise((resolve) => {
            const open = indexedDB.open('test-queue-sent');
            open.onsuccess = () => {
                const read = open.result.transaction('sent').objectStore('sent').getAll();
                read.onsuccess = () => { open.result.close(); resolve(read.result.map((e) => e.data.amount)); };
            };
        });
    }""")


@pytest.fixture
def keeper(context, site):
    return open_page(context, site, "?keep")


@pytest.mark.parametrize("failure", ["fail", "reject"])
def test_a_sent_entry_stays_until_a_retried_redraw_succeeds(keeper, site, failure):
    redraws(keeper, failure)
    assert add(keeper, 5)["status"] == "sent"
    expect(rows(keeper)).to_have_text("a 5 sent")
    expect(keeper.locator(".queued-mark")).to_be_visible()
    expect(remove_button(keeper)).to_have_count(0)
    expect(keeper.locator("#queue-status")).to_be_hidden()
    assert entries(keeper) == []
    assert keeper.evaluate("() => window.queue.flush()") is True
    redraws(keeper, "ok")
    expect(rows(keeper)).to_have_count(0, timeout=15000)
    wait_until(lambda: sent_store(keeper) == [])
    assert site.amounts() == [5]


def test_the_sent_mark_waits_for_a_redraw_to_fail(keeper):
    redraws(keeper, "wait")
    add(keeper, 5)
    keeper.wait_for_function("() => window.redraws.length === 1")
    expect(rows(keeper)).to_contain_text("a 5")
    expect(keeper.locator(".queued-mark")).to_be_hidden()
    keeper.evaluate("window.redraws[0](false)")
    expect(keeper.locator(".queued-mark")).to_be_visible()


def test_a_redraw_releases_only_what_was_sent_before_it_began(keeper):
    redraws(keeper, "wait")
    add(keeper, 5)
    keeper.wait_for_function("() => window.redraws.length === 1")
    add(keeper, 7, key="b")
    expect(rows(keeper)).to_have_count(2)
    assert keeper.evaluate("window.redraws.length") == 1  # one redraw at a time
    keeper.evaluate("window.redraws[0](true)")
    keeper.wait_for_function("() => window.redraws.length === 2")
    expect(rows(keeper)).to_have_text(["b 7 sent"])


def test_coming_back_online_tries_the_redraw_at_once(context, keeper):
    redraws(keeper, "fail")
    add(keeper, 5)
    expect(keeper.locator(".queued-mark")).to_be_visible()
    context.set_offline(True)
    redraws(keeper, "ok")
    context.set_offline(False)
    expect(rows(keeper)).to_have_count(0, timeout=5000)


def test_an_unrelated_swap_releases_nothing(keeper):
    redraws(keeper, "fail")
    add(keeper, 5)
    expect(rows(keeper)).to_have_text("a 5 sent")
    keeper.evaluate("document.dispatchEvent(new CustomEvent('htmx:afterSettle'))")
    add(keeper, 7, key="b")
    expect(rows(keeper)).to_have_text(["a 5 sent", "b 7 sent"])


def test_a_repaint_during_a_pass_keeps_what_was_already_sent(context, keeper, site):
    site.script = ["ok", "hold"]
    context.set_offline(True)
    add(keeper, 5)
    add(keeper, 7, key="b")
    context.set_offline(False)
    wait_until(lambda: len(site.received) == 2)
    keeper.evaluate("() => { window.queue.add({kind: 'set', key: 'c', data: {amount: 9}, label: 'Row c'}); }")
    expect(rows(keeper)).to_have_count(3)
    expect(rows(keeper).first).to_contain_text("a 5")
    expect(remove_button(keeper)).to_have_count(0)
    assert keeper.evaluate("window.synced") == []
    site.gate.set()
    expect(rows(keeper)).to_have_count(0)


def test_what_a_pass_sent_before_the_connection_failed_stays(context, keeper, site):
    site.script = ["ok", "drop"]
    context.set_offline(True)
    add(keeper, 5)
    add(keeper, 7, key="b")
    redraws(keeper, "fail")
    context.set_offline(False)
    expect(rows(keeper).first).to_have_text("a 5 sent")
    expect(rows(keeper).nth(1)).to_contain_text("b 7 queued")


def test_another_tab_keeps_a_sent_entry_until_its_own_redraw(context, site):
    sender, other = open_page(context, site, "?keep"), open_page(context, site, "?keep")
    set_hidden(other, True)  # so that only the first tab sends
    redraws(other, "fail")
    add(sender, 5)
    expect(rows(other)).to_have_text("a 5 sent")
    expect(rows(sender)).to_have_count(0)
    # The first tab's redraw, and its release, say nothing about this page.
    other.evaluate("() => window.queue.add({kind: 'set', key: 'b', data: {amount: 7}, label: 'Row b'})")
    expect(rows(other).first).to_have_text("a 5 sent")


def test_a_later_write_under_the_key_takes_the_sent_ones_place(context, keeper, site):
    redraws(keeper, "fail")
    add(keeper, 5)
    expect(rows(keeper)).to_have_text("a 5 sent")
    context.set_offline(True)
    add(keeper, 7)
    expect(rows(keeper)).to_have_count(1)
    expect(rows(keeper)).to_contain_text("a 7 queued")
    remove_button(keeper).click()  # taken back: the server still holds the first one
    expect(rows(keeper)).to_have_text("a 5 sent")
    add(keeper, 9)
    context.set_offline(False)
    wait_until(lambda: not entries(keeper))
    expect(rows(keeper)).to_have_text("a 9 sent")
    wait_until(lambda: sent_store(keeper) == [9])


def test_the_app_releases_what_is_held_after_its_own_swap(keeper):
    redraws(keeper, "fail")
    add(keeper, 5)
    expect(rows(keeper)).to_have_text("a 5 sent")
    keeper.evaluate("() => window.queue.shown()")
    expect(rows(keeper)).to_have_count(0)
    assert sent_store(keeper) == []


def test_a_sent_entry_survives_a_reload_and_still_counts_as_seen(context, keeper, site):
    redraws(keeper, "fail")
    add(keeper, 5)
    expect(rows(keeper)).to_have_text("a 5 sent")
    keeper.reload()
    expect(rows(keeper)).to_have_text("a 5 sent")
    expect(keeper.locator(".queued-mark")).to_be_visible()
    wait_until(lambda: keeper.evaluate("window.refreshed") == 1)
    context.set_offline(True)
    add(keeper, 7)  # the page the user looks at may show 5
    assert entries(keeper)[0]["seen"] == [1, 5]
    remove_button(keeper).click()
    wait_until(lambda: not entries(keeper))
    context.set_offline(False)
    redraws(keeper, "ok")
    keeper.reload()
    expect(rows(keeper)).to_have_count(0)
    wait_until(lambda: sent_store(keeper) == [])
    assert site.amounts() == [5]


def test_without_keep_sent_a_failed_redraw_leaves_the_page_as_before(page):
    redraws(page, "fail")
    add(page, 5)
    wait_until(lambda: page.evaluate("window.synced") == [5])
    expect(rows(page)).to_have_count(0)
    assert sent_store(page) is None


def test_keep_sent_needs_a_refresh(keeper):
    message = keeper.evaluate("""() => {
        try { writeQueue.create({name: 'other', kinds: {}, keepSent: true}); } catch (error) { return error.message; }
    }""")
    assert "refresh" in message


# A write waiting in the queue's database, as 0.12.0 to 0.14.0 store it.
OLDER_ENTRY = """() => new Promise((resolve) => {
    const open = indexedDB.open('test-queue', 1);
    open.onsuccess = () => {
        const tx = open.result.transaction('entries', 'readwrite');
        tx.objectStore('entries').put({id: 'old-id', kind: 'set', key: 'a', data: {amount: 5}, seen: [1],
            label: 'Row a', queued_at: 1, queued_on: '2026-01-01', seq: 1, claimed: false, attempted: false});
        tx.oncomplete = () => { open.result.close(); resolve(); };
    };
})"""


def test_keep_sent_over_a_waiting_queue_leaves_older_tabs_working(context, site):
    # A tab without the option holds the queue's database open, as one still on an older release does.
    older = open_page(context, site)
    set_hidden(older, True)
    older.evaluate(OLDER_ENTRY)
    keeper = context.new_page()
    keeper.goto(f"{site.url}/static/css/foundation.css")
    keeper.evaluate("() => sessionStorage.setItem('redraw', 'fail')")
    keeper.goto(f"{site.url}/?keep")
    expect(rows(keeper)).to_have_text("a 5 sent")
    assert [p["client_id"] for p in site.received] == ["old-id"]
    versions = "async () => Object.fromEntries((await indexedDB.databases()).map((d) => [d.name, d.version]))"
    assert keeper.evaluate(versions)["test-queue"] == 1
    assert add(older, 7, key="b")["status"] == "queued"
    assert [e["key"] for e in entries(older)] == ["b"]


def test_a_failed_htmx_refetch_keeps_the_sent_entry(context, site):
    """The README's `refresh`: htmx.ajax resolves on an error answer too, so this request's swap is what counts."""
    page = open_page(context, site, "?keep")
    page.add_script_tag(path=str(HTMX))
    answers = [(500, {}), (422, {"X-UI-Partial": "1"}), (200, {})]
    fetched = []

    def serve(route):
        status, headers = answers[min(len(fetched), len(answers) - 1)]
        fetched.append(status)
        saved = "saved" if status == 200 else "an error"
        route.fulfill(status=status, headers=headers, content_type="text/html", body=f'<ul id="list"><li>{saved}</li></ul>')

    page.route("**/list", serve)
    page.evaluate("""() => {
        document.body.insertAdjacentHTML('beforeend', '<ul id="list"></ul>');
        const refresh = () => window.ui.refetch('/list', {target: '#list', swap: 'outerHTML'});
        window.htmxQueue = writeQueue.create({
            name: 'htmx', keepSent: true, refresh, synced: refresh,
            kinds: {set: {url: '/api/set', body: (e) => ({amount: e.data.amount})}},
            paint: (entries) => { window.sent = entries.filter((e) => e.sent).map((e) => [e.data.amount, e.stale]); },
        });
    }""")
    page.evaluate("() => window.htmxQueue.add({kind: 'set', key: 'x', data: {amount: 3}, label: 'X'})")
    page.wait_for_function("() => window.sent?.[0]?.[1] === true")
    online = "window.dispatchEvent(new Event('online'))"
    page.evaluate(online)
    expect(page.locator("#list")).to_have_text("an error")  # an error partial is swapped in, and is not the list
    page.wait_for_timeout(300)
    assert page.evaluate("window.sent") == [[3, True]]
    # Not while the user is typing in the region.
    page.locator("#list").evaluate("(list) => list.insertAdjacentHTML('beforeend', '<input>')")
    page.locator("#list input").fill("half")
    page.evaluate(online)
    page.wait_for_timeout(300)
    assert fetched == [500, 422]
    page.locator("#list input").evaluate("(input) => input.remove()")
    page.evaluate(online)
    expect(page.locator("#list")).to_have_text("saved")
    page.wait_for_function("() => window.sent.length === 0")


@pytest.mark.parametrize("opted_out", ["#list", "#list select"], ids=["region", "control"])
def test_a_refetch_leaves_the_region_alone_when_the_answer_must_not_replace_it(context, site, opted_out):
    page = open_page(context, site)
    page.add_script_tag(path=str(HTMX))
    page.evaluate("""() => document.body.insertAdjacentHTML('beforeend',
        '<div id="list"><input><select><option>A</option><option>B</option></select></div>')""")
    out = []
    page.route("**/list", lambda route: out.append(route))
    start = "(url) => { window.answer = window.ui.refetch(url, {target: '#list', swap: 'outerHTML'}); }"

    def answer():
        wait_until(lambda: page.evaluate("1") and out)  # evaluate lets the route handler run
        out.pop().fulfill(content_type="text/html", body='<div id="list">saved</div>')

    page.evaluate(start, "/list")
    page.locator("#list input").fill("half")  # begun while the request is out
    answer()
    assert page.evaluate("window.answer") is False
    expect(page.locator("#list input")).to_have_value("half")
    page.locator("#list input").fill("")
    page.locator("#list input").blur()
    page.evaluate(start, "/moved")  # redirected, as an expired login answers
    assert page.evaluate("window.answer") is False
    expect(page.locator("#list input")).to_have_count(1)
    # A select that saved itself without htmx reads as input until its region is rendered again, or it opts out.
    page.select_option("#list select", "B")
    page.evaluate(start, "/list")
    assert page.evaluate("window.answer") is False and not out
    page.locator(opted_out).evaluate("(node) => node.dataset.pollGuard = 'off'")
    page.evaluate(start, "/list")
    answer()
    assert page.evaluate("window.answer") is True
    expect(page.locator("#list")).to_have_text("saved")


def test_a_late_answer_releases_only_the_kinds_it_names(keeper):
    keeper.clock.install()
    redraws(keeper, "wait")
    add(keeper, 5)
    keeper.wait_for_function("() => window.redraws.length === 1")
    add_other(keeper, 7)
    keeper.clock.run_for(10000)
    keeper.wait_for_function("() => window.redraws.length >= 2")  # the first one timed out
    keeper.evaluate("window.redraws[0](['set', 'other'])")  # what was sent after it began stays
    expect(rows(keeper)).to_have_text(["o 7 sent"])


def test_a_redraw_that_hangs_counts_as_failed_and_a_late_success_releases(keeper):
    redraws(keeper, "wait")
    add(keeper, 5)
    keeper.wait_for_function("() => window.redraws.length === 1")
    expect(keeper.locator(".queued-mark")).to_be_visible(timeout=15000)
    keeper.evaluate("window.redraws[0](true)")
    expect(rows(keeper)).to_have_count(0)


def test_a_release_keeps_what_was_sent_after_the_apps_own_request_began(keeper):
    redraws(keeper, "fail")
    add(keeper, 5)
    began = keeper.evaluate("Date.now()")
    keeper.wait_for_timeout(5)
    add(keeper, 7, key="b")
    keeper.evaluate("(began) => window.queue.shown(began)", began)
    expect(rows(keeper)).to_have_text(["b 7 sent"])


def add_other(page, amount, key="o"):
    return page.evaluate("""([amount, key]) =>
        window.queue.add({kind: 'other', key, data: {amount}, label: `Row ${key}`})""", [amount, key])


def test_a_redraw_releases_only_the_kinds_it_names(keeper):
    redraws(keeper, "fail")
    add(keeper, 5)
    add_other(keeper, 7)
    expect(rows(keeper)).to_have_text(["a 5 sent", "o 7 sent"])
    redraws(keeper, '["set"]')
    expect(rows(keeper)).to_have_text(["o 7 sent"], timeout=15000)
    wait_until(lambda: sent_store(keeper) == [7])
    # What a redraw leaves out stays on the device for the page loaded next.
    redraws(keeper, "[]")
    keeper.reload()
    expect(rows(keeper)).to_have_text(["o 7 sent"])


@pytest.mark.parametrize("answer", ["[]", '["set"]'])
def test_the_timer_stops_for_a_kind_that_redraws_keep_leaving_out(context, keeper, answer):
    keeper.clock.install()
    redraws(keeper, answer)
    add_other(keeper, 7)
    expect(keeper.locator(".queued-mark")).to_be_visible()
    for _ in range(5):
        keeper.clock.run_for(10000)
    assert keeper.evaluate("window.refreshed") == 2  # after the send's own redraw, which was the first of three
    # A return to the screen and coming back online still try.
    redraws(keeper, '["other"]')
    context.set_offline(True)
    context.set_offline(False)
    expect(rows(keeper)).to_have_count(0)


def test_answers_too_late_for_the_timeout_count_toward_the_timers_stop(keeper):
    keeper.clock.install()
    redraws(keeper, "slow")
    add_other(keeper, 7)

    def run(steps):
        for _ in range(steps):
            keeper.clock.run_for(2000)
            keeper.wait_for_timeout(20)  # the store's work is not on the page's clock

    run(40)
    calls = keeper.evaluate("window.refreshed")
    assert 1 <= calls <= 4
    run(20)
    assert keeper.evaluate("window.refreshed") == calls


def test_a_failed_redraw_is_tried_again_without_end(keeper):
    keeper.clock.install()
    redraws(keeper, "fail")
    add_other(keeper, 7)
    expect(keeper.locator(".queued-mark")).to_be_visible()
    for tries in range(1, 6):
        keeper.clock.run_for(10000)
        keeper.wait_for_function("(tries) => window.refreshed === tries", arg=tries)


def test_the_app_releases_only_the_kinds_it_names(keeper):
    redraws(keeper, "fail")
    add(keeper, 5)
    add_other(keeper, 7)
    keeper.evaluate("() => window.queue.shown(undefined, false)")
    expect(rows(keeper)).to_have_count(2)
    keeper.evaluate("() => window.queue.shown(Date.now(), ['other'])")
    expect(rows(keeper)).to_have_text(["a 5 sent"])
    assert sent_store(keeper) == [5]


def loads(page):
    return int(page.evaluate("sessionStorage.getItem('loads')"))


def test_a_reloading_refresh_reloads_once_and_keeps_the_kinds_it_leaves_out(keeper):
    redraws(keeper, "fail")
    add(keeper, 5)
    add_other(keeper, 7)
    expect(rows(keeper)).to_have_text(["a 5 sent", "o 7 sent"])
    redraws(keeper, "reload")
    keeper.evaluate("window.dispatchEvent(new Event('online'))")
    keeper.wait_for_function("() => sessionStorage.getItem('loads') === '2'")
    expect(rows(keeper)).to_have_text(["o 7 sent"])
    keeper.wait_for_timeout(1000)
    assert loads(keeper) == 2
    assert sent_store(keeper) == [7]


def test_a_reloading_refresh_does_not_loop_over_a_write_that_cannot_be_sent(keeper, site):
    redraws(keeper, "[]")
    add_other(keeper, 7)
    site.script = [(500, {})] * 50
    add(keeper, 5)
    redraws(keeper, "reload")
    keeper.reload()
    expect(rows(keeper)).to_have_count(2)
    keeper.wait_for_timeout(1000)
    assert loads(keeper) == 2


def test_a_reloading_refresh_still_reloads_after_a_refusal(keeper, site):
    """Of a kind the page doesn't show, with only such kinds held."""
    redraws(keeper, "[]")
    add_other(keeper, 7)
    redraws(keeper, "reload")
    site.script = [(409, REFUSAL)]
    keeper.evaluate("() => { window.queue.add({kind: 'other', key: 'p', data: {amount: 8}, label: 'Row p'}); }")
    keeper.wait_for_function("() => sessionStorage.getItem('loads') === '2'")
    expect(toast(keeper)).to_contain_text("Row p was not saved.")
    keeper.wait_for_timeout(1000)
    assert loads(keeper) == 2


def with_htmx(context, site, body, query=""):
    page = open_page(context, site, query)
    page.add_script_tag(path=str(HTMX))
    page.evaluate("(body) => document.body.insertAdjacentHTML('beforeend', body)", body)
    return page


def test_a_page_without_the_region_does_not_release(context, site):
    """The page that shows the entry may be opened from an offline copy."""
    page = with_htmx(context, site, "")
    assert page.evaluate("() => window.ui.refetch('/list', {target: '#list'})") is False


def test_refetches_asked_for_together_each_redraw_their_region(context, site):
    """Two regions in one `refresh`, or two queues on one page: htmx itself would put the second off."""
    page = with_htmx(context, site, '<p id="one"></p><p id="two"></p>')
    page.route("**/part/*", lambda route: route.fulfill(content_type="text/html", body=route.request.url[-3:]))
    page.evaluate("""() => { window.limits = [];
        document.addEventListener('htmx:beforeRequest', (e) => limits.push(e.detail.xhr.timeout)); }""")
    assert page.evaluate("""() => Promise.all(['one', 'two'].map((name) =>
        window.ui.refetch(`/part/${name}`, {target: `#${name}`})))""") == [True, True]
    expect(page.locator("#one")).to_have_text("one")
    expect(page.locator("#two")).to_have_text("two")
    assert page.evaluate("limits") == [30000, 30000]  # a dead connection does not hold up the next try


def test_a_refetch_does_not_displace_the_pages_own_requests(context, site):
    page = with_htmx(context, site, '<p id="list"></p>')
    out = []
    page.route("**/act/*", lambda route: out.append(route))
    page.evaluate("""() => { for (const n of [1, 2]) htmx.ajax('GET', `/act/${n}`, {target: '#list', swap: 'none'}); }""")
    assert page.evaluate("() => window.ui.refetch('/list', {target: '#list'})") is False
    for name in ["1", "2"]:  # the second waits in htmx's queue for the first
        wait_until(lambda: page.evaluate("1") and out)
        route = out.pop()
        assert route.request.url.endswith(name)
        route.fulfill(content_type="text/html", body="")


BROKEN_SENT_STORE = {
    # A real open throws or fails where storage is refused; it waits without end behind a delete a frozen tab blocks.
    "throws": "throw new DOMException('refused', 'UnknownError')",
    "hangs": "return {}",
}


@pytest.mark.parametrize("way", BROKEN_SENT_STORE)
def test_a_sent_store_that_does_not_open_costs_no_write(context, site, way):
    context.add_init_script("""
        const open = IDBFactory.prototype.open;
        IDBFactory.prototype.open = function (name, ...rest) {
            if (name.endsWith('-queue-sent')) { %s; }
            return open.call(this, name, ...rest);
        };""" % BROKEN_SENT_STORE[way])
    page = open_page(context, site, "?keep")
    redraws(page, "fail")
    page.evaluate("() => { window.queue.add({kind: 'set', key: 'a', data: {amount: 5}, label: 'Row a'}); }")
    expect(rows(page)).to_have_text("a 5 sent", timeout=15000)
    assert site.amounts() == [5]
    assert entries(page) == []
    redraws(page, "ok")
    page.evaluate("window.dispatchEvent(new Event('online'))")
    expect(rows(page)).to_have_count(0, timeout=15000)
