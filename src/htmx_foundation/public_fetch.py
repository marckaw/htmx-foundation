"""Reads an address a user typed or an app stored: only http and https, only public hosts.

Needs the `requests` extra: `pip install "htmx-foundation[requests]"`.

`get` checks where each socket is opened, so the connection goes to the very address that was checked (a second DNS
answer can't move it) and every redirect's new connection is checked too. Proxy and netrc settings in the environment
are ignored: a proxy would resolve the host itself. `REQUESTS_CA_BUNDLE` and `CURL_CA_BUNDLE` are ignored with them.

A fetch that isn't done after its deadline, redirects and body included, is given up on: the per-read timeout alone
lets a server that trickles hold the caller for good.

`get` opens its own session, so a test substitutes `public_fetch.get`, not `requests.get`.
"""

import contextvars
import ipaddress
import logging
import re
import socket
import threading
import time
from collections.abc import Mapping
from urllib.parse import SplitResult, urlsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.exceptions import ConnectTimeoutError, NameResolutionError, NewConnectionError
from urllib3.util import Timeout

__all__ = [
    "DEADLINE_S",
    "MAX_BODY_BYTES",
    "TIMEOUT_S",
    "Refused",
    "TooLarge",
    "check_url",
    "get",
    "host_key",
    "typed_link",
]

# Ceiling on any response, redirects included: a typed address may answer with anything.
MAX_BODY_BYTES = 20 * 1024 * 1024
# Ceiling on one connect and on each read.
TIMEOUT_S = 30
# Ceiling on one fetch as a whole. A 20 MB answer fits at 1.4 Mbit/s.
DEADLINE_S = 120
# IPv6 addresses that carry an IPv4 one a NAT64 gateway would connect to.
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
# The only IPv6 addresses given out as public ones. `ipaddress` calls others "global" too, some of which hold a
# private IPv4 one (::10.1.2.3).
_PUBLIC_V6 = ipaddress.ip_network("2000::/3")

_ONLY_HTTP = "Only http and https addresses can be read."
_MALFORMED = "That address can't be read: check its spelling."


class Refused(ValueError):
    """Why the address won't be read. The message is for the user and names the host at most: the rest of an address
    can be a secret."""


class TooLarge(Refused):
    """The answer is over the size cap."""


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    if ip.version == 6:
        if ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        elif ip in _NAT64:
            ip = ipaddress.ip_address(int(ip) & 0xFFFFFFFF)
        elif ip not in _PUBLIC_V6 or ip.sixtofour:  # 6to4 wraps an IPv4 one; some 3.12 releases call it global
            return False
    return ip.is_global and not ip.is_multicast


def _addresses(host: str, port: int, allow_private: bool) -> list[str]:
    """Every address `host` resolves to; `Refused` if one isn't public. `socket.gaierror` for an unknown host."""
    found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses = list(dict.fromkeys(info[4][0] for info in found))
    if not allow_private and not all(map(_is_public, addresses)):
        raise Refused(f"{host.rstrip('.')} is not a public address.")
    return addresses


class _Fetch:
    """One fetch: whether it may reach private addresses, and its time limit. At the limit a timer shuts the sockets
    the fetch opened, which ends a read or a write in progress; nothing new is opened after it."""

    def __init__(self, seconds: float, allow_private: bool):
        self.allow_private = allow_private
        self._end = time.monotonic() + seconds
        self._lock = threading.Lock()
        self._sockets: list[socket.socket] = []
        self._timer = threading.Timer(seconds, self._shut)
        self._timer.daemon = True

    def left(self) -> float:
        return self._end - time.monotonic()

    @property
    def passed(self) -> bool:
        return self.left() <= 0

    def add(self, sock: socket.socket) -> None:
        # A second handle on the connection: TLS takes the first one over, and its number with it.
        with self._lock:
            self._sockets.append(sock.dup())
        if self.passed:
            self._shut()

    def _shut(self) -> None:
        with self._lock:
            for sock in self._sockets:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass  # already closed by the other end

    def __enter__(self):
        self._token = _FETCH.set(self)
        self._timer.start()
        return self

    def __exit__(self, *exc):
        self._timer.cancel()
        _FETCH.reset(self._token)
        with self._lock:
            for sock in self._sockets:
                sock.close()
            self._sockets.clear()


# The fetch in progress on this thread, for the connections it opens.
_FETCH: contextvars.ContextVar[_Fetch | None] = contextvars.ContextVar("public_fetch", default=None)


def _outside_a_fetch(record: logging.LogRecord) -> bool:
    return _FETCH.get() is None


# urllib3 quotes the whole address in its warnings (a malformed header, say): none are logged for a fetch made here.
for _name in ("urllib3.connection", "urllib3.connectionpool"):
    logging.getLogger(_name).addFilter(_outside_a_fetch)


class _Checked:
    """A urllib3 connection that resolves, checks, then connects to what it checked.
    The host name stays on the request, so TLS still verifies the name."""

    def _new_conn(self):
        name = self._dns_host
        fetch = _FETCH.get()
        if fetch.passed:
            raise ConnectTimeoutError(self, "the fetch's deadline has passed")
        try:
            addresses = _addresses(name, self.port, fetch.allow_private)
        except socket.gaierror as exc:
            raise NameResolutionError(self.host, self, exc) from exc
        try:
            for address in addresses:
                self._dns_host = address
                try:
                    # Never 0, which would mean a non-blocking socket.
                    self.timeout = max(0.001, min(self.timeout, fetch.left()))
                    sock = super()._new_conn()
                    fetch.add(sock)
                    return sock
                except (ConnectTimeoutError, NewConnectionError):
                    if address == addresses[-1]:
                        raise
        finally:
            self._dns_host = name


