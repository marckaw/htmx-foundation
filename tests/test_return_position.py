"""Leaving a page by a plain link or form and coming back keeps what the user tapped where it was.

Run with `uv run pytest -q -m browser` (after `playwright install chromium`).
A small multi-page site is served in memory: a long list, an edit page, and POST
routes that answer 303 like the apps' Post/Redirect/Get handlers.
"""
import mimetypes
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import sync_playwright

from htmx_foundation.testing.jump_check import sweep
from test_foundation import HTMX, PALETTE, UI

pytestmark = pytest.mark.browser

START_MARKER = ('<script>document.addEventListener("DOMContentLoaded", () =>'
                ' document.getElementById("marker")?.scrollIntoView({block: "center"}));</script>')


def shell(body, tail=''):
    return (f'<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<style>{PALETTE}</style><link rel="stylesheet" href="/static/css/foundation.css">'
            f'<script src="/static/htmx.min.js"></script><script src="/static/js/ui.js" defer></script></head><body>'
            f'<header class="topbar"><nav><a id="nav-list" href="/list">List</a> <a id="nav-other" href="/other">Other</a></nav></header>'
            f'<main>{body}</main>{tail}</body></html>')


def list_page(rows=range(40), marker=False, panel=False, header=''):
    items = []
    for n in rows:
        extra = ''
        if panel and n == 20:
            extra = ('<details id="panel-20"><summary>More</summary><div style="height:120px">Panel</div>'
                     '<a id="panel-edit-20" href="/edit/20">Edit inside</a></details>')
        items.append(f'<article class="card" id="row-{n}" style="min-height:90px"><span>Row {n}</span> '
                     f'<a id="edit-{n}" href="/edit/{n}">Edit</a>'
                     f'<form method="post" action="/save/{n}"><button id="save-{n}">Save</button></form>'
                     f'<form method="post" action="/delete/{n}"><button id="delete-{n}">Delete</button></form>{extra}</article>')
        if marker and n == 30:
            items.append('<div id="marker">Today</div>')
    return shell(f'{header}<div id="list">{"".join(items)}</div>', START_MARKER if marker else '')


def edit_page(n, cancel):
    return shell(f'<h1>Edit row {n}</h1><form method="post" action="/save/{n}"><button id="edit-save">Save</button>'
                 f'<a id="cancel" class="button secondary" href="{cancel}">Cancel</a></form>')


class Site:
    """A local HTTP server: `list_page` at /list (rows minus deleted ones), edit pages, and POST
    routes that answer 303 like the apps' Post/Redirect/Get handlers."""

    def __init__(self, browser, marker=False, panel=False, cancel='/list#row-{n}', redirect='/list?saved=1', extra=''):
        site = self
        self.deleted = set()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send(self, body, content_type='text/html', status=200, headers=()):
                data = body if isinstance(body, bytes) else body.encode()
                self.send_response(status)
                self.send_header('Content-Type', content_type)
                self.send_header('Content-Length', str(len(data)))
                self.send_header('Cache-Control', 'no-store')
                for name, value in headers:
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                self.rfile.read(int(self.headers.get('Content-Length') or 0))
                if self.path.startswith('/delete/'):
                    site.deleted.add(int(self.path.rsplit('/', 1)[1]))
                self.send(b'', status=303, headers=[('Location', redirect)])

            def do_GET(self):
                path = urlsplit(self.path).path
                if path == '/static/htmx.min.js':
                    return self.send(HTMX.read_bytes(), 'text/javascript')
                if path.startswith('/static/'):
                    asset = UI / path.lstrip('/')
                    return self.send(asset.read_bytes(), mimetypes.guess_type(asset.name)[0])
                if path.startswith('/edit/'):
                    n = int(path.rsplit('/', 1)[1])
                    return self.send(edit_page(n, cancel.format(n=n)))
                if path == '/list':
                    return self.send(list_page([n for n in range(40) if n not in site.deleted], marker, panel, extra))
                if path == '/fragment':
                    return self.send('<div id="region" style="height:300px">Loaded</div>')
                return self.send(shell('<h1>Other</h1><a id="to-list" href="/list">Back to the list</a>'))

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.origin = f'http://127.0.0.1:{self.server.server_port}'
        self.page = browser.new_page(viewport={'width': 375, 'height': 700})
        self.page.goto(f'{self.origin}/list')

    def close(self):
        self.page.close()
        self.server.shutdown()

    def top(self, ident):
        return self.page.evaluate(f"document.getElementById('{ident}').getBoundingClientRect().top")

    def scroll_to(self, ident, top=400):
        self.page.evaluate(f"window.scrollBy(0, document.getElementById('{ident}').getBoundingClientRect().top - {top})")
        assert abs(self.top(ident) - top) <= 1

    def follow(self, selector):
        with self.page.expect_navigation():
            self.page.click(selector)
        self.page.wait_for_load_state('load')


