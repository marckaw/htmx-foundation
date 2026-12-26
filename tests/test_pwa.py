"""PWA behaviour: the pwa-register.js claim request and outbox-sync.js scheduling.

Run with `uv run pytest -q -m browser` (after `playwright install chromium`).
Service workers need a real HTTP origin, so pages come from a threaded local
server instead of Playwright routing (which also changes worker timing).
"""
from __future__ import annotations

import json
import mimetypes
import sys
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import sync_playwright

import htmx_foundation
from htmx_foundation.testing.pwa_lifecycle import (
    ActivationRace,
    capture_lifecycle,
    diagnostics,
    observe_claim,
    prepare_reconnect,
    wait,
    wait_for_activation,
    wait_for_control,
)

pytestmark = pytest.mark.browser

UI = Path(htmx_foundation.__file__).resolve().parent  # holds static/ and templates/

PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>{title}</title>
<script src="/static/js/pwa-register.js"></script></head>
<body><h1>{title}</h1><a id="next" href="/">Home</a></body></html>"""

# A minimal app-owned worker: precache, skipWaiting, claim on activation, and
# the claim-message handler every adopting app adds.
WORKER = """
const CACHE = 'fixture-v1';
self.addEventListener('install', (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(['/offline'])).then(() => self.skipWaiting()));
});
self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()));
self.addEventListener('message', (event) => {
  if (event.data?.type === 'pwa:claim') event.waitUntil(self.clients.claim());
});
self.addEventListener('fetch', (event) => {
  if (event.request.mode === 'navigate') {
    event.respondWith(fetch(event.request).catch(() => caches.match('/offline')));
  }
});
"""

OUTBOX_PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>Outbox</title>
<script src="/static/js/outbox-sync.js" defer></script>
<script>
  // A fake app: queue entries in memory; mode decides what each POST does.
  window.queue = []; window.sent = []; window.flushes = []; window.notices = []; window.states = [];
  window.mode = 'ok'; window.gate = null; window.active = 0; window.maxActive = 0;
  window.hidden = false;
  Object.defineProperty(document, 'hidden', {get: () => window.hidden});
  Object.defineProperty(document, 'visibilityState', {get: () => window.hidden ? 'hidden' : 'visible'});
  window.setHidden = (value) => { window.hidden = value; document.dispatchEvent(new Event('visibilitychange')); };
  window.addEventListener('outbox:state', (e) => states.push(e.detail));
  document.addEventListener('DOMContentLoaded', () => {
    window.sync = outboxSync.create({
      name: 'fixture',
      pending: async () => queue.length,
      onLoginExpired: () => notices.push('login'),
      flush: async (pass) => {
        active += 1; maxActive = Math.max(maxActive, active);
        flushes.push({at: Date.now(), queued: queue.length});
        try {
          const snapshot = [...queue];  // what a real flush reads before posting
          if (window.gate) await window.gate;
          for (const item of snapshot) {
            if (!pass.canContinue()) break;
            if (mode === 'login') return 'login';
            if (mode === 'throw') throw new Error('fixture failure');
            if (mode === 'fail') break;
            queue.splice(queue.indexOf(item), 1);
            sent.push(item);
          }
        } finally {
          active -= 1;
        }
      },
    });
  });
  window.holdPasses = () => { window.gate = new Promise((resolve) => { window.openGate = () => { window.gate = null; resolve(); }; }); };
</script></head><body><h1>Outbox</h1></body></html>"""


class Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        # The deadline tests make the page hang up before its answer: not worth a trace.
        if not isinstance(sys.exception(), (BrokenPipeError, ConnectionResetError)):
            super().handle_error(request, client_address)


