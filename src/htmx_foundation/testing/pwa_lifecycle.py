"""Shared service-worker lifecycle helpers for Playwright tests.

Test-only; never served or precached. Wrap it with your own login and queue helpers.

- capture_lifecycle(page) before the first navigation records online/offline,
  controllerchange, worker states, outbox:state and HTMX swap events in
  window.__lifecycle (also logged as `pwa-lifecycle:` console lines), plus page
  errors, failed requests and navigations on the Python side.
- wait(page, predicate) bounds every browser wait (10 s) and fails with
  diagnostics(page): URL, connectivity, visibility, events, controller,
  registrations and cache names. Write a Promise-returning predicate as
  `async () => ...`: it is polled from Python, because wait_for_function
  returns at once on a Promise.
- wait_for_control(page) waits for an activated registration, then a controller.
- prepare_reconnect(page) is for reconnect tests only: activation, one explicit
  reload, control. A first-load test must assert natural control without it.
- observe_claim(page, allow) records `pwa:claim` requests in
  window.__claimRequested and, with allow=False, suppresses them (control run).
- ActivationRace reproduces the navigation/activation race over real HTTP.
  Playwright request routing changes worker selection timing, so it cannot.
"""
from __future__ import annotations

import http.client
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
from urllib.parse import urlsplit

PREFIX = "pwa-lifecycle:"

LIFECYCLE_JS = """(() => {
  window.__lifecycle = [];
  const record = (event, details = {}) => {
    const entry = {event, time: Date.now(), online: navigator.onLine, url: location.href, ...details};
    window.__lifecycle.push(entry);
    console.debug('PREFIX' + JSON.stringify(entry));
  };
  for (const event of ['online', 'offline']) window.addEventListener(event, () => record(event));
  document.addEventListener('visibilitychange', () => record('visibilitychange', {hidden: document.hidden}));
  window.addEventListener('outbox:state', e => record('outbox', e.detail));
  for (const event of ['htmx:beforeRequest', 'htmx:afterSwap', 'htmx:afterSettle']) {
    document.addEventListener(event, e => record(event, {target: e.target.id}));
  }
  if (!('serviceWorker' in navigator)) return;
  navigator.serviceWorker.addEventListener('controllerchange', () => record('controllerchange'));
  const register = navigator.serviceWorker.register.bind(navigator.serviceWorker);
  navigator.serviceWorker.register = async (...args) => {
    const registration = await register(...args);
    const observe = worker => {
      if (!worker) return;
      record('worker', {state: worker.state, script: worker.scriptURL});
      worker.addEventListener('statechange', () => record('worker', {state: worker.state, script: worker.scriptURL}));
    };
    observe(registration.installing);
    observe(registration.waiting);
    observe(registration.active);
    registration.addEventListener('updatefound', () => observe(registration.installing));
    return registration;
  };
})()""".replace("PREFIX", PREFIX)

CLAIM_JS = """(() => {
  const postMessage = ServiceWorker.prototype.postMessage;
  ServiceWorker.prototype.postMessage = function(message, ...rest) {
    if (message?.type === 'pwa:claim') {
      window.__claimRequested = true;
      if (!ALLOW) return;
    }
    return postMessage.call(this, message, ...rest);
  };
})()"""


def capture_lifecycle(page) -> None:
    page._pwa_diagnostics = []
    log = page._pwa_diagnostics.append
    page.on("pageerror", lambda error: log({"pageerror": str(error)}))
    page.on("console", lambda message: log({"console": message.text})
            if message.type in ("error", "warning") or message.text.startswith(PREFIX) else None)
    page.on("requestfailed", lambda request: log({"failed_request": request.url, "failure": request.failure}))
    page.on("framenavigated", lambda frame: log({"navigation": frame.url}) if frame == page.main_frame else None)
    page.on("request", lambda request: log({"navigation_request": request.url})
            if request.is_navigation_request() else None)
    page.add_init_script(LIFECYCLE_JS)


def diagnostics(page) -> str:
    try:
        state = page.evaluate("""async () => ({
          url: location.href, online: navigator.onLine, visibility: document.visibilityState,
          events: window.__lifecycle || null,
          controller: navigator.serviceWorker?.controller?.scriptURL || null,
          workers: navigator.serviceWorker ? (await navigator.serviceWorker.getRegistrations()).map(r => ({
            scope: r.scope, installing: r.installing?.state || null,
            waiting: r.waiting?.state || null, active: r.active?.state || null
          })) : null,
          caches: await caches.keys()
        })""")
    except Exception as error:  # a closed or navigating page still reports the Python-side log
        state = {"unavailable": str(error)}
    return json.dumps({"page": state, "browser": getattr(page, "_pwa_diagnostics", None)}, indent=2)


