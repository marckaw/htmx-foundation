"""PWA behaviour: the pwa-register.js claim request.

Run with `uv run pytest -q -m browser` (after `playwright install chromium`).
Service workers need a real HTTP origin, so pages come from a threaded local
server instead of Playwright routing (which also changes worker timing).
"""
from __future__ import annotations

import mimetypes
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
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

class Fixture:
    def __init__(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self.handler())
        self.thread = Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base_url(self):
        return f"http://127.0.0.1:{self.server.server_port}"

    def handler(self):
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
                if path.startswith("/static/"):
                    asset = UI / path.lstrip("/")
                    if asset.is_file():
                        return self.send(200, mimetypes.guess_type(asset.name)[0], asset.read_bytes())
                    return self.send(404, "text/plain", "missing")
                title = {"/": "Home", "/login": "Login", "/offline": "Offline"}.get(path)
                if title is None:
                    return self.send(404, "text/plain", "missing")
                return self.send(200, "text/html", PAGE.format(title=title))

            def log_message(self, format, *args):
                pass

        return Handler


@pytest.fixture(scope="module")
def site():
    fixture = Fixture()
    fixture.thread.start()
    yield fixture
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
