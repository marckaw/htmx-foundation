"""sw-pages.js: the bounded, network-first page path of an app's service worker.

Run with `uv run pytest -q -m browser` (after `playwright install chromium`). The
server is real and threaded: a path can be held (a network that stays silent) and
the server can be shut down (a refused connection).
"""
from __future__ import annotations

import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread, Timer
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright

import htmx_foundation
from htmx_foundation.testing.pwa_lifecycle import wait, wait_for_control

pytestmark = pytest.mark.browser

SCRIPT = htmx_foundation.STATIC_DIR / "js/sw-pages.js"
REGISTER = htmx_foundation.STATIC_DIR / "js/pwa-register.js"
UI = htmx_foundation.STATIC_DIR / "js/ui.js"

FORM = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Form</title>
<script src="/static/js/ui.js" defer></script></head><body>
<form method="post" action="/save"><input name="note" id="note"><button id="save">Save</button></form>
<script src="/static/js/pwa-register.js"></script></body></html>"""

PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>{title}</title>{head}</head>
<body><h1>{title}</h1><script src="/static/js/pwa-register.js"></script></body></html>"""

WORKER = """
importScripts('/static/js/sw-pages.js?v=test');
const pages = self.foundationPages.create({cacheName: 'pages', offlineUrl: '/offline', %s});
self.addEventListener('install', (event) => {
  event.waitUntil(caches.open('static').then((cache) => cache.add('/offline')).then(() => self.skipWaiting()));
});
self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()));
self.addEventListener('fetch', (event) => {
  if (pages.handle(event)) return;
  if (new URL(event.request.url).pathname === '/healthz') return event.respondWith(new Response('from the worker'));
  if (new URL(event.request.url).pathname.startsWith('/static/')) {  // cache-first, as an app's static path is
    event.respondWith(caches.match(event.request).then((cached) => cached || fetch(event.request)));
  }
});
self.addEventListener('message', (event) => { if (pages.warm(event)) return; });
"""


class Site:
    def __init__(self):
        self.options = ""          # extra create() options, as JavaScript object members
        self.version = 1           # shown in every page title, to tell a fresh response from a cached one
        self.status = 200
        self.manifest_link = ""
        self.posted: list[str] = []
        self.save_status = 303     # what a POST answers; 0 closes the connection
        self.holds: dict[str, Event] = {}
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self.handler())
        self.thread = Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base_url(self):
        return f"http://127.0.0.1:{self.server.server_port}"

    def hold(self, path):
        self.holds[path] = Event()
        return self.holds[path]

    def stop(self):
        for event in self.holds.values():
            event.set()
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
                self.send_header("Cache-Control", "no-store")
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                path = urlsplit(self.path).path
                if path == "/sw.js":
                    return self.send(200, "text/javascript", WORKER % site.options)
                if path == "/static/js/sw-pages.js":
                    return self.send(200, "text/javascript", SCRIPT.read_bytes())
                if path == "/static/js/pwa-register.js":
                    return self.send(200, "text/javascript", REGISTER.read_bytes())
                if path == "/static/js/ui.js":
                    return self.send(200, "text/javascript", UI.read_bytes())
                if path == "/healthz":
                    return self.send(200, "text/plain", "ok")
                version = site.version  # as when the request arrived: a held response is an old one
                if path == "/static/manifest.json":
                    return self.send(200, "application/manifest+json", f'{{"name": "v{version}"}}')
                if path in site.holds:
                    site.holds[path].wait(30)
                if path == "/moved":
                    return self.send(302, "text/plain", "", {"Location": "/login"})
                if path == "/offline":
                    return self.send(200, "text/html", "<!doctype html><title>Offline</title>")
                if self.headers.get("HX-Request"):
                    return self.send(200, "text/html", "<p>fragment</p>")
                if path == "/form":
                    return self.send(200, "text/html", FORM)
                return self.send(site.status, "text/html", PAGE.format(title=f"{self.path} v{version}", head=site.manifest_link))

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                site.posted.append(self.path)
                if not site.save_status:
                    self.close_connection = True
                    return None
                if site.save_status == 303:
                    return self.send(303, "text/plain", "", {"Location": "/saved"})
                return self.send(site.save_status, "text/html", "<!doctype html><title>Answer</title>")

            def log_message(self, format, *args):
                pass

        return Handler