class Fixture:
    def __init__(self):
        self.held = Event()
        self.server = Server(("127.0.0.1", 0), self.handler())
        self.thread = Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base_url(self):
        return f"http://127.0.0.1:{self.server.server_port}"

    def handler(self):
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def send(self, status, content_type, body, headers=None):
                body = body.encode() if isinstance(body, str) else body
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                path = urlsplit(self.path).path
                if path == "/sw.js":
                    return self.send(200, "text/javascript", WORKER)
                if path == "/outbox":
                    return self.send(200, "text/html", OUTBOX_PAGE)
                if path.startswith("/static/"):
                    asset = UI / path.lstrip("/")
                    if asset.is_file():
                        return self.send(200, mimetypes.guess_type(asset.name)[0], asset.read_bytes())
                    return self.send(404, "text/plain", "missing")
                title = {"/": "Home", "/login": "Login", "/offline": "Offline"}.get(path)
                if title is None:
                    return self.send(404, "text/plain", "missing")
                return self.send(200, "text/html", PAGE.format(title=title))

            def do_POST(self):
                path = urlsplit(self.path).path
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                if path == "/ack":
                    return self.send(200, "application/json", json.dumps({"ok": True}))
                if path == "/hang":  # headers only after the test releases it
                    fixture.held.wait(15)
                    return self.send(200, "application/json", json.dumps({"ok": True}))
                if path == "/slow-body":  # headers now, body after the test releases it
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", "11")
                    self.end_headers()
                    self.wfile.write(b'{"ok":')
                    self.wfile.flush()
                    fixture.held.wait(15)
                    self.wfile.write(b'true}')
                    return None
                return self.send(404, "text/plain", "missing")

            def log_message(self, format, *args):
                pass

        return Handler


@pytest.fixture(scope="module")
def site():
    fixture = Fixture()
    fixture.thread.start()
    yield fixture
    fixture.held.set()
    fixture.server.shutdown()
    fixture.server.server_close()


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        yield browser
        browser.close()


@pytest.fixture
def context(browser):
    context = browser.new_context()
    yield context
    context.close()


# ---------------------------------------------------------------- wait helper


def test_wait_awaits_an_async_predicate(context):
    # page.wait_for_function returns at once when the predicate returns a
    # Promise; wait() must poll it instead (found while testing an installed app).
    page = context.new_page()
    page.evaluate("setTimeout(() => { window.__ready = true; }, 300)")
    started = time.monotonic()
    wait(page, "async () => window.__ready === true")
    assert time.monotonic() - started >= 0.25
    started = time.monotonic()
    with pytest.raises(AssertionError, match="Browser wait failed"):
        wait(page, "async () => false", timeout=300)
    assert time.monotonic() - started >= 0.3


# ---------------------------------------------------------------- claim request


@pytest.mark.parametrize("allow_claim", [True, False], ids=["claim", "suppressed"])
def test_navigation_crossing_activation_claims_the_loaded_document(site, context, allow_claim):
    with ActivationRace(site.base_url, gate_path="/offline", hold_path="/") as race:
        page = context.new_page()
        capture_lifecycle(page)
        observe_claim(page, allow=allow_claim)
        race.release_on_claim(page, "/login")
        page.goto(race.base_url + "/login")
        # Navigate while the worker installs: its /offline precache waits until
        # "/" is requested, and "/" is held until activation claims /login.
        page.click("#next")
        wait(page, "() => location.pathname === '/' && document.readyState === 'complete'")
        page.evaluate("window.__firstLoad = true")
        wait(page, "() => window.__claimRequested === true")
        assert not race.errors, race.errors
        if allow_claim:
            wait_for_control(page)
            assert page.evaluate("window.__lifecycle.some(e => e.event === 'controllerchange')"), diagnostics(page)
        else:
            # Control run: activation claimed /login while "/" was in flight, so
            # the loaded document stays uncontrolled without the claim request.
            wait_for_activation(page)
            page.wait_for_timeout(500)
            assert page.evaluate("navigator.serviceWorker.controller === null"), diagnostics(page)
        assert page.evaluate("window.__firstLoad") is True  # recovered without a reload


def test_first_load_is_controlled_naturally_and_a_controlled_reload_sends_no_claim(site, context):
    page = context.new_page()
    capture_lifecycle(page)
    observe_claim(page)
    page.goto(site.base_url + "/")
    page.evaluate("window.__firstLoad = true")
    wait_for_control(page)
    assert page.evaluate("window.__firstLoad") is True
    prepare_reconnect(page)
    page.wait_for_timeout(300)
    assert page.evaluate("window.__claimRequested") is None


