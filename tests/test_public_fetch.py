"""The guard on addresses the user types: a local server and a faked resolver, no network."""

import gzip
import logging
import socket
import ssl
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests
import urllib3.util.connection
from htmx_foundation import public_fetch

PUBLIC = "93.184.216.34"
AGENT = "notes/1.0"


def get(url, **kwargs):
    return public_fetch.get(url, user_agent=AGENT, **kwargs)


def _resolves(monkeypatch, *answers):
    """`getaddrinfo` gives each answer (a tuple of addresses) in turn, the last one for good."""
    asked = []

    def fake(host, port, *args, **kwargs):
        addresses = answers[min(len(asked), len(answers) - 1)]
        asked.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port)) for address in addresses]

    monkeypatch.setattr(public_fetch.socket, "getaddrinfo", fake)
    return asked


@pytest.fixture
def connected(monkeypatch):
    """The addresses connections were opened to; every connect then fails."""
    seen = []

    def refuse(address, *args, **kwargs):
        seen.append(address[0])
        raise OSError("no network in this test")

    monkeypatch.setattr(urllib3.util.connection, "create_connection", refuse)
    return seen


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        kind, _, rest = self.path.lstrip("/").partition("/")
        if kind == "trickle":
            return self._trickle(rest)
        if kind in ("to", "moved"):
            body = b"x" * 100 if kind == "moved" else b""
            self.send_response(302)
            self.send_header("Location", rest)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        body = self.headers["User-Agent"].encode()
        if kind in ("big", "packed"):
            body = b"x" * int(rest)
        elif kind == "header":
            body = self.headers[rest].encode()
        self.send_response(404 if kind == "missing" else 200)
        if kind == "packed":
            body = gzip.compress(body)
            self.send_header("Content-Encoding", "gzip")
        if kind == "badheader":
            self.send_header("Bad Header", "x")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _trickle(self, part):
        """A byte every 0.05 s, so no single read times out: in the headers, or in a body that states its length
        or (where the end of the connection ends it) doesn't."""
        start = b"HTTP/1.0 200 OK\r\n"
        if part != "headers":
            start += (b"Content-Length: 1000\r\n" if part == "body" else b"") + b"\r\n"
        try:
            self.wfile.write(start)
            for _ in range(200):
                self.wfile.write(b"x")
                time.sleep(0.05)
        except OSError:
            pass  # given up on

    def log_message(self, *args):
        pass


@pytest.fixture
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def server_is_public(monkeypatch):
    """The test server's 127.0.0.1 passes for a public host; every other address keeps the real rule."""
    real = public_fetch._is_public
    monkeypatch.setattr(public_fetch, "_is_public", lambda address: address == "127.0.0.1" or real(address))


PRIVATE = [
    "127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.5", "169.254.169.254", "100.64.0.1", "0.0.0.0", "224.0.0.1",
    "::1", "fe80::1", "fec0::1", "fd00::1", "::ffff:127.0.0.1", "64:ff9b::a00:1", "2002:a00:1::",
    "::10.1.2.3", "::ffff:0:10.1.2.3",
]


@pytest.mark.parametrize("address", PRIVATE)
@pytest.mark.parametrize("scheme", ["http", "https"])
def test_a_private_address_is_refused_before_any_connection(monkeypatch, connected, scheme, address):
    _resolves(monkeypatch, (address,))
    with pytest.raises(public_fetch.Refused, match="feed.example is not a public address"):
        get(f"{scheme}://feed.example/secret-token")
    assert connected == []


def test_a_private_address_written_as_the_host_is_refused(connected):
    for url in ("http://127.0.0.1/", "http://[::1]:8000/", "http://2130706433/"):
        with pytest.raises(public_fetch.Refused):
            get(url)
    assert connected == []


def test_one_private_answer_refuses_the_host(monkeypatch, connected):
    _resolves(monkeypatch, (PUBLIC, "10.1.2.3"))
    with pytest.raises(public_fetch.Refused):
        get("http://feed.example/")
    assert connected == []


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_the_connection_uses_the_address_that_was_checked(monkeypatch, connected, scheme):
    asked = _resolves(monkeypatch, (PUBLIC,), ("10.1.2.3",))  # a rebinding name
    with pytest.raises(requests.ConnectionError):
        get(f"{scheme}://rebind.example/")
    assert asked == ["rebind.example"]
    assert connected == [PUBLIC]


def test_tls_verifies_the_host_name_not_the_address(monkeypatch):
    _resolves(monkeypatch, (PUBLIC,))
    here, there = socket.socketpair()
    monkeypatch.setattr(urllib3.util.connection, "create_connection", lambda *args, **kwargs: here)
    seen = []

    def wrap(context, sock, *args, server_hostname=None, **kwargs):
        seen.append((server_hostname, context.verify_mode))
        raise ssl.SSLError("far enough")

    monkeypatch.setattr(ssl.SSLContext, "wrap_socket", wrap)
    with there, here, pytest.raises(requests.exceptions.SSLError):
        get("https://feed.example/")
    assert seen == [("feed.example", ssl.CERT_REQUIRED)]