@pytest.fixture
def site():
    fixture = Site()
    fixture.thread.start()
    yield fixture
    fixture.stop()


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as playwright:
        instance = playwright.chromium.launch()
        yield instance
        instance.close()


@pytest.fixture
def page(browser):
    context = browser.new_context()
    yield context.new_page()
    context.close()


def start(page, site, options=""):
    """Install the worker and leave the page controlled, with nothing in the page cache."""
    site.options = options
    page.goto(f"{site.base_url}/start")
    wait_for_control(page)


def visit(page, site, path):
    started = time.monotonic()
    page.goto(f"{site.base_url}{path}")
    return page.title(), time.monotonic() - started


def entry(page, path):
    return page.evaluate("async (path) => (await (await caches.open('pages')).match(path))?.text() ?? null", path)


def wait_for_entry(page, path, text):
    wait(page, f"""async () => ((await (await (await caches.open('pages')).match('{path}'))?.text()) ?? '')
                                  .includes('{text}')""")


def test_a_response_within_the_limit_is_served_fresh(page, site):
    start(page, site)
    visit(page, site, "/a")
    wait_for_entry(page, "/a", "/a v1")
    site.version = 2
    assert visit(page, site, "/a")[0] == "/a v2"
    wait_for_entry(page, "/a", "/a v2")


def test_a_silent_network_shows_the_cached_copy_at_3_seconds_and_the_late_response_refreshes_it(page, site):
    start(page, site)
    visit(page, site, "/a")
    wait_for_entry(page, "/a", "/a v1")
    site.version = 2
    release = site.hold("/a")
    title, seconds = visit(page, site, "/a")
    assert title == "/a v1"
    assert 2.9 <= seconds < 4.5, seconds
    release.set()
    wait_for_entry(page, "/a", "/a v2")


def test_an_uncached_page_waits_past_the_limit(page, site):
    start(page, site, "boundMs: 300")
    release = site.hold("/slow")
    Timer(1.5, release.set).start()
    title, seconds = visit(page, site, "/slow")
    assert title == "/slow v1"
    assert seconds >= 1.4, seconds


def test_a_refused_connection_serves_the_cached_copy_or_the_offline_page(page, site):
    start(page, site)
    visit(page, site, "/a")
    wait_for_entry(page, "/a", "/a v1")
    site.stop()
    title, seconds = visit(page, site, "/a")
    assert title == "/a v1"
    assert seconds < 2.5, seconds
    assert visit(page, site, "/never-seen")[0] == "Offline"


def test_redirects_and_errors_are_not_cached(page, site):
    start(page, site)
    assert visit(page, site, "/moved")[0] == "/login v1"
    wait_for_entry(page, "/login", "/login v1")
    assert entry(page, "/moved") is None
    visit(page, site, "/a")
    wait_for_entry(page, "/a", "/a v1")
    site.status, site.version = 500, 2
    assert visit(page, site, "/a")[0] == "/a v2"
    assert "/a v1" in entry(page, "/a")


def test_an_htmx_request_goes_to_the_network_and_leaves_the_page_entry(page, site):
    start(page, site)
    visit(page, site, "/a")
    wait_for_entry(page, "/a", "/a v1")
    body = page.evaluate("async () => (await fetch('/a', {headers: {'HX-Request': 'true', Accept: 'text/html'}})).text()")
    assert body == "<p>fragment</p>"
    assert "/a v1" in entry(page, "/a")
    page.evaluate("async () => (await fetch('/b', {headers: {Accept: 'text/html'}})).text()")
    assert entry(page, "/b") is None