# ---------------------------------------------------------------- outbox scheduling


@pytest.fixture
def outbox(site, context):
    page = context.new_page()
    capture_lifecycle(page)
    now = datetime(2026, 1, 5, 12, 0, 0)
    page.clock.install(time=now)
    page.clock.pause_at(now + timedelta(seconds=1))
    page.goto(site.base_url + "/outbox")
    wait(page, "() => window.sync && window.states.some(s => s.state === 'idle')")
    return page


def queue(page, *items, request=True):
    page.evaluate("([items, request]) => { queue.push(...items); if (request) sync.request(); }", [list(items), request])


def flush_count(page):
    return page.evaluate("flushes.length")


def settle(page):
    # A pass over the in-memory queue is microtasks only; one evaluate round trip drains them.
    page.evaluate("() => new Promise((resolve) => queueMicrotask(resolve))")


def test_load_pass_runs_and_an_empty_queue_stops_scheduling(outbox):
    assert flush_count(outbox) == 1
    assert outbox.evaluate("sync.state()")["scheduled"] is False
    queue(outbox, "a")
    wait(outbox, "() => sent.includes('a') && !sync.state().scheduled && sync.state().pending === 0")


def test_failed_pass_retries_after_5_10_20_then_30_seconds(outbox):
    outbox.evaluate("mode = 'fail'")
    queue(outbox, "a")
    wait(outbox, "() => sync.state().scheduled")
    base = flush_count(outbox)
    for n, delay in enumerate((5000, 10000, 20000, 30000, 30000), start=1):
        outbox.clock.run_for(delay - 1)
        assert flush_count(outbox) == base + n - 1, f"retried before {delay} ms"
        outbox.clock.run_for(1)
        wait(outbox, f"() => flushes.length === {base + n} && sync.state().scheduled")
    outbox.evaluate("mode = 'ok'")
    outbox.clock.run_for(30000)
    wait(outbox, "() => queue.length === 0 && !sync.state().scheduled")
    assert outbox.evaluate("sync.state().delay") == 5000


def test_offline_ticks_keep_checking_and_recover_when_the_online_callback_is_missed(outbox, context):
    context.set_offline(True)
    queue(outbox, "a")
    wait(outbox, "() => sync.state().scheduled")
    base = flush_count(outbox)
    outbox.clock.run_for(5000)
    wait(outbox, "() => sync.state().scheduled && sync.state().delay === 20000")
    assert flush_count(outbox) == base  # offline ticks only re-read the queue
    # Swallow the natural online event so only the timer can recover the queue.
    outbox.evaluate("window.addEventListener('online', (e) => e.stopImmediatePropagation(), {capture: true})")
    context.set_offline(False)
    outbox.clock.run_for(10000)
    wait(outbox, "() => sent.includes('a') && queue.length === 0")


def test_natural_online_event_replays_at_once(outbox, context):
    context.set_offline(True)
    queue(outbox, "a")
    wait(outbox, "() => sync.state().scheduled")
    context.set_offline(False)
    wait(outbox, "() => sent.includes('a')")


def test_passes_are_serialized_and_a_write_during_a_pass_gets_another_pass(outbox):
    outbox.evaluate("holdPasses()")
    queue(outbox, "a")
    wait(outbox, "() => active === 1")
    queue(outbox, "b")
    for _ in range(3):
        outbox.evaluate("() => { sync.request(); }")  # do not await the gated pass
    outbox.evaluate("openGate()")
    wait(outbox, "() => queue.length === 0 && !sync.state().running")
    assert outbox.evaluate("sent") == ["a", "b"]
    assert outbox.evaluate("maxActive") == 1


def test_request_resolves_with_the_state_after_its_pass(outbox):
    outbox.evaluate("mode = 'fail'")
    result = outbox.evaluate("queue.push('a'); sync.request()")
    assert result["pending"] == 1 and result["scheduled"] is True
    outbox.evaluate("mode = 'ok'")
    result = outbox.evaluate("sync.request()")
    assert result["pending"] == 0 and result["scheduled"] is False