def test_the_next_address_is_tried_when_one_fails(monkeypatch, connected):
    _resolves(monkeypatch, (PUBLIC, "93.184.216.35"))
    with pytest.raises(requests.ConnectionError):
        get("http://feed.example/")
    assert connected == [PUBLIC, "93.184.216.35"]


def _unknown_host(monkeypatch):
    def unknown(*args, **kwargs):
        raise socket.gaierror("Name or service not known")

    monkeypatch.setattr(public_fetch.socket, "getaddrinfo", unknown)


def test_an_unknown_host_is_a_connection_error(monkeypatch, connected):
    _unknown_host(monkeypatch)
    with pytest.raises(requests.ConnectionError):
        get("http://nowhere.example/")
    assert connected == []


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://feed.example/x", "webcal://feed.example/x", "feed.example"])
def test_only_http_and_https(url, connected):
    for read in (get, public_fetch.check_url):
        with pytest.raises(public_fetch.Refused, match="Only http and https"):
            read(url)
    assert connected == []


@pytest.mark.parametrize("url", ["http://a..example/", "http://[abc/", "http://"])
def test_a_malformed_address_fails_as_one_of_the_two_kinds(url, connected):
    with pytest.raises((public_fetch.Refused, requests.RequestException)):
        get(url)
    assert connected == []


def test_a_redirect_to_a_malformed_address_too(server, server_is_public):
    for target in ("http://a..example/", "http://[abc/"):
        with pytest.raises((public_fetch.Refused, requests.RequestException)):
            get(f"{server}/to/{target}")


def test_sends_the_identity_and_headers_given(server, server_is_public):
    assert get(f"{server}/ua").text == AGENT
    assert get(f"{server}/ua", headers={"user-agent": "other"}).text == AGENT
    assert get(f"{server}/header/Accept", headers={"Accept": "text/calendar"}).text == "text/calendar"


