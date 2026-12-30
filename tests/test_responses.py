"""responses.py: what an app answers a page that may have asked through htmx."""
import json
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from htmx_foundation import responses


def request(method="POST", htmx=False):
    headers = [(b"hx-request", b"true")] if htmx else []
    return Request({"type": "http", "method": method, "path": "/x", "headers": headers, "query_string": b""})


def test_is_htmx_reads_the_header_and_takes_a_bare_object():
    assert responses.is_htmx(request(htmx=True))
    assert not responses.is_htmx(request())
    assert not responses.is_htmx(SimpleNamespace())


def test_trigger_header():
    assert json.loads(responses.trigger_header("a", "b")) == {"a": True, "b": True}
    assert json.loads(responses.trigger_header(notify="Saved café", error=True, undo="/u")) == {
        "notify": {"value": "Saved café", "error": True, "undo": "/u"}}
    assert responses.trigger_header(notify="café").isascii()


def test_action_response():
    plain = responses.action_response(request(), "/list", "changed", notify="Saved", undo="/u")
    assert plain.status_code == 303 and plain.headers["location"] == "/list"
    answer = responses.action_response(request(htmx=True), "/list", "changed", notify="No", error=True, undo="/u")
    assert answer.status_code == 204
    assert json.loads(answer.headers["HX-Trigger"]) == {
        "changed": True, "notify": {"value": "No", "error": True, "undo": "/u"}}


def test_redirect_and_rejected_responses():
    assert responses.redirect_response(request(), "/a").headers["location"] == "/a"
    assert responses.redirect_response(request(htmx=True), "/a").headers["HX-Redirect"] == "/a"
    refused = responses.rejected_response("No such item.")
    assert refused.status_code == 400 and refused.headers["X-UI-Partial"] == "1"
    assert json.loads(refused.headers["HX-Trigger"])["notify"] == {"value": "No such item.", "error": True}


@pytest.mark.parametrize("value", ["/items", "/items/4?q=a&b=1#top", "/items?next=//x"])
def test_safe_return_path_keeps_a_path_under_a_prefix(value):
    assert responses.safe_return_path(value, ("/items",), "/") == value
    assert responses.safe_return_path(value, ("/",), "/home") == value


@pytest.mark.parametrize("value", [
    "", "items", "//host", "/\\host", "/items\\x", "/items\r\nX: 1", "/items\x7f", "https://host/items", "/\t/host",
])
def test_safe_return_path_refuses_what_could_leave_the_site(value):
    assert responses.safe_return_path(value, ("/",), "/home") == "/home"


def test_safe_return_path_refuses_a_path_outside_the_prefixes():
    assert responses.safe_return_path("/itemsx", ("/items",), "/") == "/"
    assert responses.safe_return_path("/admin", ("/items",), "/") == "/"


@pytest.mark.parametrize("method, status, lost", [("POST", 401, True), ("DELETE", 401, True), ("GET", 286, False)])
def test_logged_out_response(method, status, lost):
    answer = responses.logged_out_response(request(method, htmx=True))
    assert answer.status_code == status and answer.body == b""
    assert answer.headers["HX-Reswap"] == "none" and answer.headers["HX-Push-Url"] == "false"
    assert answer.headers["X-UI-Partial"] == "1"
    toast = json.loads(answer.headers["HX-Trigger"])["notify"]
    assert toast["error"] is True and ("so this wasn't saved" in toast["value"]) == lost


def sent(method, target="/x", referer=None, host="app.example:8443"):
    path, _, query = target.partition("?")
    headers = [(b"host", host.encode())] + ([(b"referer", referer.encode())] if referer else [])
    return Request({"type": "http", "method": method, "path": path, "headers": headers, "query_string": query.encode()})


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_login_return_path_of_a_read_is_its_own_address(method):
    asked = sent(method, "/list?month=2&x=a%20b", referer="https://app.example:8443/other")
    assert responses.login_return_path(asked) == "/list?month=2&x=a%20b"
    assert responses.login_return_path(sent(method, "//evil.example")) == "/"


@pytest.mark.parametrize("referer, path", [
    ("https://app.example:8443/list?month=2&x=a%20b#add", "/list?month=2&x=a%20b"),
    ("https://APP.example:8443/list", "/list"),
    ("https://app.example:8443/", "/"),
])
def test_login_return_path_of_a_write_is_the_page_its_form_was_on(referer, path):
    assert responses.login_return_path(sent("POST", "/list/add?q=1", referer=referer)) == path


@pytest.mark.parametrize("referer", [
    None, "https://other.example:8443/list", "https://app.example/list", "https://app.example:9/list",
    "https://app.example:8443//evil.example", "https://app.example:8443", "/list", "http://[",
])
def test_login_return_path_of_a_write_from_nowhere_on_this_site_is_the_home_page(referer):
    assert responses.login_return_path(sent("POST", "/list/add", referer=referer)) == "/"