def wait(page, predicate, *, arg=None, timeout=10000) -> None:
    # page.wait_for_function treats a returned Promise as truthy and returns at
    # once, so an async predicate is polled from Python (page.evaluate awaits
    # it). A predicate that returns a Promise must be written `async`.
    if predicate.lstrip().startswith("async"):
        _poll(page, predicate, arg, timeout)
        return
    try:
        page.wait_for_function(predicate, arg=arg, timeout=timeout)
    except Exception as error:
        raise AssertionError(f"Browser wait failed: {predicate}\n{diagnostics(page)}") from error


def _poll(page, predicate, arg, timeout) -> None:
    deadline = time.monotonic() + timeout / 1000
    error = None
    while True:
        try:
            if page.evaluate(predicate, arg):
                return
            error = None
        except Exception as caught:  # a navigation destroys the context mid-evaluate: retry
            error = caught
        if time.monotonic() >= deadline:
            raise AssertionError(f"Browser wait failed: {predicate}\n{diagnostics(page)}") from error
        page.wait_for_timeout(50)


def wait_for_activation(page) -> None:
    wait(page, "async () => (await navigator.serviceWorker.getRegistration())?.active?.state === 'activated'")


def wait_for_control(page) -> None:
    # An active registration and control of this document are distinct; neither wait is unbounded.
    wait_for_activation(page)
    wait(page, "() => navigator.serviceWorker.controller !== null")


def prepare_reconnect(page) -> None:
    """Isolate claiming from a reconnect test: activation, one explicit reload, control."""
    wait_for_activation(page)
    page.reload()
    wait_for_control(page)
    page.evaluate("window.__loaded = true")


def observe_claim(page, allow: bool = True) -> None:
    page.add_init_script(CLAIM_JS.replace("ALLOW", "true" if allow else "false"))


class ActivationRace:
    """A real HTTP proxy that makes a navigation cross worker activation.

    `gate_path` (a request made only by the worker's install, such as a
    precached page) waits until the browser has requested `hold_path` (the
    navigation target); the `hold_path` response is held until release().
    Call release_on_claim(page, claimed_path) after capture_lifecycle: it
    releases the held response once activation has claimed the document at
    `claimed_path`, so the held document commits after activation, uncontrolled
    unless the claim request recovers it.

        with ActivationRace(live_server.base_url, gate_path="/offline", hold_path="/") as race:
            race.release_on_claim(page, "/login")
            page.goto(race.base_url + "/login") ...
    """

    def __init__(self, upstream: str, *, gate_path: str, hold_path: str, timeout: float = 10):
        self.upstream = urlsplit(upstream)
        self.gate_path = gate_path
        self.hold_path = hold_path
        self.timeout = timeout
        self.hold_requested = Event()
        self.released = Event()
        self.errors: list[str] = []
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._thread = Thread(target=self._server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_port}"

    def release(self) -> None:
        self.released.set()

    def release_on_claim(self, page, claimed_path: str) -> None:
        def on_console(message):
            if not message.text.startswith(PREFIX):
                return
            entry = json.loads(message.text[len(PREFIX):])
            if entry.get("event") == "controllerchange" and urlsplit(entry.get("url", "")).path == claimed_path:
                self.release()
        page.on("console", on_console)

    def _handler(self):
        race = self

        class Handler(BaseHTTPRequestHandler):
            def forward(self):
                path = urlsplit(self.path).path
                if path == race.gate_path and not race.hold_requested.wait(race.timeout):
                    race.errors.append(f"{race.hold_path} was never requested before {path}")
                if path == race.hold_path and self.command == "GET":
                    race.hold_requested.set()
                    if not race.released.wait(race.timeout):
                        race.errors.append(f"{path} was never released")
                connection = http.client.HTTPConnection(race.upstream.hostname or "127.0.0.1", race.upstream.port, timeout=10)
                try:
                    body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                    connection.request(self.command, self.path, body=body, headers=dict(self.headers))
                    response = connection.getresponse()
                    body = response.read()
                    self.send_response(response.status)
                    for name, value in response.getheaders():
                        if name.lower() not in ("content-length", "transfer-encoding", "connection"):
                            self.send_header(name, value)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                finally:
                    connection.close()

            do_GET = forward
            do_POST = forward

            def log_message(self, format, *args):
                pass

        return Handler

    def __enter__(self) -> "ActivationRace":
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.hold_requested.set()
        self.released.set()
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)
