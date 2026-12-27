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