def test_ignored_parameters_widen_a_missed_lookup_but_others_do_not(page, site):
    start(page, site, "boundMs: 300, ignoreParams: ['saved', 'back']")
    visit(page, site, "/a")
    visit(page, site, "/a?before=1")
    wait_for_entry(page, "/a?before=1", "before=1")
    site.hold("/a")
    assert visit(page, site, "/a?saved=1")[0] == "/a v1"
    assert visit(page, site, "/a?before=1&back=x")[0] == "/a?before=1 v1"
    site.stop()
    assert visit(page, site, "/a?before=2")[0] == "Offline"


def test_an_ignored_parameter_match_takes_the_copy_stored_last(page, site):
    start(page, site, "ignoreParams: ['saved', 'back']")
    visit(page, site, "/a")
    wait_for_entry(page, "/a", "/a v1")
    visit(page, site, "/a?back=1")
    wait_for_entry(page, "/a?back=1", "/a?back=1 v1")
    site.version = 2
    visit(page, site, "/a")
    wait_for_entry(page, "/a", "/a v2")
    site.stop()
    assert visit(page, site, "/a?saved=1")[0] == "/a v2"
    assert visit(page, site, "/a?back=1")[0] == "/a?back=1 v1"  # the exact URL wins


def test_skip_and_store_hooks(page, site):
    start(page, site, """skip: (url) => url.pathname === '/skipped',
      store: async (request, response) => (await caches.open('pages')).put('/stored-by-hook', response)""")
    visit(page, site, "/skipped")
    visit(page, site, "/a")
    wait_for_entry(page, "/stored-by-hook", "/a v1")
    assert entry(page, "/a") is None
    assert entry(page, "/skipped") is None


def test_warmed_pages_open_without_a_network(page, site):
    start(page, site)
    assert page.evaluate("warmPages(['/a', '/b?x=1'])") is True
    site.stop()
    assert visit(page, site, "/a")[0] == "/a v1"
    assert visit(page, site, "/b?x=1")[0] == "/b?x=1 v1"


def test_warming_stores_no_redirect_or_error_and_says_so(page, site):
    start(page, site)
    assert page.evaluate("warmPages(['/a', '/moved'])") is False
    assert "/a v1" in entry(page, "/a")
    assert entry(page, "/moved") is None
    site.status, site.version = 500, 2
    assert page.evaluate("warmPages(['/a'])") is False
    assert "/a v1" in entry(page, "/a")
    site.stop()
    assert page.evaluate("warmPages(['/a'])") is False


def test_a_late_response_does_not_replace_a_copy_fetched_after_it(page, site):
    start(page, site, "boundMs: 300")
    release = site.hold("/a")
    page.evaluate("() => { window.first = warmPages(['/a']); }")
    time.sleep(0.5)  # the first request has reached the server, which answers with version 1 when released
    del site.holds["/a"]
    site.version = 2
    visit_title, _ = visit(page, site, "/b")
    assert visit_title == "/b v2"
    assert page.evaluate("warmPages(['/a'])") is True
    assert "/a v2" in entry(page, "/a")
    release.set()
    time.sleep(0.5)
    assert "/a v2" in entry(page, "/a")


def test_the_manifest_comes_from_the_network_past_a_cache_first_worker(page, site):
    site.manifest_link = '<link rel="manifest" href="/static/manifest.json">'
    start(page, site)
    page.evaluate("async () => (await caches.open('static')).add('/static/manifest.json')")
    site.version = 2
    visit(page, site, "/a")
    manifest = page.context.new_cdp_session(page).send("Page.getAppManifest")
    assert json.loads(manifest["data"]) == {"name": "v2"}


