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
  const legacy = new URLSearchParams(location.search).has("legacy") ? [{
    database: "old-outbox", queue: "writes", parked: "failed",
    convert: (record, {parked}) => ({kind: "set", label: record.label, data: {amount: record.amount},
      ...(parked ? {error: record.error} : {})}),
  }] : [];
  window.queue = writeQueue.create({
    name: "test",
    legacy,
    statusNote: "Totals don't include them.",
    kinds: {set: {
      url: "/api/set",
      body: (e) => ({name: e.key, amount: e.data.amount, seen: e.seen}),
      value: (e) => e.data.amount,
      typed: (e) => `$${e.data.amount}`,
      undone: (e) => (e.data.keep ? {data: {amount: e.data.keep}, label: `Kept ${e.label}`} : null),
    }},
    paint: (entries) => {
      const rows = document.getElementById("rows");
      rows.replaceChildren(...entries.map((entry) => {
        const row = document.createElement("div");
        row.append(`${entry.key} ${entry.data.amount} `, writeQueue.badge(entry));
        return row;
      }));
    },
    synced: (results) => window.synced.push(...results.map((r) => r.entry.data.amount)),
    refresh: () => { window.refreshed += 1; },
  });
});
</script></body></html>""" % "".join(f'<script src="/static/{path}" defer></script>' for path in SCRIPTS)


class Site:
    """POST /api/set answers from `script` (one item per request, then "ok") and records what arrived."""

    def __init__(self):
        self.received: list[dict] = []
        self.script: list = []  # "ok", "drop", or (status, body)
        self.hold: Event | None = None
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
                return self.send(200, "text/html", PAGE.encode())

            def do_POST(self):
                site.received.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                answer = site.script.pop(0) if site.script else "ok"
                if site.hold:
                    site.hold.wait(30)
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
    page.wait_for_timeout(300)  # the tap is waiting for the pass
    site.hold.set()
    expect(page.locator(".toast")).to_contain_text("Already sent.")


def test_undo_while_a_hanging_send_fails_takes_the_write_back(page, site):
    """The tap waits for the request in flight, and no further pass may send the write first."""
    site.hold = Event()
    site.script = [(503, {})]
    page.evaluate("""() => {
        window.adding = window.queue.add({kind: 'set', key: 'a', data: {amount: 5}, label: 'Row a'});
    }""")
    wait_until(lambda: site.amounts() == [5])
    page.evaluate("async () => { window.undoing = window.queue.undo((await window.queue.list())[0].id); }")
    page.wait_for_timeout(200)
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
    page.wait_for_timeout(200)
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