class _Connection(_Checked, HTTPConnection):
    pass


class _TLSConnection(_Checked, HTTPSConnection):
    pass


class _Pool(HTTPConnectionPool):
    ConnectionCls = _Connection


class _TLSPool(HTTPSConnectionPool):
    ConnectionCls = _TLSConnection


class _Adapter(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {"http": _Pool, "https": _TLSPool}


def _size(count: int) -> str:
    return f"{count / (1024 * 1024):g} MB" if count >= 1024 * 1024 else f"{count} bytes"


def get(url: str, *, user_agent: str, headers: Mapping[str, str] | None = None, allow_private: bool = False,
        max_bytes: int = MAX_BODY_BYTES, timeout_s: float = TIMEOUT_S,
        deadline_s: float = DEADLINE_S) -> requests.Response:
    """GET an address, sent as `user_agent` with any other `headers`.

    The body is already read and unpacked (`max_bytes` counts it unpacked); `response.url` is where any redirects
    ended. A redirect's own body isn't kept. An error status is not raised. `allow_private=True` admits private
    addresses, for an operator who reads from their own network.

    Raises `Refused` (`TooLarge` for the cap), or a `requests.RequestException` whose message holds the address
    (`requests.Timeout` past `deadline_s`, whose message names the host only).
    """
    def read(response, **_):
        # A hook, so a redirect's body is capped too: requests reads it before following.
        body = bytearray()
        for chunk in response.iter_content(65536):
            body += chunk
            if len(body) > max_bytes:
                response.close()
                raise TooLarge(f"The answer is larger than {_size(max_bytes)}.")
        # requests holds every redirect's response until the last one is in.
        response._content = b"" if response.is_redirect else bytes(body)

    # The app's own mistakes fail here, as themselves: below, a ValueError is put down to the address.
    sent = {**(headers or {}), "User-Agent": user_agent}
    for value in sent.values():
        value.encode("latin-1")
    Timeout(connect=timeout_s, read=timeout_s)  # urllib3's own check of the number
    try:
        if urlsplit(url).scheme not in ("http", "https"):
            raise Refused(_ONLY_HTTP)
        with _Fetch(deadline_s, allow_private) as fetch, requests.Session() as session:
            session.trust_env = False
            session.mount("http://", _Adapter())
            session.mount("https://", _Adapter())
            try:
                return session.get(url, headers=sent, stream=True, timeout=timeout_s,
                                   hooks={"response": read})
            finally:
                # Also over a result: a connection shut mid-answer can read as a short, complete one.
                if fetch.passed:
                    raise requests.Timeout(f"{urlsplit(url).hostname} did not finish within {deadline_s:g} s.")
    except (Refused, requests.RequestException):
        raise
    except ValueError as exc:  # a malformed host, typed or in a redirect's target
        raise Refused(_MALFORMED) from exc


def check_url(url: str, *, allow_private: bool = False) -> None:
    """Raises `Refused` unless `url` is http or https and every address its host resolves to is public.

    For a request this module doesn't make, such as a browser's. That request resolves the name again, so a name that
    answers differently the second time gets past (DNS rebinding); `get` has no such gap.
    """
    try:
        if urlsplit(url).scheme not in ("http", "https"):
            raise Refused(_ONLY_HTTP)
        # The host as `get` and a browser take it, which `urlsplit` alone doesn't: a backslash ends it, and a
        # non-ASCII name is looked up encoded ("faß.de" is not "fass.de").
        parts = urlsplit(requests.Request("GET", url).prepare().url)
        try:
            _addresses(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80), allow_private)
        except socket.gaierror as exc:
            raise Refused(f"{parts.hostname} can't be found.") from exc
    except Refused:
        raise
    except ValueError as exc:
        raise Refused(_MALFORMED) from exc


def typed_link(text) -> SplitResult:
    """A web link as the user typed it, in one form: https when none is written, the host in lower case, no user
    name or password. ValueError, with a message for the user. It does not check that the host is public."""
    value = (text if isinstance(text, str) else "").strip()
    if not value:
        raise ValueError("Enter the link.")
    refusal = "That is not a web address. Open the page in your browser and copy its address."
    # As a browser reads it: a backslash before the query is a slash.
    value = re.sub(r"^[^?#]*", lambda before: before[0].replace("\\", "/"), value)
    # Only a scheme at the start counts: a link's query can hold another address.
    written = re.match(r"[a-z][a-z0-9+.-]*://", value, re.IGNORECASE)
    # "mailto:", "https:/" and the like; a colon before a digit starts a port.
    if not written and re.match(r"[a-z][a-z0-9+.-]*:(?!\d)", value, re.IGNORECASE):
        raise ValueError(refusal)
    try:
        parts = urlsplit(value if written else f"https://{value}")
        host, port = (parts.hostname or "").removesuffix("."), parts.port
    except ValueError:
        raise ValueError(refusal) from None
    if parts.scheme not in ("http", "https") or not host or any(c.isspace() for c in parts.netloc):
        raise ValueError(refusal)
    if not written and host in ("http", "https"):  # "http//..."
        raise ValueError(refusal)
    netloc = f"[{host}]" if ":" in host else host
    return parts._replace(netloc=netloc if port is None else f"{netloc}:{port}")


def host_key(url: str) -> str:
    """The site a link is on: its host in lower case, "www." or not. "" for a link with none."""
    try:
        return (urlsplit(url).hostname or "").removesuffix(".").removeprefix("www.")
    except ValueError:
        return ""
