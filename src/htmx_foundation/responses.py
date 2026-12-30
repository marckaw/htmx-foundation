"""The answers an app gives a page that may have asked through htmx. Python only, on Starlette: each app's
`app/htmx.py` re-exports these."""
from __future__ import annotations

import json
from urllib.parse import urlsplit

from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

# Set to "1" by an app's session gate on its `/healthz` answer to a request without a login; saving.js reads it.
LOGGED_OUT_HEADER = "X-Logged-Out"


def is_htmx(request: Request) -> bool:
    headers = getattr(request, "headers", None)  # unit tests call handlers with a bare request object
    return headers is not None and headers.get("HX-Request") == "true"


def trigger_header(*events: str, notify: str | None = None, error: bool = False, undo: str | None = None) -> str:
    """HX-Trigger JSON: named events for dependent regions plus an optional toast."""
    payload: dict = {name: True for name in events}
    if notify:
        payload["notify"] = {"value": notify, **({"error": True} if error else {}), **({"undo": undo} if undo else {})}
    return json.dumps(payload)  # ASCII-escaped, so it is a valid header value


def action_response(request: Request, fallback_url: str, *events: str, notify: str | None = None,
                    error: bool = False, undo: str | None = None) -> Response:
    """htmx: 204 plus HX-Trigger (dependent regions refresh themselves);
    otherwise a 303 redirect to the page that shows the result."""
    if not is_htmx(request):
        return RedirectResponse(url=fallback_url, status_code=303)
    return Response(status_code=204,
                    headers={"HX-Trigger": trigger_header(*events, notify=notify, error=error, undo=undo)})


def redirect_response(request: Request, url: str) -> Response:
    """Go to `url` after an action, from an htmx form or a plain one."""
    if is_htmx(request):
        return Response(status_code=204, headers={"HX-Redirect": url})
    return RedirectResponse(url=url, status_code=303)


def rejected_response(message: str) -> Response:
    """An htmx refusal: X-UI-Partial makes it its own message (an error toast), not a generic failure."""
    return Response(status_code=400,
                    headers={"X-UI-Partial": "1", "HX-Trigger": trigger_header(notify=message, error=True)})


def safe_return_path(value: str, prefixes: tuple[str, ...], default: str) -> str:
    """`value` if it is a same-origin path under one of `prefixes` ("/" allows any), with its query and hash
    kept; else `default`."""
    if not value or not value.startswith("/") or value.startswith("//") or "\\" in value:
        return default
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        return default
    parts = urlsplit(value)
    if parts.scheme or parts.netloc:
        return default
    if any(prefix == "/" or parts.path == prefix or parts.path.startswith(prefix + "/") for prefix in prefixes):
        return value
    return default


def login_return_path(request: Request) -> str:
    """The `next` for the login page a request without a session is sent to. A read returns to itself, with its
    query. A write returns to the page its form was on, from the `Referer` if that is on this host, else to "/":
    the write's own address may take POST only."""
    if request.method in ("GET", "HEAD"):
        value = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    else:
        try:
            page = urlsplit(request.headers.get("Referer", ""))
        except ValueError:
            return "/"
        if page.netloc.lower() != request.headers.get("Host", "").lower():
            return "/"
        value = page.path + (f"?{page.query}" if page.query else "")
    return safe_return_path(value, ("/",), "/")


def logged_out_response(request: Request) -> Response:
    """The refusal to an htmx request with no valid session: it says so in a toast and swaps nothing. A 303 will
    not do: htmx follows it and reads the login page as a success."""
    read = request.method == "GET"
    lost = "" if read else ", so this wasn't saved"
    # The installed app has no tabs, so the browser is named too: it holds the same session.
    message = f"You're logged out{lost}. Log in from the browser or another tab, then try again."
    # X-UI-Partial keeps the generic failure message away, but also makes ui.js swap this empty body, which would
    # blank the target: HX-Reswap stops that. HX-Push-Url keeps a filter off the address.
    # A read answers 286, which htmx takes as "stop polling": on a 401 an `every 3s` status poll would repeat for
    # ever, bringing a dismissed toast back. `app:visible` still refreshes the panel after a login.
    return Response(status_code=286 if read else 401, headers={
        "X-UI-Partial": "1", "HX-Reswap": "none", "HX-Push-Url": "false",
        "HX-Trigger": trigger_header(notify=message, error=True)})