def test_hidden_page_stops_retries_and_foregrounding_resumes_at_once(outbox):
    outbox.evaluate("mode = 'fail'")
    queue(outbox, "a")
    wait(outbox, "() => sync.state().scheduled")
    outbox.clock.run_for(5000)
    wait(outbox, "() => sync.state().delay === 20000")
    outbox.evaluate("setHidden(true)")
    assert outbox.evaluate("sync.state().scheduled") is False
    base = flush_count(outbox)
    queue(outbox, "b")  # a committed write while hidden does not run a pass
    outbox.clock.run_for(60000)
    settle(outbox)
    assert flush_count(outbox) == base
    outbox.evaluate("mode = 'ok'; setHidden(false)")
    wait(outbox, "() => queue.length === 0")
    assert outbox.evaluate("sync.state().delay") == 5000


def test_expired_session_keeps_the_queue_notifies_once_and_pauses_until_a_lifecycle_trigger(outbox, context):
    outbox.evaluate("mode = 'login'")
    queue(outbox, "a")
    wait(outbox, "() => sync.state().loginPaused && !sync.state().running")
    assert outbox.evaluate("[queue, notices, sync.state().scheduled]") == [["a"], ["login"], False]
    base = flush_count(outbox)
    queue(outbox, "b")  # writes and time do not lift the pause
    outbox.clock.run_for(60000)
    settle(outbox)
    assert flush_count(outbox) == base
    outbox.evaluate("setHidden(true); setHidden(false)")  # foregrounding retries; still expired
    wait(outbox, f"() => flushes.length === {base + 1} && sync.state().loginPaused")
    assert outbox.evaluate("notices") == ["login"]  # one notice per loaded document
    outbox.evaluate("mode = 'ok'")
    context.set_offline(True)
    context.set_offline(False)  # natural online resumes
    wait(outbox, "() => queue.length === 0 && !sync.state().loginPaused")
    assert outbox.evaluate("sent") == ["a", "b"]


def test_a_throwing_flush_ends_scheduling_until_the_next_trigger(outbox):
    outbox.evaluate("mode = 'throw'")
    queue(outbox, "a")
    wait(outbox, "() => states.some(s => s.state === 'error') && !sync.state().running")
    assert outbox.evaluate("sync.state().scheduled") is False
    outbox.evaluate("mode = 'ok'")
    queue(outbox, "b")
    wait(outbox, "() => queue.length === 0")


# ---------------------------------------------------------------- request deadline


def test_post_deadline_aborts_a_request_with_no_response_at_10_seconds(outbox, site):
    site.held.clear()
    outbox.evaluate("""() => { window.result = null;
      outboxSync.postWithDeadline('/hang', {body: '{}'}, (r) => r.json())
        .then((r) => { result = 'resolved'; }, (e) => { result = e.name; }); }""")
    outbox.clock.run_for(9999)
    settle(outbox)
    assert outbox.evaluate("result") is None
    outbox.clock.run_for(1)
    wait(outbox, "() => result === 'AbortError'")
    site.held.set()


def test_post_deadline_covers_reading_the_body(outbox, site):
    site.held.clear()
    outbox.evaluate("""() => { window.result = null; window.headers = false;
      outboxSync.postWithDeadline('/slow-body', {body: '{}'}, (r) => { headers = true; return r.json(); })
        .then((r) => { result = 'resolved'; }, (e) => { result = e.name; }); }""")
    wait(outbox, "() => headers")
    outbox.clock.run_for(10000)
    wait(outbox, "() => result === 'AbortError'")
    site.held.set()


def test_post_deadline_returns_the_response_and_parsed_body(outbox):
    result = outbox.evaluate("""async () => {
      const {response, body} = await outboxSync.postWithDeadline('/ack', {body: '{}'}, (r) => r.json());
      return [response.status, body];
    }""")
    assert result == [200, {"ok": True}]