def test_a_proxy_in_the_environment_is_ignored(server, server_is_public, monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://10.1.2.3:3128")  # used, it would be refused
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    assert get(f"{server}/ua").text == AGENT


def test_an_error_status_is_returned(server, server_is_public):
    assert get(f"{server}/missing").status_code == 404


def test_a_redirect_is_followed_and_its_target_checked(server, server_is_public):
    response = get(f"{server}/to/{server}/ua")
    assert (response.url, response.text) == (f"{server}/ua", AGENT)
    with pytest.raises(public_fetch.Refused, match="127.0.0.2 is not a public address"):
        get(f"{server}/to/{server.replace('127.0.0.1', '127.0.0.2')}/ua")
    with pytest.raises(requests.exceptions.InvalidSchema):
        get(f"{server}/to/file:///etc/passwd")


def test_a_redirects_body_is_capped_and_not_kept(server, server_is_public):
    response = get(f"{server}/moved/{server}/ua", max_bytes=100)
    assert [step.content for step in response.history] == [b""]
    with pytest.raises(public_fetch.TooLarge):
        get(f"{server}/moved/{server}/ua", max_bytes=99)


@pytest.mark.parametrize("path", ["big", "packed"])  # "packed": the cap counts what a compressed answer unpacks to
def test_a_large_answer_is_refused(server, server_is_public, path):
    assert len(get(f"{server}/{path}/1000", max_bytes=1000).content) == 1000
    with pytest.raises(public_fetch.TooLarge, match="^The answer is larger than 1000 bytes.$"):
        get(f"{server}/{path}/1001", max_bytes=1000)


def test_the_cap_is_named_in_megabytes(server, server_is_public):
    with pytest.raises(public_fetch.Refused, match="^The answer is larger than 1.5 MB.$"):
        get(f"{server}/big/2000000", max_bytes=3 * 512 * 1024)


def test_allow_private_admits_private_addresses(server):
    with pytest.raises(public_fetch.Refused):
        get(f"{server}/ua")
    assert get(f"{server}/ua", allow_private=True).text == AGENT
    public_fetch.check_url(f"{server}/ua", allow_private=True)


@pytest.mark.parametrize("path", ["trickle/headers", "trickle/body", "trickle/open"])
def test_a_server_that_trickles_is_given_up_on(server, server_is_public, path):
    for url in (f"{server}/{path}", f"{server}/to/{server}/{path}"):  # a redirect's time counts too
        started = time.monotonic()
        with pytest.raises(requests.Timeout, match=r"^127\.0\.0\.1 did not finish within 0\.5 s\.$"):
            get(url, deadline_s=0.5)
        assert time.monotonic() - started < 3


def test_nothing_is_opened_after_the_deadline(monkeypatch, connected):
    asked = _resolves(monkeypatch, (PUBLIC,))
    with pytest.raises(requests.Timeout):
        get("http://feed.example/", deadline_s=0)
    assert asked == connected == []


def test_a_fetch_in_time_is_left_alone(server, server_is_public):
    before = threading.active_count()
    assert get(f"{server}/to/{server}/ua", deadline_s=5).text == AGENT
    time.sleep(0.2)
    assert public_fetch._FETCH.get() is None and threading.active_count() <= before + 1


def test_urllib3_logs_nothing_about_a_fetch_made_here(server, server_is_public, caplog):
    caplog.set_level(logging.DEBUG)
    get(f"{server}/badheader/secret-token")
    assert "secret-token" not in caplog.text
    requests.get(f"{server}/badheader/own-request", timeout=5)
    assert "own-request" in caplog.text


@pytest.mark.parametrize("address", PRIVATE)
def test_check_url_refuses_a_private_address(monkeypatch, address):
    _resolves(monkeypatch, (PUBLIC, address))
    with pytest.raises(public_fetch.Refused, match="feed.example is not a public address"):
        public_fetch.check_url("https://feed.example/secret-token")


def test_check_url_passes_a_public_host(monkeypatch):
    asked = _resolves(monkeypatch, (PUBLIC,))
    assert public_fetch.check_url("HTTPS://Feed.Example:8443/x") is None
    assert asked == ["feed.example"]


@pytest.mark.parametrize("url", [
    "http://", "http://[abc/", "http://a..example/", "http://feed.example:99999/", "http://10.1.2.3\\@feed.example/",
])
def test_check_url_refuses_what_it_cannot_read(url):
    with pytest.raises(public_fetch.Refused):
        public_fetch.check_url(url)


@pytest.mark.parametrize(("url", "host"), [
    ("http://faß.example/", "xn--fa-hia.example"),
    ("http://first.example\\@second.example/", "first.example"),
])
def test_check_url_looks_up_the_host_a_browser_opens(monkeypatch, url, host):
    asked = _resolves(monkeypatch, (PUBLIC,))
    public_fetch.check_url(url)
    assert asked == [host]


@pytest.mark.parametrize("kwargs", [{"user_agent": "notes \u2014 1.0"}, {"user_agent": AGENT, "timeout_s": 0}])
def test_the_apps_own_mistake_is_not_put_down_to_the_address(connected, kwargs):
    with pytest.raises(ValueError) as caught:
        public_fetch.get("http://feed.example/", **kwargs)
    assert not isinstance(caught.value, public_fetch.Refused) and connected == []


def test_check_url_refuses_an_unknown_host(monkeypatch):
    _unknown_host(monkeypatch)
    with pytest.raises(public_fetch.Refused, match="^nowhere.example can't be found.$"):
        public_fetch.check_url("http://nowhere.example/secret-token")


@pytest.mark.parametrize(("typed", "link"), [
    (" Feed.Example/a ", "https://feed.example/a"),
    ("http://name:secret@FEED.example.com.:8080/a?b=1#c", "http://feed.example.com:8080/a?b=1#c"),
    ("feed.example/?next=https://other.example/", "https://feed.example/?next=https://other.example/"),
    ("HTTP://[2001:DB8::1]:0/", "http://[2001:db8::1]:0/"),
    ("localhost:8000", "https://localhost:8000"),
    ("feed.example\\a?b=c\\d", "https://feed.example/a?b=c\\d"),
    ("https:\\\\feed.example\\a", "https://feed.example/a"),
])
def test_typed_link_puts_a_link_in_one_form(typed, link):
    assert public_fetch.typed_link(typed).geturl() == link


@pytest.mark.parametrize(("typed", "message"), [
    ("", "Enter the link."), (None, "Enter the link."), ("ftp://feed.example/", "not a web address"),
    ("https://", "not a web address"), ("two words", "not a web address"), ("feed.example:port", "not a web address"),
    ("mailto:name@example.com", "not a web address"), ("tel:5551234567", "not a web address"),
    ("https:/feed.example/a", "not a web address"), ("http//feed.example/a", "not a web address"),
])
def test_typed_link_says_why_not(typed, message):
    with pytest.raises(ValueError, match=message):
        public_fetch.typed_link(typed)


def test_host_key():
    assert public_fetch.host_key("https://WWW.Feed.Example./a") == "feed.example"
    assert public_fetch.host_key("feed.example/a") == public_fetch.host_key("http://[abc/") == ""


def test_the_package_imports_without_the_extra():
    code = "import sys, htmx_foundation; assert not {'requests', 'urllib3'} & set(sys.modules)"
    subprocess.run([sys.executable, "-c", code], check=True)