def test_keep_pages_warms_once_an_hour_and_again_for_a_new_worker(page, site):
    start(page, site)
    page.evaluate("() => window.keepPages(['/kept'])")
    wait_for_entry(page, "/kept", "/kept v1")
    site.version = 2
    page.reload()
    page.evaluate("() => window.keepPages(['/kept'])")
    page.wait_for_timeout(500)
    assert "v1" in entry(page, "/kept")
    page.evaluate("() => navigator.serviceWorker.dispatchEvent(new Event('controllerchange'))")
    wait_for_entry(page, "/kept", "/kept v2")


def saved_copy(page):
    return page.evaluate("document.documentElement.getAttribute('data-saved-copy')")


def test_a_cached_copy_is_marked_and_a_fresh_page_is_not(page, site):
    start(page, site)
    page.goto(f"{site.base_url}/list")
    wait(page, "async () => !!(await (await caches.open('pages')).match('/list'))")
    assert saved_copy(page) is None
    site.stop()
    page.reload()
    assert page.title() == "/list v1"
    assert saved_copy(page).endswith(" GMT")
    stored = page.evaluate("async () => (await (await caches.open('pages')).match('/list')).text()")
    assert "data-saved-copy" not in stored and "data-saved-copy" not in page.inner_html("body")
    page.goto(f"{site.base_url}/never")
    assert page.title() == "Offline" and saved_copy(page) is None


def test_healthz_is_left_to_the_network(page, site):
    start(page, site)
    assert page.evaluate("async () => (await fetch('/healthz', {cache: 'no-store'})).text()") == "ok"


def open_form(page, site):
    start(page, site)
    page.goto(f"{site.base_url}/form")
    wait_for_control(page)
    page.fill("#note", "typed words")


LOST = "The connection dropped while saving. It may have been saved: check before you send it again."


@pytest.mark.parametrize("status", [0, 502, 503, 504], ids=["dropped", "502", "503", "504"])
def test_a_save_that_loses_its_connection_keeps_the_page_and_says_so(page, site, status):
    open_form(page, site)
    other = page.context.new_page()
    other.goto(f"{site.base_url}/list")
    twin = page.context.new_page()
    twin.goto(f"{site.base_url}/form")
    site.save_status = status
    page.bring_to_front()
    page.click("#save")
    expect(page.locator("#request-feedback .toast--error")).to_contain_text(LOST)
    assert page.url == f"{site.base_url}/form" and page.input_value("#note") == "typed words"
    assert len(site.posted) >= 1
    page.wait_for_timeout(200)
    assert not other.locator("#request-feedback").count()
    assert not twin.locator("#request-feedback").count()


def test_an_offline_save_keeps_the_page(page, site):
    open_form(page, site)
    site.stop()
    page.click("#save")
    expect(page.locator("#request-feedback .toast--error")).to_contain_text(LOST)
    assert page.input_value("#note") == "typed words"


@pytest.mark.parametrize("status, title", [(303, "/saved v1"), (500, "Answer"), (422, "Answer")])
def test_other_answers_to_a_save_pass_through(page, site, status, title):
    open_form(page, site)
    site.save_status = status
    page.click("#save")
    page.wait_for_function("(title) => document.title === title", arg=title)


def test_without_a_client_id_the_page_at_the_referrer_is_told(page, site, monkeypatch):
    # Chromium names the sending page on a form's POST. The fallback is for a browser that leaves the id empty.
    monkeypatch.setattr(sys.modules[__name__], "WORKER", WORKER.replace("if (pages.handle(event)) return;", """
  const nameless = {request: event.request, clientId: '', respondWith: (r) => event.respondWith(r),
    waitUntil: (p) => event.waitUntil(p)};
  if (pages.handle(nameless)) return;"""))
    open_form(page, site)
    other = page.context.new_page()
    other.goto(f"{site.base_url}/list")
    site.save_status = 502
    page.bring_to_front()
    page.click("#save")
    expect(page.locator("#request-feedback .toast--error")).to_contain_text(LOST)
    assert not other.locator("#request-feedback").count()