@pytest.fixture(scope='module')
def browser():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        yield browser
        browser.close()


@pytest.fixture
def site(browser):
    made = []

    def make(**options):
        made.append(Site(browser, **options))
        return made[-1]
    yield make
    for each in made:
        each.close()


@pytest.mark.parametrize('cancel', ['/list#row-{n}', '/list'])
def test_edit_then_cancel_puts_the_row_back_where_it_was(site, cancel):
    s = site(cancel=cancel)
    s.scroll_to('row-20')
    s.follow('#edit-20')
    s.follow('#cancel')
    assert abs(s.top('row-20') - 400) <= 2


def test_edit_then_save_puts_the_row_back_where_it_was(site):
    s = site()
    s.scroll_to('row-20')
    s.follow('#edit-20')
    s.follow('#edit-save')
    assert s.page.url.endswith('/list?saved=1')
    assert abs(s.top('row-20') - 400) <= 2


def test_a_form_that_redirects_to_its_own_page_keeps_the_row_still(site):
    s = site()
    s.scroll_to('row-25', 300)
    s.follow('#save-25')
    assert abs(s.top('row-25') - 300) <= 2


def test_deleting_a_row_by_a_plain_form_keeps_the_rows_above_still(site):
    s = site()
    s.scroll_to('row-25', 300)
    above = s.top('row-24')
    s.follow('#delete-25')
    assert s.page.locator('#row-25').count() == 0
    assert abs(s.top('row-24') - above) <= 2


def test_an_app_start_marker_yields_to_the_return_position(site):
    s = site(marker=True)
    assert abs(s.top('marker') - 350) < 80  # a fresh load centres the marker
    s.scroll_to('row-5', 200)
    s.follow('#edit-5')
    s.follow('#cancel')
    assert abs(s.top('row-5') - 200) <= 2


def test_the_panel_the_control_was_in_reopens(site):
    s = site(panel=True)
    s.page.click('#panel-20 summary')
    s.scroll_to('panel-edit-20', 450)
    s.follow('#panel-edit-20')
    s.follow('#cancel')
    assert s.page.evaluate("document.getElementById('panel-20').open")
    assert abs(s.top('panel-edit-20') - 450) <= 2


def test_a_nav_link_opens_the_page_fresh(site):
    s = site()
    s.scroll_to('row-20')
    s.follow('#edit-20')
    s.follow('#nav-list')
    assert s.page.evaluate('scrollY') == 0


def test_a_plain_link_back_from_another_page_returns(site):
    s = site()
    s.scroll_to('row-12', 250)
    s.page.evaluate("document.getElementById('row-12').insertAdjacentHTML('beforeend', '<a id=\"away\" href=\"/other\">Other</a>')")
    s.follow('#away')
    s.follow('#to-list')
    assert abs(s.top('row-12') - 250) <= 2


def test_back_keeps_the_browsers_position_and_spends_the_saved_one(site):
    s = site()
    s.scroll_to('row-20')
    s.follow('#edit-20')
    s.page.go_back()
    s.page.wait_for_load_state('load')
    assert abs(s.top('row-20') - 400) <= 2
    s.scroll_to('row-3', 300)
    s.follow('#nav-other')
    s.follow('#to-list')  # the Back arrival spent the edit trip's position; nav departure saved none
    assert s.page.evaluate('scrollY') == 0


def test_a_hash_landing_without_a_saved_position_clears_the_sticky_topbar(site):
    s = site()
    s.page.goto(f'{s.origin}/list#row-20')
    s.page.wait_for_load_state('load')
    bar = s.page.evaluate("document.querySelector('.topbar').getBoundingClientRect().bottom")
    assert s.top('row-20') >= bar


def test_the_jump_sweep_passes_a_page_that_keeps_still(site):
    s = site(panel=True)
    assert sweep(s.page, f'{s.origin}/list') == []


def test_the_jump_sweep_reports_a_control_that_scrolls_the_page(site):
    jumpy = ('<div id="region">Region</div><button id="load" hx-get="/fragment" hx-target="#region" '
             'hx-swap="outerHTML show:window:top">Load</button>')
    s = site(extra=jumpy)
    problems = sweep(s.page, f'{s.origin}/list')
    assert len(problems) == 1 and '#load' in problems[0], problems
