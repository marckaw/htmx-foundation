"""Behaviour tests for the packaged CSS, JavaScript and components, in real Chromium.

Run with `uv run pytest -q -m browser` (after `playwright install chromium`).
Pages are served in memory with a minimal palette; htmx is the copy in this folder.
"""
import json
import mimetypes
from pathlib import Path
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader
from playwright.sync_api import expect, sync_playwright
import pytest

import htmx_foundation
from htmx_foundation.testing.layout_lint import assert_clean, lint

pytestmark = pytest.mark.browser

UI = Path(htmx_foundation.__file__).resolve().parent  # holds static/ and templates/
HTMX = Path(__file__).resolve().parent / 'htmx.min.js'
PALETTE = ':root{--bg:#fff;--surface:#fff;--text:#111;--muted:#666;--border:#ccc;--accent:#1a7f37;--accent-text:#fff;--danger:#b3261e;--warning:#9a5b00;--success:#1a7f37}'
WIDTHS = [320, 375, 768, 1024, 1280]
env = Environment(loader=FileSystemLoader(UI / 'templates'), autoescape=True)


@pytest.fixture(scope='module')
def browser():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        yield browser
        browser.close()


def page_for(browser, body, width=375, touch=False, routes=None):
    html = (f'<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<style>{PALETTE}</style><link rel="stylesheet" href="/static/css/foundation.css">'
            f'<script src="/static/htmx.min.js"></script>'
            f'<script src="/static/js/ui.js" defer></script><script src="/static/js/combobox.js" defer></script>'
            f'<script src="/static/js/carousel.js" defer></script>'
            f'</head><body><main>{body}</main></body></html>')
    page = browser.new_page(viewport={'width': width, 'height': 700}, has_touch=touch)
    page.calls = []  # (method, path) of every request that reached the fixture origin

    def serve(route):
        request = route.request
        path = urlsplit(request.url).path
        if not path.startswith('/static/'):
            page.calls.append((request.method, path))
        if routes and path in routes:
            return route.fulfill(**routes[path])
        if path == '/static/htmx.min.js':
            return route.fulfill(content_type='text/javascript', body=HTMX.read_bytes())
        if path.startswith('/static/'):
            asset = UI / path.lstrip('/')
            if asset.is_file():
                return route.fulfill(content_type=mimetypes.guess_type(asset.name)[0], body=asset.read_bytes())
        return route.fulfill(content_type='text/html', body=html)

    page.route('https://ui.test/**', serve)
    page.goto('https://ui.test/')
    return page


def render(template, source):
    return env.from_string('{% from "ui/components.html" import ' + template + ' %}' + source).render()


DISCLOSURES = '''
<details id="bare"><summary>Bare</summary><p>Content</p></details>
<details class="disclosure" id="boxed"><summary>Boxed</summary><div class="disclosure-panel"><p>Content</p></div></details>
<details class="disclosure disclosure--flat" id="flat"><summary>Flat</summary><div class="disclosure-panel"><p>Content</p></div></details>
<details class="disclosure disclosure--section" id="section"><summary>Section</summary><div class="disclosure-panel"><p>Content</p></div></details>
<details class="settings-section" id="settings"><summary><h2>Settings</h2></summary><div class="settings-section-content"><p>Content</p></div></details>
'''


@pytest.mark.parametrize('width', WIDTHS)
@pytest.mark.parametrize('touch', [False, True])
def test_every_summary_is_centred_with_a_hidden_native_marker(browser, width, touch):
    page = page_for(browser, DISCLOSURES, width, touch)
    try:
        for ident in ['bare', 'boxed', 'flat', 'section', 'settings']:
            page.evaluate(f"document.getElementById('{ident}').open = true")
            metrics = page.evaluate('''(id) => {
                const summary = document.querySelector(`#${id} > summary`);
                const box = summary.getBoundingClientRect();
                const label = document.createRange();
                label.selectNodeContents(summary.querySelector('h2') || summary);
                const text = label.getBoundingClientRect();
                return {
                  offset: Math.abs((box.top + box.bottom) / 2 - (text.top + text.bottom) / 2),
                  marker: getComputedStyle(summary).listStyleType,
                  height: box.height,
                  hit: Math.max(box.height, parseFloat(getComputedStyle(summary, '::before').height) || 0),
                };
            }''', ident)
            assert metrics['offset'] <= 2, (ident, metrics)
            assert metrics['marker'] == 'none', (ident, metrics)
            coarse = width <= 600 or touch
            # Visible box: 36px compact / 40px standard on touch (32px / 40px on desktop);
            # the 44px touch target is an invisible ::before hit area.
            assert metrics['height'] >= (36 if coarse else 32), (ident, metrics)
            assert metrics['hit'] >= (44 if coarse else 32), (ident, metrics)
    finally:
        page.close()


@pytest.mark.parametrize('width, limit', [(375, 18), (1280, 12)])
def test_flat_disclosure_leaves_a_small_gap_under_the_label(browser, width, limit):
    page = page_for(browser, DISCLOSURES, width)
    try:
        page.evaluate("document.getElementById('flat').open = true")
        gap = page.evaluate('''() => {
            const summary = document.querySelector('#flat > summary');
            const label = document.createRange();
            label.selectNodeContents(summary);
            const content = document.querySelector('#flat p').getBoundingClientRect();
            return content.top - label.getBoundingClientRect().bottom;
        }''')
        # Half of a 44px (mobile) / 32px (desktop) target plus 4px of panel padding.
        # The regression was ~19px of dead summary height plus a 14px paragraph margin.
        assert gap <= limit, gap
    finally:
        page.close()


def test_chevron_rotates_when_open(browser):
    page = page_for(browser, DISCLOSURES)
    try:
        read = '''(id) => getComputedStyle(document.querySelector(`#${id} > summary`), '::after').transform'''
        for ident in ['bare', 'boxed', 'flat', 'section', 'settings']:
            closed = page.evaluate(read, ident)
            page.evaluate(f"document.getElementById('{ident}').open = true")
            page.wait_for_function(f"(closed) => ({read})('{ident}') !== closed", arg=closed)
    finally:
        page.close()


def test_table_wrap_scrolls_instead_of_clipping(browser):
    cells = ''.join(f'<td>Column {i}</td>' for i in range(14))
    page = page_for(browser, f'<div class="table-wrap" id="wrap"><table><tr>{cells}</tr></table></div>', 320)
    try:
        info = page.evaluate('''() => {
            const wrap = document.getElementById('wrap');
            wrap.scrollLeft = 200;
            return {scrolls: wrap.scrollWidth > wrap.clientWidth, left: wrap.scrollLeft,
                    page: document.documentElement.scrollWidth};
        }''')
        assert info['scrolls'] and info['left'] > 0 and info['page'] <= 320, info
    finally:
        page.close()


@pytest.mark.parametrize('width', [320, 1280])
def test_dropdown_stays_in_viewport_and_closes(browser, width):
    body = ('<div style="display:flex;justify-content:space-between"><span>x</span>'
            '<details class="dropdown" id="one"><summary class="button secondary compact">One</summary>'
            '<div class="dropdown-panel"><button type="button">Alpha</button><button type="button">A much longer menu entry</button></div></details></div>'
            '<details class="dropdown" id="two"><summary class="button secondary compact">Two</summary>'
            '<div class="dropdown-panel"><button type="button">Beta</button></div></details>')
    page = page_for(browser, body, width)
    try:
        page.click('#one > summary')
        page.wait_for_function("document.querySelector('#one > .dropdown-panel').style.position === 'fixed'")
        box = page.locator('#one > .dropdown-panel').bounding_box()
        assert box['x'] >= 0 and box['x'] + box['width'] <= width and box['y'] >= 0, box
        page.click('#one .dropdown-panel button >> nth=0')  # choosing an item closes its menu
        expect(page.locator('#one')).not_to_have_attribute('open', '')
        page.click('#two > summary')
        page.keyboard.press('Escape')
        expect(page.locator('#two')).not_to_have_attribute('open', '')
    finally:
        page.close()


def test_combobox_keyboard_selection_and_aria(browser):
    body = ('<label for="payee">Payee</label>'
            '<input id="payee" name="payee" data-combobox list="payees">'
            '<datalist id="payees"><option value="Bakery"><option value="Bank"><option value="Costco" label="warehouse"></datalist>')
    page = page_for(browser, body)
    try:
        page.evaluate("window.picked = []; document.addEventListener('combobox:select', e => picked.push(e.detail.value))")
        page.focus('#payee')
        page.keyboard.type('ba')
        expect(page.locator('#payee')).to_have_attribute('aria-expanded', 'true')
        assert page.locator('[role=option]').count() == 2
        page.keyboard.press('ArrowDown')
        page.keyboard.press('ArrowDown')
        expect(page.locator('[role=option][aria-selected=true]')).to_have_text('Bank')
        active = page.get_attribute('#payee', 'aria-activedescendant')
        assert page.get_attribute('[role=option][aria-selected=true]', 'id') == active
        page.keyboard.press('Enter')
        expect(page.locator('#payee')).to_have_value('Bank')
        expect(page.locator('#payee')).to_have_attribute('aria-expanded', 'false')
        assert page.evaluate('picked') == ['Bank']
        page.fill('#payee', '')
        page.keyboard.type('war')
        expect(page.locator('[role=option]')).to_have_count(1)  # label text also matches
        page.keyboard.press('Escape')
        expect(page.locator('#payee')).to_have_attribute('aria-expanded', 'false')
    finally:
        page.close()


def test_combobox_browse_lists_every_option(browser):
    names = [f'Label {n:02d}' for n in range(1, 13)]  # more than the type-ahead cap of 8
    body = ('<div class="form-field"><label for="l">Label</label>'
            + env.from_string('{% from "ui/components.html" import combobox_input %}'
                              '{{ combobox_input("label", "Label 10", names, id="l", browse=true) }}').render(names=names)
            + '</div><p id="away" tabindex="-1">elsewhere</p>')
    page = page_for(browser, body)
    try:
        page.focus('#l')  # focus opens the whole list with the current value highlighted
        expect(page.locator('[role=option]')).to_have_count(12)
        expect(page.locator('[role=option][aria-selected=true]')).to_have_text('Label 10')
        page.keyboard.press('ArrowDown')
        expect(page.locator('[role=option][aria-selected=true]')).to_have_text('Label 11')
        page.keyboard.press('Escape')
        expect(page.locator('#l')).to_have_attribute('aria-expanded', 'false')
        page.click('.combobox-toggle')  # toggle reopens without leaving the field
        expect(page.locator('[role=option]')).to_have_count(12)
        page.click('.combobox-toggle')
        expect(page.locator('#l')).to_have_attribute('aria-expanded', 'false')
        page.fill('#l', '')
        page.keyboard.type('1')  # typing narrows, uncapped: 01, 10, 11, 12
        expect(page.locator('[role=option]')).to_have_count(4)
        page.focus('#away')
        page.click('.combobox-toggle')  # from outside the field: focuses it and opens the list
        expect(page.locator('#l')).to_be_focused()
        expect(page.locator('#l')).to_have_attribute('aria-expanded', 'true')
        page.click('[role=option] >> text=Label 03')
        expect(page.locator('#l')).to_have_value('Label 03')
        assert_clean(page)
    finally:
        page.close()


def test_combobox_touch_scrolls_the_list_and_a_tap_chooses(browser):
    names = [f'Label {n:02d}' for n in range(1, 31)]
    body = (env.from_string('{% from "ui/components.html" import combobox_input %}'
                            '{{ combobox_input("label", "Label 01", names, id="l", browse=true) }}').render(names=names))
    page = page_for(browser, body, touch=True)
    try:
        page.focus('#l')
        expect(page.locator('[role=option]')).to_have_count(30)
        # A touch pointerdown (the start of a scroll) must not choose the option under the finger.
        page.dispatch_event('[role=option] >> text=Label 05', 'pointerdown', {'pointerType': 'touch', 'bubbles': True})
        expect(page.locator('#l')).to_have_value('Label 01')
        expect(page.locator('#l')).to_have_attribute('aria-expanded', 'true')
        list_box = page.locator('.combobox-list')
        list_box.evaluate('el => { el.scrollTop = el.scrollHeight; }')
        assert list_box.evaluate('el => el.scrollTop') > 0  # the list scrolls; 30 options overflow 16rem
        page.locator('[role=option] >> text=Label 30').tap()
        expect(page.locator('#l')).to_have_value('Label 30')
        expect(page.locator('#l')).to_have_attribute('aria-expanded', 'false')
    finally:
        page.close()


@pytest.mark.parametrize('move_before', [True, False], ids=['moveBefore', 'refocus'])
def test_combobox_first_focus_keeps_the_field_focused(browser, move_before):
    # enhance() runs on the first focus; moving a focused input into a new wrapper blurs it.
    body = (env.from_string('{% from "ui/components.html" import combobox_input %}'
                            '{{ combobox_input("payee", "", ["Bakery", "Bank"], id="macro") }}').render()
            + '<input id="hand" data-combobox list="names"><input id="filled" data-combobox value="old text">'
              '<datalist id="names"><option value="Bakery"><option value="Bank"></datalist>')
    page = page_for(browser, body, touch=True)
    try:
        if not move_before:  # Safari has no moveBefore
            page.evaluate('delete Element.prototype.moveBefore')
        page.evaluate("window.blurred = []; document.addEventListener('focusout', e => blurred.push(e.target.id))")
        for field in ('#macro', '#hand'):
            page.locator(field).tap()
            expect(page.locator(field)).to_be_focused()
            page.keyboard.type('ban')  # not fill(), which sets the value whether or not focus stayed
            expect(page.locator(field)).to_have_value('ban')
            expect(page.locator(f'{field} ~ .combobox-list [role=option]')).to_have_count(1)
            page.keyboard.press('Escape')  # the open list would cover the next field
        page.keyboard.press('Tab')  # Tab selects the whole value; typing must still replace it
        page.keyboard.type('new')
        expect(page.locator('#filled')).to_have_value('new')
        assert page.locator('.combobox-list').count() == 3
        if move_before:
            assert page.evaluate('blurred') == ['macro', 'hand']  # only the real departures
    finally:
        page.close()


def test_combobox_loads_json_suggestions(browser):
    body = '<input id="q" data-combobox data-suggest-url="/suggest">'
    routes = {'/suggest': {'content_type': 'application/json',
                           'body': json.dumps([{'value': 'Milk', 'meta': 'dairy'}, {'value': 'Millet'}])}}
    page = page_for(browser, body, routes=routes)
    try:
        page.focus('#q')
        page.keyboard.type('mil')
        expect(page.locator('[role=option]')).to_have_count(2)
        page.keyboard.press('ArrowUp')  # wraps to the last option
        page.keyboard.press('Enter')
        expect(page.locator('#q')).to_have_value('Millet')
    finally:
        page.close()


def test_history_never_restores_a_snapshot(browser):
    page = page_for(browser, '')
    try:
        assert page.evaluate('htmx.config.historyCacheSize') == 0
        assert page.evaluate('htmx.config.refreshOnHistoryMiss') is True
    finally:
        page.close()


BUTTON = '<button id="go" hx-post="/act" hx-target="#out">Go</button><div id="out">original</div>'


def test_error_partial_swaps_only_when_the_server_opts_in(browser):
    page = page_for(browser, BUTTON, routes={'/act': {
        'status': 409, 'content_type': 'text/html', 'body': '<p>Already running</p>',
        'headers': {'X-UI-Partial': '1'}}})
    try:
        page.click('#go')
        expect(page.locator('#out')).to_have_text('Already running')
        expect(page.locator('#request-feedback')).to_have_count(0)
    finally:
        page.close()
    page = page_for(browser, BUTTON + '<p id="request-feedback" class="notice" hidden></p>', routes={'/act': {
        'status': 400, 'content_type': 'application/json', 'body': '{"detail":"nope"}'}})
    try:
        page.click('#go')
        expect(page.locator('#request-feedback')).to_contain_text('Could not complete')
        expect(page.locator('#out')).to_have_text('original')
    finally:
        page.close()


def test_toast_is_lifted_above_the_on_screen_keyboard(browser):
    page = page_for(browser, '<h1>Title</h1>')
    try:
        def gap():  # from the toast region's foot to the foot of the 700px viewport
            return 700 - page.locator('#request-feedback').bounding_box()['y'] - page.locator('#request-feedback').bounding_box()['height']

        def keyboard(height):  # headless has no keyboard: shrink the visual viewport as one would
            page.evaluate('''h => {
                Object.defineProperty(visualViewport, 'height', { get: () => innerHeight - h, configurable: true });
                visualViewport.dispatchEvent(new Event('resize'));
            }''', height)

        page.evaluate("ui.notify('Could not save', {error: true})")
        resting = gap()
        keyboard(300)
        assert gap() == resting + 300
        keyboard(0)
        assert gap() == resting
        keyboard(300)  # a toast raised while the keyboard is already up, over an app's own offset
        page.evaluate("document.body.style.setProperty('--toast-offset', '48px')")
        page.evaluate("ui.dismiss(document.querySelector('.toast')); ui.notify('Again', {error: true})")
        assert gap() == resting + 300  # the keyboard covers what the offset clears: not 348
    finally:
        page.close()


def test_feedback_clears_after_a_later_success_and_notify_fades(browser):
    ok = {'status': 200, 'content_type': 'text/html', 'body': 'done', 'headers': {'HX-Trigger': json.dumps({'notify': 'Saved'})}}
    page = page_for(browser, BUTTON, routes={'/act': ok})
    try:
        page.evaluate("ui.notify('old failure', {error: true})")
        expect(page.locator('#request-feedback .toast--error')).to_have_count(1)
        page.click('#go')
        expect(page.locator('#request-feedback')).to_have_text('Saved')  # the later success cleared the error
        expect(page.locator('#request-feedback .toast--error')).to_have_count(0)
        page.wait_for_function("document.getElementById('request-feedback').hidden", timeout=6000)  # confirmations fade
    finally:
        page.close()


def test_toast_is_fixed_never_shifts_the_page_and_errors_can_be_dismissed(browser):
    body = '<h1>Title</h1><button id="go" hx-post="/act" hx-swap="none">Go</button><p id="below">Below the button</p>'
    ok = {'status': 200, 'content_type': 'text/html', 'body': '', 'headers': {'HX-Trigger': json.dumps({'notify': 'Saved'})}}
    page = page_for(browser, body, routes={'/act': ok})
    try:
        before = page.evaluate("document.getElementById('below').getBoundingClientRect().top")
        page.click('#go')
        expect(page.locator('#request-feedback .toast')).to_have_count(1)
        assert page.evaluate("document.getElementById('below').getBoundingClientRect().top") == before
        region = page.locator('#request-feedback')
        assert region.evaluate('el => getComputedStyle(el).position') == 'fixed'
        box = region.bounding_box()
        assert 0 <= box['x'] and box['x'] + box['width'] <= 375 and box['y'] + box['height'] <= 700
        page.evaluate("ui.notify('Could not save', {error: true})")
        page.evaluate("ui.notify('Could not save', {error: true})")  # identical errors collapse
        expect(page.locator('#request-feedback .toast--error')).to_have_count(1)
        assert page.evaluate("document.getElementById('below').getBoundingClientRect().top") == before
        page.wait_for_timeout(4300)
        expect(page.locator('#request-feedback .toast--error')).to_have_count(1)  # errors persist
        page.get_by_role('button', name='Dismiss').click()
        expect(page.locator('#request-feedback')).to_be_hidden()
    finally:
        page.close()


def test_toast_undo_posts_the_given_path_and_closes(browser):
    body = '<button id="go" hx-post="/act" hx-swap="none">Go</button>'
    routes = {'/act': {'status': 200, 'content_type': 'text/html', 'body': '',
                       'headers': {'HX-Trigger': json.dumps({'notify': {'value': 'Approved', 'undo': '/undo/7'}})}},
              '/undo/7': {'status': 200, 'content_type': 'text/html', 'body': ''}}
    page = page_for(browser, body, routes=routes)
    try:
        page.click('#go')
        expect(page.locator('#request-feedback')).to_contain_text('Approved')
        page.get_by_role('button', name='Undo').click()
        expect(page.locator('#request-feedback')).to_be_hidden()
        assert ('POST', '/undo/7') in page.calls
    finally:
        page.close()


def test_swaps_keep_open_details_open_by_id(browser):
    def region(marker):
        return (f'<div id="region" data-v="{marker}" hx-get="/region" hx-target="this" hx-swap="outerHTML" hx-trigger="refresh">'
                '<details id="kept"><summary>Kept</summary><p>x</p></details>'
                '<details id="other"><summary>Other</summary><p>y</p></details></div>')
    page = page_for(browser, region('1'), routes={'/region': {'content_type': 'text/html', 'body': region('2')}})
    try:
        page.click('#kept > summary')
        page.evaluate("htmx.trigger('#region', 'refresh')")
        page.wait_for_selector('#region[data-v="2"]')
        expect(page.locator('#kept')).to_have_attribute('open', '')
        expect(page.locator('#other')).not_to_have_attribute('open', '')
    finally:
        page.close()


def filtered_region(marker, count):
    """A region that refreshes itself, holding a filter bar rendered as the server would with `count` filters on."""
    bar = render('filter_disclosure', '{% set search %}<input type="search" name="q" aria-label="Search">{% endset %}'
                 f'{{% call filter_disclosure({count}, search, open={str(bool(count)).lower()}) %}}'
                 '<select name="sort" aria-label="Sort"><option>Name</option></select><button>Apply</button>{% endcall %}')
    return (f'<div id="region" data-v="{marker}" hx-get="/region" hx-target="this" hx-swap="outerHTML" '
            f'hx-trigger="refresh">{bar}</div>')


def refresh_filters(page, routes, marker, count):
    routes['/region'] = {'content_type': 'text/html', 'body': filtered_region(marker, count)}
    page.evaluate("htmx.trigger('#region', 'refresh')")
    page.wait_for_selector(f'#region[data-v="{marker}"]')
    page.wait_for_function("!document.querySelector('.htmx-settling')")


def filters_open(page):
    return page.evaluate("document.querySelector('.filter-disclosure').open")


@pytest.mark.parametrize('count, clicks', [(0, 1), (1, 1), (0, 2)], ids=['opened', 'closed-while-filtered', 'reclosed'])
def test_a_refresh_keeps_the_filter_panel_as_the_user_left_it(browser, count, clicks):
    routes = {}
    page = page_for(browser, filtered_region('1', count), routes=routes)
    try:
        for _ in range(clicks):
            page.click('.filter-disclosure > summary')
        left = filters_open(page)
        for marker in ('2', '3'):
            refresh_filters(page, routes, marker, count)
            assert filters_open(page) is left, marker
            expect(page.locator('.filter-disclosure > summary')).to_be_focused()
    finally:
        page.close()


def test_a_swap_may_open_a_filter_panel_the_user_never_closed(browser):
    routes = {}
    page = page_for(browser, filtered_region('1', 0), routes=routes)
    try:
        refresh_filters(page, routes, '2', 1)  # a preset filter arrives
        assert filters_open(page) is True
    finally:
        page.close()


def test_apply_does_not_reopen_the_filter_panel_on_the_next_page(browser):
    page = page_for(browser, filtered_region('1', 0))
    try:
        page.click('.filter-disclosure > summary')
        with page.expect_navigation():
            page.click('.filter-disclosure button')
        page.wait_for_load_state('load')
        assert filters_open(page) is False
    finally:
        page.close()


def test_a_url_hash_opens_the_collapsed_sections_around_its_target(browser):
    body = ('<details id="outer"><summary>Outer</summary><div class="disclosure-panel"><div id="inner-target">x</div>'
            '<details id="nested"><summary>Nested</summary><p id="deep">y</p></details></div></details>')
    page = page_for(browser, body)
    try:
        page.goto('https://ui.test/#deep')
        expect(page.locator('#outer')).to_have_attribute('open', '')
        expect(page.locator('#nested')).to_have_attribute('open', '')
        page.evaluate("document.getElementById('outer').open = false; location.hash = '#inner-target'")
        expect(page.locator('#outer')).to_have_attribute('open', '')
    finally:
        page.close()


def test_empty_status_lines_leave_no_gap_and_card_row_aligns_its_action(browser):
    body = ('<div class="stack"><span id="a">a</span><p class="meta" id="empty"></p><span id="b">b</span></div>'
            '<div class="card card-row" id="row"><a href="#">A very long member name that wraps</a><form><button class="compact">Remove</button></form></div>')
    page = page_for(browser, body, 320)
    try:
        gap = page.evaluate("document.getElementById('b').getBoundingClientRect().top - document.getElementById('a').getBoundingClientRect().bottom")
        assert gap <= 9, gap  # one stack gap, not two: the empty line is not rendered
        assert page.evaluate("document.documentElement.scrollWidth") <= 320
    finally:
        page.close()


def test_app_visible_event_fires_on_return_to_tab(browser):
    page = page_for(browser, '')
    try:
        page.evaluate("window.seen = 0; document.body.addEventListener('app:visible', () => seen++)")
        page.evaluate('''() => {
            Object.defineProperty(document, 'visibilityState', {configurable: true, get: () => 'visible'});
            document.dispatchEvent(new Event('visibilitychange'));
        }''')
        assert page.evaluate('seen') == 1
    finally:
        page.close()


AWAY = '''(minutes) => {
    window.state = 'visible';
    Object.defineProperty(document, 'visibilityState', {configurable: true, get: () => window.state});
    const realNow = Date.now.bind(Date);
    let offset = 0;
    Date.now = () => realNow() + offset;
    window.state = 'hidden';
    document.dispatchEvent(new Event('visibilitychange'));
    offset = minutes * 60000;
    window.state = 'visible';
    document.dispatchEvent(new Event('visibilitychange'));
}'''


def page_loads(page):
    return sum(1 for call in page.calls if call == ('GET', '/'))


def away_and_back(page, minutes):
    page.wait_for_load_state('load')
    page.evaluate("window.seen = 0; document.body.addEventListener('app:visible', () => seen++)")
    before = page_loads(page)
    page.evaluate(AWAY, minutes)
    page.wait_for_timeout(300)
    return page_loads(page) - before


def test_a_page_hidden_ten_minutes_reloads_on_return(browser):
    page = page_for(browser, '<input id="name" value="kept"><select id="pick"><option>a</option><option>b</option></select>')
    try:
        assert away_and_back(page, 11) == 1
    finally:
        page.close()


def test_a_short_absence_keeps_the_page_and_announces_visible(browser):
    page = page_for(browser, '')
    try:
        assert away_and_back(page, 5) == 0
        assert page.evaluate('seen') == 1
    finally:
        page.close()


@pytest.mark.parametrize('setup', [
    "document.getElementById('name').value = 'typed'",
    "document.getElementById('box').checked = true",
    "document.getElementById('pick').selectedIndex = 1",
    "document.querySelector('main').setAttribute('data-no-resume-reload', '')",
    "Object.defineProperty(navigator, 'onLine', {configurable: true, get: () => false})",
])
def test_a_stale_page_stays_when_reloading_would_lose_or_break_something(browser, setup):
    page = page_for(browser, '<form><input id="name" value="v"><input type="checkbox" id="box">'
                             '<select id="pick"><option>a</option><option>b</option></select></form>')
    try:
        page.wait_for_load_state('load')
        page.evaluate(setup)
        page.evaluate("window.seen = 0; document.body.addEventListener('app:visible', () => seen++)")
        before = page_loads(page)
        page.evaluate(AWAY, 11)
        page.wait_for_timeout(300)
        assert page_loads(page) == before
        assert page.evaluate('seen') == 1
    finally:
        page.close()


def test_a_stale_page_that_loaded_as_an_error_stays(browser):
    page = page_for(browser, '')
    try:
        html = page.content()
        hits = []
        page.route('https://ui.test/rejected', lambda route: (hits.append(1), route.fulfill(
            status=400, content_type='text/html', body=html))[1])
        page.goto('https://ui.test/rejected')
        page.wait_for_load_state('load')
        page.evaluate("window.seen = 0; document.body.addEventListener('app:visible', () => seen++)")
        page.evaluate(AWAY, 11)
        page.wait_for_timeout(300)
        assert len(hits) == 1
        assert page.evaluate('seen') == 1
    finally:
        page.close()


def test_segmented_pill_nav_and_selection_styles(browser):
    body = ('<div class="segmented"><button class="secondary compact" aria-pressed="false">In</button>'
            '<button class="secondary compact" aria-pressed="true" id="on">Low</button>'
            '<button class="secondary compact" aria-pressed="false">Out</button></div>'
            '<nav class="pill-nav"><a href="#a" id="cur" aria-current="page">All</a><a href="#b" id="other">Low</a></nav>')
    page = page_for(browser, body)
    try:
        bg = lambda sel: page.evaluate(f"getComputedStyle(document.querySelector('{sel}')).backgroundColor")
        assert bg('#on') == bg('#cur') == 'rgb(26, 127, 55)'
        assert bg('#other') != bg('#cur')
    finally:
        page.close()


def test_macros_render_expected_markup():
    assert render('notice', '{{ notice("") }}').strip() == ''
    assert 'id="request-feedback"' in render('notice', '{{ notice("", attrs={"id": "request-feedback", "hidden": "hidden"}) }}')
    assert 'disclosure--flat' in render('disclosure', '{% call disclosure("Details", variant="flat", footer=false) %}x{% endcall %}')
    assert 'data-disclosure-close' not in render('disclosure', '{% call disclosure("Details", footer=false) %}x{% endcall %}')
    segmented = render('segmented', '{{ segmented("Stock", [("in","In"),("low","Low")], "low", name="stock") }}')
    assert segmented.count('aria-pressed="true"') == 1 and 'name="stock"' in segmented and 'type="submit"' in segmented
    combo = render('combobox_input', '{{ combobox_input("payee", "", ["Bakery", ("Bank", "bank")], id="p") }}')
    assert combo.count('id="p"') == 1 and 'list="p-options"' in combo and '<option value="Bank" label="bank">' in combo
    browse = render('combobox_input', '{{ combobox_input("label", "Bills", ["Bills"], id="l", browse=true) }}')
    assert 'data-combobox-browse' in browse and 'combobox-toggle' in browse and 'class="combobox combobox--browse"' in browse
    assert 'combobox-toggle' not in combo and 'data-combobox-browse' not in combo
    menu = render('dropdown', '{% call dropdown("More") %}<button>Go</button>{% endcall %}')
    assert 'class="dropdown"' in menu and 'dropdown-panel' in menu


def cards(count=30, extra=''):
    return ''.join(
        f'<article class="card" id="card-{n}"><div class="card-title">Card {n}</div>'
        f'<button class="compact" id="remove-{n}" hx-post="/remove/{n}" hx-target="#card-{n}" hx-swap="delete">Remove {n}</button>'
        f'<input class="compact" data-focus-key="note" name="note-{n}" value="n{n}"></article>' for n in range(count)) + extra


def test_deleting_a_card_keeps_the_page_still_and_moves_focus_to_the_next_card(browser):
    # the cards above stay put and the next card closes up into the gap.
    page = page_for(browser, f'<div class="card-list" id="list">{cards()}</div>',
                    routes={f'/remove/{n}': {'content_type': 'text/html', 'body': ''} for n in range(30)})
    try:
        page.evaluate("window.scrollTo(0, document.getElementById('card-10').offsetTop - 250)")
        above = page.evaluate("document.getElementById('card-9').getBoundingClientRect().top")
        removed = page.evaluate("document.getElementById('card-10').getBoundingClientRect().top")
        assert 0 < removed < 600, removed
        page.click('#remove-10')
        page.wait_for_selector('#card-10', state='detached')
        assert abs(page.evaluate("document.getElementById('card-9').getBoundingClientRect().top") - above) <= 2
        assert abs(page.evaluate("document.getElementById('card-11').getBoundingClientRect().top") - removed) <= 2
        assert page.evaluate("document.activeElement.id") == 'card-11'  # the next card itself, not a control in it
    finally:
        page.close()


def test_a_refetched_region_keeps_the_acted_on_row_still_and_its_focus(browser):
    def region(extra=''):
        return (f'<div id="region" hx-target="this" hx-swap="outerHTML">{extra}'
                '<div class="card" id="row-a"><input id="field" name="field" data-focus-key="field" value="hello">'
                '<button id="save" hx-post="/save" hx-target="#region" hx-swap="outerHTML">Save</button></div>'
                '<div class="card" id="row-b">Other</div></div>')
    banner = '<div class="notice" style="height:90px">A banner that appeared above the row</div>'
    pad = '<div style="height:900px">tall</div>'
    page = page_for(browser, pad + region(), routes={'/save': {'content_type': 'text/html', 'body': region(banner)}})
    try:
        page.evaluate("window.scrollTo(0, document.getElementById('row-a').getBoundingClientRect().top + scrollY - 200)")
        top = page.evaluate("document.getElementById('row-a').getBoundingClientRect().top")
        page.fill('#field', 'hello world')
        page.focus('#field')
        page.evaluate("document.getElementById('save').click()")
        page.wait_for_selector('.notice')
        after = page.evaluate("document.getElementById('row-a').getBoundingClientRect().top")
        assert abs(after - top) <= 2, (top, after)
        assert page.evaluate("document.activeElement.id") == 'field'
    finally:
        page.close()


def test_focus_returns_by_focus_key_when_the_control_has_no_id(browser):
    def region(marker):
        return (f'<div id="box" data-v="{marker}" hx-get="/box" hx-trigger="refresh" hx-target="this" hx-swap="outerHTML">'
                '<section id="scope"><input name="qty" data-focus-key="qty" value="1"><button name="action" value="a">A</button></section></div>')
    page = page_for(browser, region('1'), routes={'/box': {'content_type': 'text/html', 'body': region('2')}})
    try:
        page.focus('[data-focus-key=qty]')
        page.evaluate("htmx.trigger('#box', 'refresh')")
        page.wait_for_selector('#box[data-v="2"]')
        assert page.evaluate("document.activeElement.dataset.focusKey") == 'qty'
    finally:
        page.close()


def ledger(rows, tag='table', hidden=()):
    """A refetched list whose rows share their focus keys, between a control above it and one below."""
    row, cell, box = ('tr', 'td', 'tbody') if tag == 'table' else ('div', 'div', 'div')
    body = ''.join(
        f'<{row} id="row-{n}"{" hidden" if n in hidden else ""}><{cell}><button class="compact" data-focus-key="toggle-{n}">Eye {n}</button>'
        f'<input class="compact" data-focus-key="amount" name="amount" value="{n}">'
        f'<button class="compact" data-focus-key="record" name="action" value="record">Record {n}</button>'
        f'<details class="dropdown"><summary data-focus-key="more">More {n}</summary></details></{cell}></{row}>' for n in rows)
    listing = f'<{box} id="rows">{body}</{box}>'
    if tag == 'table':
        listing = f'<table>{listing}</table>'
    return (f'<div id="box" data-rows="{",".join(map(str, rows))}" hx-get="/box" hx-trigger="refresh" hx-target="this" hx-swap="outerHTML">'
            f'<button class="compact" id="above">Above</button>{listing}<button class="compact" id="below">Below</button></div>')


def refetch(page, routes, rows, **kwargs):
    routes['/box'] = {'content_type': 'text/html', 'body': ledger(rows, **kwargs)}
    page.evaluate("htmx.trigger('#box', 'refresh')")
    page.wait_for_selector(f'#box[data-rows="{",".join(map(str, rows))}"]')
    page.wait_for_function("!document.querySelector('.htmx-settling')")


def focused(page):
    return page.evaluate("document.activeElement.id || document.activeElement.textContent.trim()")


@pytest.mark.parametrize('tag', ['table', 'list'])
@pytest.mark.parametrize('key', ['amount', 'record', 'more'])
@pytest.mark.parametrize('rows, gone, expected, after_tab', [
    ([1, 2, 3], 2, 'row-3', 'Eye 3'),  # the next row
    ([1, 2, 3], 3, 'row-2', 'Eye 2'),  # the last row: the previous one
    ([1], 1, 'rows', 'below'),  # the only row: the list that held it
], ids=['middle', 'last', 'only'])
def test_a_removed_rows_focus_goes_to_the_neighbouring_row_itself(browser, tag, key, rows, gone, expected, after_tab):
    routes = {}
    pad = '<div style="height:600px">tall</div>'
    page = page_for(browser, pad + ledger(rows, tag=tag) + pad, routes=routes)
    try:
        page.evaluate("window.clicks = 0; document.addEventListener('click', () => clicks++)")
        control = page.locator(f'#row-{gone} [data-focus-key="{key}"]')
        control.focus()
        scroll = page.evaluate('scrollY')
        refetch(page, routes, [n for n in rows if n != gone], tag=tag)
        assert focused(page) == expected  # not the same control of another row, and no control at all
        assert page.evaluate("document.activeElement.getAttribute('tabindex')") == '-1'
        assert page.evaluate('scrollY') == scroll
        page.keyboard.press('Enter')
        assert page.evaluate('window.clicks') == 0
        page.keyboard.press('Tab')
        assert focused(page) == after_tab
    finally:
        page.close()


def menu_rows(rows, *, version=1, attrs=None, menus=(1, 2, 3)):
    """Rows with a ⋯ menu whose one action the server answers by rendering the list again."""
    body = ''.join(
        f'<article class="card" id="row-{n}">Row {n}'
        + (render('dropdown', f"{{% call dropdown('⋯', summary_class='icon-button', summary_attrs={ {'aria-label': 'More', **(attrs or {})} }) %}}"
                  f'<button type="button" hx-post="/act" hx-target="#box" hx-swap="outerHTML">Act on {n}</button>'
                  '{% endcall %}') if n in menus else '')
        + '</article>' for n in rows)
    return f'<div id="box" data-version="{version}">{body}</div>'


@pytest.mark.parametrize('attrs', [{}, {'data-focus-key': 'more'}], ids=['label', 'key'])
@pytest.mark.parametrize('after, expected', [
    ({'rows': [1, 2, 3]}, 'row-2 summary'),  # the menu's button is still there
    ({'rows': [1, 2, 3], 'menus': (1, 3)}, 'row-2'),  # only the button went: the row
    ({'rows': [1, 3], 'menus': (1, 3)}, 'row-3'),  # the row went: the next one
], ids=['button', 'row', 'neighbour'])
def test_a_menu_action_hands_the_focus_on(browser, attrs, after, expected):
    routes = {}
    page = page_for(browser, menu_rows([1, 2, 3], attrs=attrs), routes=routes)
    try:
        routes['/act'] = {'content_type': 'text/html', 'body': menu_rows(version=2, attrs=attrs, **after)}
        page.click('#row-2 summary')
        page.locator('#row-2 .dropdown-panel button').focus()
        page.keyboard.press('Enter')
        page.wait_for_selector('#box[data-version="2"]')
        where = page.evaluate("""() => { const a = document.activeElement;
            return a.matches('summary') ? `${a.closest('article').id} summary` : a.id || a.tagName; }""")
        assert where == expected
    finally:
        page.close()


@pytest.mark.parametrize('nested', [False, True], ids=['rows-without-ids', 'child-row'])
def test_a_label_two_menus_shared_does_not_pick_one_of_them(browser, nested):
    def menu(n):
        return (f'<details class="dropdown"><summary>More</summary><div class="dropdown-panel">'
                f'<button type="button" hx-post="/act" hx-target="#box" hx-swap="outerHTML">Act on {n}</button></div></details>')

    def box(*rows, version=1):
        return f'<div id="box" data-version="{version}">{"".join(rows)}</div>'

    if nested:  # the group's own menu goes, its child's stays
        before = box(f'<div id="group">{menu(1)}<div id="child">{menu(2)}</div></div>')
        after, expected = box(f'<div id="group"><div id="child">{menu(2)}</div></div>', version=2), 'group'
    else:
        before = box(f'<div>{menu(1)}</div>', f'<div>{menu(2)}</div>')
        after, expected = box(f'<div>{menu(2)}</div>', version=2), 'box'
    page = page_for(browser, before, routes={'/act': {'content_type': 'text/html', 'body': after}})
    try:
        page.locator('summary').first.click()
        page.locator('button').first.focus()
        page.keyboard.press('Enter')
        page.wait_for_selector('#box[data-version="2"]')
        assert page.evaluate("document.activeElement.id") == expected
    finally:
        page.close()


@pytest.mark.parametrize('close', ['tap', 'script'])
def test_a_menu_that_closes_around_the_focus_hands_it_to_its_button(browser, close):
    # An action the page's own script handles closes the menu; one that moved the focus itself keeps it there.
    body = ('<details class="dropdown"><summary>Menu</summary><div class="dropdown-panel">'
            '<button type="button" id="plain">Plain</button><button type="button" id="moves">Moves</button></div></details>'
            '<input id="field">')
    page = page_for(browser, body)
    try:
        page.evaluate("document.getElementById('moves').addEventListener('click', () => document.getElementById('field').focus())")
        page.click('summary')
        if close == 'tap':
            page.click('#plain')
        else:
            page.focus('#plain')
            page.evaluate('window.scrollBy(0, 50); window.dispatchEvent(new Event("scroll"))')
            page.wait_for_timeout(350)
            page.evaluate('window.dispatchEvent(new Event("scroll"))')
        expect(page.locator('details')).not_to_have_attribute('open', '')
        expect(page.locator('summary')).to_be_focused()
        page.click('summary')
        page.click('#moves')
        expect(page.locator('#field')).to_be_focused()
    finally:
        page.close()


def filter_region(marker):
    options = ''.join(f'<option{" selected" if value == "B" else ""}>{value}</option>' for value in 'ABC')
    return (f'<div id="live" data-v="{marker}" hx-get="/live" hx-trigger="app:visible from:body" hx-target="this" hx-swap="outerHTML">'
            f'<select name="preset">{options}</select><select name="plain"><option>X</option><option>Y</option></select>'
            '<select name="many" multiple><option>M</option><option>N</option></select>'
            '<input type="range"><input type="color"><button type="button">Apply</button></div>')


@pytest.mark.parametrize('name, value', [('preset', 'C'), ('plain', 'Y'), ('many', 'N'), (None, None)],
                         ids=['preset', 'plain', 'multiple', 'untouched'])
def test_a_background_refresh_waits_for_a_changed_select(browser, name, value):
    page = page_for(browser, filter_region('1'), routes={'/live': {'content_type': 'text/html', 'body': filter_region('2')}})
    try:
        if name:
            page.select_option(f'select[name={name}]', value)
        page.focus('button')
        page.evaluate("document.body.dispatchEvent(new CustomEvent('app:visible'))")
        if not name:
            page.wait_for_selector('#live[data-v="2"]')
            return
        page.wait_for_timeout(200)
        assert ('GET', '/live') not in page.calls
        assert page.evaluate(f"document.querySelector('select[name={name}]').value") == value
    finally:
        page.close()


def box_region(marker, submit):
    # The box and the radios of a form with `submit` may sit outside the region's form element too.
    return (f'<div id="live" data-v="{marker}" hx-get="/live" hx-trigger="app:visible from:body" hx-target="this" hx-swap="outerHTML">'
            '<form id="archive"><input type="checkbox" name="all"><input type="radio" name="r" value="1" checked>'
            f'<input type="radio" name="r" value="2"></form>{submit}<button type="button" id="other">Other</button></div>')


@pytest.mark.parametrize('submit, box, waits', [
    ('<button form="archive">Archive</button>', 'input[name=all]', True),
    ('<input type="submit" form="archive">', 'input[value="2"]', True),
    ('<button type="button" form="archive">Archive</button>', 'input[name=all]', False),
    ('<button form="archive">Archive</button>', None, False),
], ids=['checkbox', 'radio', 'no-submit', 'untouched'])
def test_a_background_refresh_waits_for_a_changed_box_in_a_form_to_submit(browser, submit, box, waits):
    page = page_for(browser, box_region('1', submit),
                    routes={'/live': {'content_type': 'text/html', 'body': box_region('2', submit)}})
    try:
        if box:
            page.check(box)
        page.focus('#other')
        page.evaluate("document.body.dispatchEvent(new CustomEvent('app:visible'))")
        if not waits:
            page.wait_for_selector('#live[data-v="2"]')
            return
        page.wait_for_timeout(200)
        assert ('GET', '/live') not in page.calls
        assert page.is_checked(box)
    finally:
        page.close()


SAVES = 'hx-post="/save" hx-trigger="change" hx-swap="none"'
LOOKUP = 'hx-get="/save" hx-trigger="change" hx-swap="none"'
SELECT = '<select %s><option>A</option><option>B</option></select>'
BOX = '<form><input type="checkbox" %s><button>Archive</button></form>'
RADIOS = '<form><input type="radio" name="r" value="1" checked %s><input type="radio" name="r" value="2" %s><button>Go</button></form>'


@pytest.mark.parametrize('control, status, waits', [
    (SELECT % SAVES, 200, False),
    (SELECT % LOOKUP, 200, False),  # a filter that applies itself
    (f'<div {SAVES}>{SELECT % ""}</div>', 200, False),
    (f'<form {SAVES}>{SELECT % ""}<button>Save</button></form>', 200, False),
    (BOX % SAVES, 200, False),
    (RADIOS % (SAVES, SAVES), 200, False),
    (SELECT % 'data-poll-guard="off"', 200, False),  # saved by the page's own script
    (BOX % 'data-poll-guard="off"', 200, False),
    (SELECT % SAVES, 500, True),
    (f'<form>{SELECT % LOOKUP}<button>Apply</button></form>', 200, True),  # looks something up, still to be submitted
], ids=['select', 'filter', 'wrapper', 'form', 'box', 'radio', 'select-off', 'box-off', 'failed', 'lookup'])
def test_a_choice_that_saved_itself_does_not_hold_the_refresh_back(browser, control, status, waits):
    def region(marker):
        return (f'<div id="live" data-v="{marker}" hx-get="/live" hx-trigger="app:visible from:body" hx-target="this" '
                f'hx-swap="outerHTML">{control}<button type="button" id="other">Other</button></div>')

    page = page_for(browser, region('1'), routes={
        '/live': {'content_type': 'text/html', 'body': region('2')}, '/save': {'status': status, 'body': ''}})
    fire = "document.body.dispatchEvent(new CustomEvent('app:visible'))"
    try:
        def choose(value):
            if page.locator('#live select').count():
                page.select_option('#live select', value)
            else:
                page.locator('#live input').last.click()

        if 'hx-' in control:
            with page.expect_response('**/save'):
                choose('B')
            page.wait_for_function("!document.querySelector('[aria-busy]')")
        else:
            choose('B')
        page.focus('#other')
        page.evaluate(fire)
        if waits:
            page.wait_for_timeout(200)
            assert ('GET', '/live') not in page.calls
        else:
            page.wait_for_selector('#live[data-v="2"]')
    finally:
        page.close()


def test_a_focused_row_survives_another_refetch_and_hands_on_when_it_goes(browser):
    routes = {}
    page = page_for(browser, ledger([1, 2, 3, 4]), routes=routes)
    try:
        page.focus('#row-2 [data-focus-key=record]')
        refetch(page, routes, [1, 3, 4])
        assert focused(page) == 'row-3'
        assert page.evaluate("getComputedStyle(document.activeElement).outlineStyle") != 'none'  # keyboard users see it
        refetch(page, routes, [1, 3, 4])
        assert focused(page) == 'row-3'
        refetch(page, routes, [1, 4])
        assert focused(page) == 'row-4'
    finally:
        page.close()


@pytest.mark.parametrize('out_of_reach', [
    "document.getElementById(id).hidden = true",
    "document.getElementById(id).style.visibility = 'hidden'",
    "document.getElementById(id).inert = true",
    "document.getElementById(id).remove()",
], ids=['hidden', 'invisible', 'inert', 'removed'])
def test_the_next_row_within_reach_takes_the_focus(browser, out_of_reach):
    # However many rows after the removed one are out of reach, a later row still comes before an earlier one.
    routes = {}
    page = page_for(browser, ledger([1, 2, 3, 4, 5]), routes=routes)
    try:
        page.focus('#row-2 [data-focus-key=record]')
        page.evaluate("""how => document.body.addEventListener('htmx:afterSwap',
            () => ['row-3', 'row-4'].forEach(id => new Function('id', how)(id)), {once: true})""", out_of_reach)
        refetch(page, routes, [1, 3, 4, 5])
        assert focused(page) == 'row-5'
    finally:
        page.close()


def test_a_removed_row_is_told_from_a_removed_wrapper_inside_it(browser):
    # Controls sit in id'd wrappers inside each card: losing the card moves to the next card, not to a
    # sibling wrapper; losing only the wrapper stays on the card. Neither finds the same key elsewhere.
    def region(rows, bare=(), empty=()):
        cards = ''.join(
            f'<article class="card" id="card-{n}">' + ('' if n in bare else
            f'<div id="change-{n}">' + ('' if n in empty else
            f'<button class="compact" data-focus-key="change">Change {n}</button>') + '</div>')
            + f'<div id="keep-{n}">Keep</div></article>' for n in rows)
        return (f'<div id="box" data-v="{len(rows)}-{len(bare)}-{len(empty)}" hx-get="/box" hx-trigger="refresh" '
                f'hx-target="this" hx-swap="outerHTML">{cards}</div>')
    routes = {}
    page = page_for(browser, region([1, 2, 3]), routes=routes)

    def swap(rows, bare=(), empty=()):
        routes['/box'] = {'content_type': 'text/html', 'body': region(rows, bare, empty)}
        page.evaluate("htmx.trigger('#box', 'refresh')")
        page.wait_for_selector(f'#box[data-v="{len(rows)}-{len(bare)}-{len(empty)}"]')
        page.wait_for_function("!document.querySelector('.htmx-settling')")  # htmx binds the new region then

    try:
        page.focus('#change-1 button')
        swap([2, 3])
        assert focused(page) == 'card-2'
        page.focus('#change-3 button')
        swap([2, 3], empty=[3])
        assert focused(page) == 'card-3'  # not the emptied wrapper, which would show no focus ring
        page.focus('#change-2 button')
        swap([2, 3], bare=[2])
        assert focused(page) == 'keep-2'  # what was beside it, still inside the same card
    finally:
        page.close()


@pytest.mark.parametrize('instead', [
    '',
    '<span>Recorded</span>',
    '<button class="compact" data-focus-key="record" disabled>Recorded</button>',
    '<input type="hidden" name="action" value="record">',
    '<details class="dropdown"><summary>Done</summary><button data-focus-key="record">Undo</button></details>',
    '<button class="compact" name="action" value="delete">Delete</button>',
    # htmx keeps the old class on a same-id replacement until it settles.
    '<button class="compact gone" id="record">Recorded</button>',
], ids=['gone', 'text', 'disabled', 'hidden-field', 'closed-menu', 'same-name-other-action', 'hidden-by-class'])
def test_a_control_that_vanishes_from_a_row_that_stays_hands_focus_to_the_row(browser, instead):
    def region(version, control):
        rows = ''.join(f'<article class="card" id="row-{n}"><button class="compact">Edit {n}</button>'
                       f'{control if n == 2 else ""}</article>' for n in (1, 2, 3))
        return (f'<div id="box" data-v="{version}" hx-get="/box" hx-trigger="refresh" hx-target="this" '
                f'hx-swap="outerHTML"><style>.gone {{ display: none }}</style>{rows}</div>')
    record = '<button class="compact" id="record" data-focus-key="record" name="action" value="record">Record</button>'
    page = page_for(browser, region(1, record),
                    routes={'/box': {'content_type': 'text/html', 'body': region(2, instead)}})
    try:
        page.evaluate("window.clicks = 0; document.addEventListener('click', () => clicks++)")
        page.focus('#row-2 [data-focus-key=record]')
        page.evaluate("htmx.trigger('#box', 'refresh')")
        page.wait_for_selector('#box[data-v="2"]')
        page.wait_for_function("!document.querySelector('.htmx-settling')")
        assert focused(page) == 'row-2'  # the row itself, not the first control of the refreshed region
        page.keyboard.press('Enter')
        assert page.evaluate('window.clicks') == 0
        page.keyboard.press('Tab')
        assert focused(page) == 'Edit 2'
    finally:
        page.close()


def test_poll_guard_skips_background_refreshes_while_the_user_is_typing(browser):
    region = ('<div id="poll" hx-get="/poll" hx-trigger="app:visible from:body" hx-target="this" hx-swap="innerHTML">'
              '<input id="note" name="note" type="text"></div>')
    page = page_for(browser, region, routes={'/poll': {'content_type': 'text/html', 'body': '<input id="note" name="note" type="text">'}})
    try:
        fire = "document.body.dispatchEvent(new CustomEvent('app:visible'))"
        page.focus('#note')
        page.keyboard.type('draft')
        page.evaluate(fire)
        page.wait_for_timeout(300)
        assert ('GET', '/poll') not in page.calls  # focused text field
        page.evaluate("document.getElementById('note').blur()")
        page.evaluate(fire)
        page.wait_for_timeout(300)
        assert ('GET', '/poll') not in page.calls  # unsent input
        expect(page.locator('#note')).to_have_value('draft')
        page.fill('#note', '')
        page.evaluate("document.getElementById('note').blur()")
        page.evaluate(fire)
        page.wait_for_function("window.performance.getEntriesByType('resource').some(e => e.name.endsWith('/poll'))")
        assert ('GET', '/poll') in page.calls
    finally:
        page.close()


@pytest.mark.parametrize("event, errors", [("new Event('app:refetch')", 0), ("null", 1)])
def test_a_pages_own_refetch_fails_silently_and_is_not_held_back_by_typing(browser, event, errors):
    page = page_for(browser, '<div id="list"><input id="note" name="note" type="text"></div>')
    try:
        page.route('**/gone', lambda route: route.abort())
        page.focus('#note')
        page.keyboard.type('draft')
        with page.expect_request('**/gone'):
            page.evaluate("htmx.ajax('GET', '/gone', {source: '#list', target: '#list', event: %s}).catch(() => {})" % event)
        page.wait_for_timeout(300)
        expect(page.locator('.toast--error')).to_have_count(errors)
    finally:
        page.close()


def test_user_triggered_refreshes_are_never_skipped_by_the_poll_guard(browser):
    body = ('<div id="list"><input id="note" name="note" type="text"></div>'
            '<button id="go" hx-get="/poll" hx-target="#list">Refresh</button>')
    page = page_for(browser, body, routes={'/poll': {'content_type': 'text/html', 'body': '<p id="fresh">fresh</p>'}})
    try:
        page.fill('#note', 'typed')
        page.click('#go')
        expect(page.locator('#fresh')).to_be_visible()
    finally:
        page.close()


def test_empty_wrappers_leave_no_gap(browser):
    body = ('<div class="stack"><span id="a">a</span>'
            '<div class="badge-list" id="badges"><span class="badge" hidden>x</span></div>'
            '<div class="form-actions" id="actions"></div>'
            '<p class="notice" id="note"></p>'
            '<span id="b">b</span></div>')
    page = page_for(browser, body)
    try:
        for ident in ['badges', 'actions', 'note']:
            assert page.evaluate(f"getComputedStyle(document.getElementById('{ident}')).display") == 'none', ident
        gap = page.evaluate("document.getElementById('b').getBoundingClientRect().top - document.getElementById('a').getBoundingClientRect().bottom")
        assert abs(gap - 8) <= 1, gap
    finally:
        page.close()


def test_page_blocks_are_one_gap_apart_and_text_blocks_have_no_default_margins(browser):
    body = ('<h1>Title</h1><p id="intro">Intro</p>'
            '<form class="filter-bar"><input type="search" aria-label="Search"><button>Go</button></form>'
            '<nav class="pill-nav"><a href="#a" aria-current="page">All</a><a href="#b">Low</a></nav>'
            '<div class="card-list"><div class="card"><h3>Heading</h3><p>Text</p><ul><li>One</li></ul></div></div>'
            '<div class="notice" hidden>x</div><a class="button" id="lonely" href="#">Alone</a>')
    for width in WIDTHS:
        page = page_for(browser, body, width)
        try:
            assert page.evaluate("getComputedStyle(document.getElementById('intro')).marginTop") == '0px'
            assert_clean(page, coarse=width <= 600, label=f'{width}px')
            assert page.evaluate("document.getElementById('lonely').getBoundingClientRect().width") < 200  # not stretched
        finally:
            page.close()


def test_inputs_and_buttons_share_one_height_and_compact_controls_are_smaller(browser):
    body = ('<div class="input-group"><input id="i" aria-label="i"><button id="b">Add</button></div>'
            '<div class="input-group"><input class="compact" id="ci" aria-label="ci"><button class="compact" id="cb">Add</button></div>'
            '<select id="s"><option>x</option></select>')
    for width, expected, compact in [(1280, 40, 32), (375, 40, 36)]:
        page = page_for(browser, body, width)
        try:
            height = lambda sel: round(page.evaluate(f"document.querySelector('{sel}').getBoundingClientRect().height"))
            assert height('#i') == height('#b') == height('#s') == expected, (width, height('#i'), height('#b'))
            assert height('#ci') == height('#cb') == compact, (width, height('#ci'), height('#cb'))
        finally:
            page.close()


def test_every_tappable_control_has_a_44px_hit_area_on_touch_and_32px_on_desktop(browser):
    body = ('<div class="form-actions"><button>Save</button><button class="secondary compact">Cancel</button>'
            '<button class="icon-button" aria-label="Star">★</button><a class="button compact" href="#">Link</a></div>'
            '<nav class="pill-nav"><a href="#a" aria-current="page">All</a><a href="#b">Low</a></nav>'
            '<div class="segmented"><button class="secondary compact" aria-pressed="true">In</button><button class="secondary compact" aria-pressed="false">Out</button></div>'
            '<label class="check-target"><input type="checkbox" aria-label="Pick"></label>'
            '<label><input type="checkbox"> Remember me</label>'
            '<details class="disclosure"><summary>More</summary><div class="disclosure-panel">x</div></details>')
    page = page_for(browser, body, 375, touch=True)
    try:
        assert_clean(page, coarse=True, ignore=['block-gap'], label='touch')
    finally:
        page.close()
    page = page_for(browser, body, 1280)
    try:
        assert_clean(page, coarse=False, ignore=['block-gap'], label='desktop')
    finally:
        page.close()


def test_flat_disclosure_chevron_follows_the_label_and_boxed_keeps_it_right(browser):
    page = page_for(browser, DISCLOSURES, 375)
    try:
        margin = lambda ident: page.evaluate(f"getComputedStyle(document.querySelector('#{ident} > summary'), '::after').marginLeft")
        assert margin('flat') == '0px'
        assert margin('boxed') != '0px' and margin('section') != '0px'
        closed = page.evaluate("document.querySelector('#flat > summary').getBoundingClientRect().height")
        page.evaluate("document.getElementById('flat').open = true")
        assert page.evaluate("getComputedStyle(document.querySelector('#flat > summary'), '::after').marginLeft") == '0px'
        assert page.evaluate("document.querySelector('#flat > summary').getBoundingClientRect().height") == closed
    finally:
        page.close()


CHEVRON_COLUMN = '''
<details class="disclosure disclosure--section" id="outer" open><summary>Upcoming (2)</summary><div class="disclosure-panel">
  <details class="disclosure" id="card" open><summary>Wed Nov 25</summary><div class="disclosure-panel">
    <details class="disclosure disclosure--section" id="in-card"><summary>Hours</summary><div class="disclosure-panel"><p>Rows</p></div></details>
  </div></details>
  <details class="disclosure disclosure--section" id="in-section"><summary>Nested section</summary><div class="disclosure-panel"><p>Rows</p></div></details>
</div></details>
<details class="disclosure" id="sibling"><summary>Sibling card</summary><div class="disclosure-panel"><p>Content</p></div></details>
<div class="card"><details class="disclosure disclosure--section" id="in-plain-card"><summary>In a card</summary><div class="disclosure-panel"><p>Rows</p></div></details></div>
'''


@pytest.mark.parametrize('width', [320, 768])
def test_section_and_card_chevrons_share_one_column(browser, width):
    page = page_for(browser, CHEVRON_COLUMN, width)
    try:
        edges = page.evaluate("""Object.fromEntries([...document.querySelectorAll('details[id] > summary')].map(s =>
            [s.parentElement.id, Math.round(s.getBoundingClientRect().right - parseFloat(getComputedStyle(s).paddingRight))]))""")
        assert len(set(edges.values())) == 1, edges
    finally:
        page.close()


def test_settings_section_does_not_clip_focus_rings_or_popovers(browser):
    page = page_for(browser, DISCLOSURES, 375)
    try:
        assert page.evaluate("getComputedStyle(document.getElementById('settings')).overflow") == 'visible'
    finally:
        page.close()


def test_toggle_icon_shows_state_by_glyph_colour_not_a_filled_chip(browser):
    body = ('<button class="icon-button" id="off" aria-pressed="false" aria-label="off">★</button>'
            '<button class="icon-button" id="on" aria-pressed="true" aria-label="on">★</button>'
            '<button class="secondary compact" id="chosen" aria-pressed="true">Chosen</button>')
    page = page_for(browser, body)
    try:
        style = lambda sel, prop: page.evaluate(f"getComputedStyle(document.querySelector('{sel}')).{prop}")
        assert style('#on', 'backgroundColor') == 'rgba(0, 0, 0, 0)' and style('#on', 'color') == 'rgb(26, 127, 55)'
        assert style('#off', 'color') != style('#on', 'color')
        assert style('#chosen', 'backgroundColor') == 'rgb(26, 127, 55)'  # a chosen value is a filled chip
    finally:
        page.close()


def test_button_hover_and_active_states_change_the_fill(browser):
    body = '<button id="p">Primary</button><button id="s" class="secondary">Secondary</button><button id="d" class="danger">Danger</button>'
    page = page_for(browser, body)
    try:
        bg = lambda sel: page.evaluate(f"getComputedStyle(document.querySelector('{sel}')).backgroundColor")
        rest = {sel: bg(sel) for sel in ['#p', '#s', '#d']}
        for sel in ['#p', '#s', '#d']:
            page.hover(sel)
            assert bg(sel) != rest[sel], sel
        page.mouse.down()
        pressed = bg('#d')
        page.mouse.up()
        assert pressed != rest['#d']
    finally:
        page.close()


def test_multi_value_combobox_matches_and_replaces_only_the_last_token(browser):
    body = ('<input id="tags" name="tags" data-combobox data-combobox-multiple="," list="tag-list">'
            '<datalist id="tag-list"><option value="Basil"><option value="Bay"><option value="Beef"></datalist>')
    page = page_for(browser, body)
    try:
        page.focus('#tags')
        page.keyboard.type('basil, ba')
        expect(page.locator('[role=option]')).to_have_count(1)  # Basil is already chosen
        expect(page.locator('[role=option]')).to_have_text('Bay')
        page.keyboard.press('ArrowDown')
        page.keyboard.press('Enter')
        expect(page.locator('#tags')).to_have_value('basil, Bay')
        page.keyboard.type(', be')
        page.keyboard.press('ArrowDown')
        page.keyboard.press('Enter')
        expect(page.locator('#tags')).to_have_value('basil, Bay, Beef')
    finally:
        page.close()


def test_split_button_separator_uses_the_button_text_colour(browser):
    body = ('<div class="split-button"><form><button class="danger">Deny</button></form>'
            '<details class="dropdown"><summary class="button danger compact" aria-label="More">More</summary>'
            '<div class="dropdown-panel"><button type="button">Alpha</button></div></details></div>')
    page = page_for(browser, body)
    try:
        radius = page.evaluate("getComputedStyle(document.querySelector('.split-button form button')).borderTopRightRadius")
        assert radius == '0px'
        assert page.evaluate("getComputedStyle(document.querySelector('.split-button summary')).borderLeftColor") == 'color(srgb 1 1 1 / 0.45)'
        page.add_style_tag(content=':root{--danger-text:#000}')  # a dark scheme's dark label: the separator follows it
        assert page.evaluate("getComputedStyle(document.querySelector('.split-button summary')).borderLeftColor") == 'color(srgb 0 0 0 / 0.45)'
    finally:
        page.close()


def test_new_components_render_and_lint_clean_at_every_width(browser):
    body = ('<header class="page-heading"><div class="page-identity"><h1>Pantry</h1><p class="hint">12 items</p></div>'
            '<a class="button compact" href="#">Add</a></header>'
            + render('filter_disclosure', '{% set search %}<input type="search" name="q" aria-label="Search">{% endset %}'
                     '{% call filter_disclosure(2, search) %}<select aria-label="Sort"><option>Name</option></select>'
                     '<nav class="pill-nav"><a href="#a" aria-current="page">All</a><a href="#b">Low</a></nav>{% endcall %}')
            + '<section class="section"><h2 class="section-title">Items</h2><p class="eyebrow">Fridge</p>'
              '<ul class="divided-list"><li>Milk <span class="badge badge--warning">low</span></li><li>Eggs</li></ul></section>'
              '<div class="card-grid"><a class="card" href="#"><span class="card-title">One</span><span class="meta">meta</span></a>'
              '<div class="card card--compact card--warning"><div class="callout">Careful</div></div></div>'
              '<pre class="code-block">{"a": 1}</pre>'
              '<div class="input-group"><input aria-label="Add"><button>Add</button></div>'
              '<div class="badge-list"><span class="chip"><span>Basil</span><button class="icon-button" aria-label="Remove Basil">×</button></span></div>')
    for width in WIDTHS:
        for touch in (False, True):
            page = page_for(browser, body, width, touch=touch)
            try:
                assert_clean(page, coarse=width <= 600 or touch, label=f'{width}px touch={touch}')
                page.click('.filter-disclosure > summary')
                assert_clean(page, coarse=width <= 600 or touch, label=f'{width}px touch={touch} filters open')
            finally:
                page.close()


def test_opening_filters_keeps_the_summary_still_and_puts_the_panel_below(browser):
    """An open disclosure used to take a full row, dropping its summary under the search."""
    body = render('filter_disclosure', '{% set search %}<input type="search" name="q" aria-label="Search">{% endset %}'
                  '{% call filter_disclosure(1, search) %}<select aria-label="Sort"><option>Name</option></select>{% endcall %}')
    box = "s => { const r = document.querySelector(s).getBoundingClientRect(); return [r.top, r.left, r.bottom, r.width]; }"
    for width in WIDTHS:
        page = page_for(browser, body, width)
        try:
            closed = page.evaluate(box, '.filter-disclosure > summary')
            page.click('.filter-disclosure > summary')
            opened = page.evaluate(box, '.filter-disclosure > summary')
            panel = page.evaluate(box, '.filter-disclosure > .disclosure-panel')
            bar = page.evaluate(box, '.filter-bar')
            assert abs(opened[0] - closed[0]) <= 1 and abs(opened[1] - closed[1]) <= 1, (width, closed, opened)
            assert panel[0] >= opened[2] and abs(panel[3] - bar[3]) <= 1, (width, opened, panel, bar)
        finally:
            page.close()


def test_opening_a_flat_disclosure_in_a_button_row_keeps_its_summary_still(browser):
    """An open flat disclosure beside a card's buttons used to wrap below them."""
    body = ('<div class="form-actions"><button class="compact">Interested</button>'
            + render('disclosure', '{% call disclosure("Dismiss", variant="flat", footer=false) %}'
                     '<label for="r">Reason</label><select id="r"><option>Too far away from home</option></select>{% endcall %}')
            + '<button class="compact">Later</button></div>')
    box = "s => { const r = document.querySelector(s).getBoundingClientRect(); return [r.top, r.left, r.bottom, r.width]; }"
    for width in WIDTHS:
        page = page_for(browser, body, width)
        try:
            closed = page.evaluate(box, '.disclosure--flat > summary')
            page.click('.disclosure--flat > summary')
            opened = page.evaluate(box, '.disclosure--flat > summary')
            panel = page.evaluate(box, '.disclosure--flat > .disclosure-panel')
            later = page.evaluate(box, '.form-actions > button:last-child')
            assert abs(opened[0] - closed[0]) <= 1 and abs(opened[1] - closed[1]) <= 1, (width, closed, opened)
            assert panel[0] >= max(opened[2], later[2]), (width, opened, panel, later)  # below the whole row
        finally:
            page.close()


def test_macros_render_toast_field_and_filter_disclosure():
    assert 'id="request-feedback"' in render('toast', '{{ toast() }}') and 'hidden' in render('toast', '{{ toast() }}')
    field = render('field', '{% call field("Name", "n", hint="Shown on the list") %}<input id="n">{% endcall %}')
    assert '<label for="n">Name</label>' in field and 'class="hint"' in field and field.count('<input id="n">') == 1
    filters = render('filter_disclosure', '{% set search %}<input name="q">{% endset %}{% call filter_disclosure(3, search, attrs={"hx-get": "/x"}) %}<select></select>{% endcall %}')
    assert 'Filters &amp; sort</span>' in filters and '(3)' in filters and 'hx-get="/x"' in filters and filters.index('name="q"') < filters.index('<details')
    assert 'data-disclosure-close' not in filters and '(0)' not in render('filter_disclosure', '{% call filter_disclosure(0) %}x{% endcall %}') and 'id="fc"' in render('filter_disclosure', '{% call filter_disclosure(1, count_id="fc") %}x{% endcall %}')


def test_lint_reports_each_class_of_defect(browser):
    """The lint is only worth running if it fails on the defects it names."""
    body = ('<div class="stack"><p style="margin:12px 0" id="m">spaced by a margin</p><span>x</span></div>'
            '<div id="empty" style="padding:12px;border:1px solid #ccc"></div>'
            '<div style="width:900px;height:10px" id="wide"></div>'
            '<a id="tiny" href="#" style="display:block;height:20px;width:80px">tiny link</a>'
            '<div style="height:30px"></div><div style="margin-top:40px;height:10px" id="gap"></div>')
    page = page_for(browser, body, 375, touch=True)
    try:
        rules = {found['rule'] for found in lint(page, coarse=True)}
        assert {'margin-in-gap', 'empty-box', 'overflow-x', 'hit-area', 'block-gap'} <= rules, rules
    finally:
        page.close()


def svg(label, colour):
    return ('data:image/svg+xml,' + f"<svg xmlns='http://www.w3.org/2000/svg' width='400' height='300'>"
            f"<rect width='400' height='300' fill='%23{colour}'/><text x='20' y='60' font-size='40'>{label}</text></svg>")


def carousel_body(count=3):
    slides = ''.join(
        '{% call carousel_slide("' + svg(f'P{i}', 'ccddee') + '", "Photo ' + str(i) + '", full="' + svg(f'F{i}', 'ddeecc')
        + '") %}<p class="meta">Photo ' + str(i) + ' caption</p><form method="post" action="/x/' + str(i)
        + '"><button type="submit" class="secondary compact">Set as cover</button></form>{% endcall %}'
        for i in range(1, count + 1))
    return render('carousel, carousel_slide', '{% call carousel("photos", "Reference photos") %}' + slides + '{% endcall %}')


def test_carousel_macros_render_slides_with_an_inert_info_template():
    html = carousel_body(2)
    assert html.count('class="carousel-slide"') == 2 and 'data-carousel' in html
    assert html.count('<template class="carousel-info">') == 2 and 'aria-roledescription="carousel"' in html


def test_carousel_counter_thumbnails_and_step_buttons_follow_the_slide_in_view(browser):
    page = page_for(browser, carousel_body(3), 375)
    try:
        assert page.locator('.carousel-count').inner_text() == '1 / 3'
        assert page.locator('.carousel-thumb').count() == 3
        assert page.locator('[data-carousel-step="-1"]').is_disabled()
        page.click('[data-carousel-step="1"]')
        expect(page.locator('.carousel-count')).to_have_text('2 / 3')
        expect(page.locator('.carousel-thumb').nth(1)).to_have_attribute('aria-current', 'true')
        page.click('.carousel-thumb >> nth=2')
        expect(page.locator('.carousel-count')).to_have_text('3 / 3')
        assert page.locator('[data-carousel-step="1"]').is_disabled()
        left = page.evaluate("document.querySelector('.carousel-track').scrollLeft")
        assert left > 0
    finally:
        page.close()


def test_thumbnail_strip_centers_the_current_thumb_when_the_carousel_is_offset_from_the_page_edge(browser):
    """offsetLeft is relative to the offset parent, not the strip: a carousel in a right-hand column
    (a wide page) scrolled the strip by the column's x and clipped the first thumb."""
    page = page_for(browser, '<div style="margin-left:300px;width:400px">' + carousel_body(12) + '</div>', 1024)
    try:
        strip = page.locator('.carousel-thumbs').bounding_box()
        first = page.locator('.carousel-thumb').first.bounding_box()
        assert first['x'] >= strip['x'] - 0.5, (first, strip)
        page.click('.carousel-thumb >> nth=5')
        expect(page.locator('.carousel-count')).to_have_text('6 / 12')
        current = page.locator('.carousel-thumb[aria-current="true"]').bounding_box()
        assert abs((current['x'] + current['width'] / 2) - (strip['x'] + strip['width'] / 2)) < 2, (current, strip)
    finally:
        page.close()


def test_a_single_photo_gets_no_controls(browser):
    page = page_for(browser, carousel_body(1), 375)
    try:
        assert page.locator('.carousel-bar, .carousel-thumbs').count() == 0
    finally:
        page.close()


def test_lightbox_opens_on_tap_steps_with_keys_shows_the_caption_and_back_closes_it(browser):
    page = page_for(browser, carousel_body(3), 1024)
    try:
        start = page.evaluate('history.length')
        page.click('.carousel-slide >> nth=0 >> a')
        dialog = page.locator('dialog.lightbox')
        expect(dialog).to_be_visible()
        assert 'F1' in page.get_attribute('.lightbox-image', 'src')
        expect(dialog.locator('.lightbox-info .meta')).to_have_text('Photo 1 caption')
        assert dialog.locator('.lightbox-info form').count() == 1
        page.keyboard.press('ArrowRight')
        expect(dialog.locator('.lightbox-count')).to_have_text('2 / 3')
        expect(dialog.locator('.lightbox-info .meta')).to_have_text('Photo 2 caption')
        assert page.evaluate('history.length') == start + 1
        page.go_back()
        expect(dialog).to_be_hidden()
        expect(page.locator('.carousel-count')).to_have_text('2 / 3')
        page.click('.carousel-slide >> nth=1 >> a')
        page.keyboard.press('Escape')
        expect(dialog).to_be_hidden()
        page.wait_for_function('history.state === null')  # the close handler's history.back() lands after the dialog hides
        assert page.evaluate('history.length') == start + 1
    finally:
        page.close()


def test_lightbox_swipes_on_touch_and_closes_with_the_button(browser):
    page = page_for(browser, carousel_body(3), 375, touch=True)
    try:
        page.click('.carousel-slide >> nth=0 >> a')
        stage = page.locator('.lightbox-stage').bounding_box()
        page.mouse.move(stage['x'] + stage['width'] - 20, stage['y'] + 40)
        page.mouse.down()
        page.mouse.move(stage['x'] + 20, stage['y'] + 40, steps=5)
        page.mouse.up()
        expect(page.locator('.lightbox-count')).to_have_text('2 / 3')
        page.click('[data-lightbox-close]')
        expect(page.locator('dialog.lightbox')).to_be_hidden()
    finally:
        page.close()


@pytest.mark.parametrize('width', WIDTHS)
def test_carousel_and_lightbox_lint_clean(browser, width):
    page = page_for(browser, carousel_body(4), width, touch=width <= 600)
    try:
        assert_clean(page, coarse=width <= 600, label=f'{width}px carousel')
        page.click('.carousel-slide >> nth=0 >> a')
        assert_clean(page, coarse=width <= 600, label=f'{width}px lightbox')
    finally:
        page.close()


FIELDS = ('<input id="name" value="v"><textarea id="note">n</textarea><input type="checkbox" id="box">'
          '<input type="range" id="range"><input type="color" id="color">'
          '<select id="pick"><option>a</option><option>b</option></select>'
          '<select id="placeholder"><option disabled>Choose</option><option>a</option><option>b</option></select>'
          '<select id="grouped"><optgroup disabled label="Old"><option>x</option></optgroup><option>a</option></select>'
          '<select id="two"><option selected>a</option><option selected>b</option><option>c</option></select>'
          '<select id="closed"><option disabled>Nothing</option></select>')


def test_unsaved_input_is_false_on_an_untouched_page(browser):
    page = page_for(browser, FIELDS)
    try:
        page.wait_for_load_state('load')
        assert page.evaluate('ui.unsavedInput()') is False
    finally:
        page.close()


@pytest.mark.parametrize('change', [
    "document.getElementById('name').value = 'typed'",
    "note.value = 'typed'",
    "box.checked = true",
    "range.value = '10'",
    "color.value = '#112233'",
    "pick.selectedIndex = 1",
    "placeholder.selectedIndex = 2",
    "two.selectedIndex = 0",
])
def test_unsaved_input_sees_a_changed_field(browser, change):
    page = page_for(browser, FIELDS)
    try:
        page.wait_for_load_state('load')
        page.evaluate(change)
        assert page.evaluate('ui.unsavedInput()') is True
    finally:
        page.close()


LONG_TOAST = """(length) => {
    window.tapped = [];
    ui.notify('A note was not saved. You entered ' + 'word '.repeat(length / 5) + 'end.', {error: true, sticky: true,
        actions: [{label: 'Keep mine', onClick: () => tapped.push('keep')},
                  {label: 'Discard', secondary: true, onClick: () => tapped.push('discard')}]});
}"""

# True when every button of the toast is inside the viewport (above `bottom`) and is what a tap there reaches.
REACHABLE = """(bottom) => [...document.querySelectorAll('.toast button')].every((button) => {
    const box = button.getBoundingClientRect();
    return box.left >= 0 && box.right <= innerWidth && box.top >= 0 && box.bottom <= bottom
        && document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2) === button;
})"""


@pytest.mark.parametrize('width, height', [(320, 568), (320, 256), (375, 700), (1280, 700)])
def test_a_long_toast_scrolls_inside_itself_with_its_buttons_on_screen(browser, width, height):
    page = page_for(browser, '<h1>Title</h1>', width=width)
    try:
        page.set_viewport_size({'width': width, 'height': height})
        page.evaluate(LONG_TOAST, 5000)
        page.wait_for_timeout(250)  # the toast rises into place
        toast_box = page.locator('.toast').bounding_box()
        assert toast_box['y'] >= 0 and toast_box['y'] + toast_box['height'] <= height
        assert page.evaluate(REACHABLE, height)
        text = page.locator('.toast-text')
        assert text.evaluate('el => el.scrollHeight > el.clientHeight && el.scrollWidth <= el.clientWidth')
        assert text.bounding_box()['width'] >= 144  # 9rem: never a sliver beside the buttons
        text.hover()
        page.mouse.wheel(0, 100000)
        page.wait_for_function("(el => el.scrollTop + el.clientHeight >= el.scrollHeight - 1)(document.querySelector('.toast-text'))")
        assert page.evaluate('scrollY') == 0  # the page behind stays put
        page.get_by_role('button', name='Keep mine').click()
        assert page.evaluate('tapped') == ['keep']
    finally:
        page.close()


def test_a_long_toast_keeps_its_buttons_above_the_on_screen_keyboard(browser):
    page = page_for(browser, '<h1>Title</h1>', width=320)
    try:
        page.evaluate(LONG_TOAST, 5000)
        page.evaluate('''() => {
            Object.defineProperty(visualViewport, 'height', { get: () => innerHeight - 350, configurable: true });
            visualViewport.dispatchEvent(new Event('resize'));
        }''')
        page.wait_for_timeout(250)
        assert page.locator('.toast').bounding_box()['y'] >= 0
        assert page.evaluate(REACHABLE, 350)
    finally:
        page.close()


def test_a_short_toast_keeps_its_button_beside_the_text(browser):
    page = page_for(browser, '<h1>Title</h1>', width=320)
    try:
        page.evaluate("ui.notify('Skipped.', {undo: '/undo'})")
        text, button = page.locator('.toast-text').bounding_box(), page.get_by_role('button', name='Undo').bounding_box()
        assert button['y'] < text['y'] + text['height'] and button['x'] > text['x']
    finally:
        page.close()


def test_a_stack_of_toasts_taller_than_the_screen_shows_the_newest_and_scrolls_to_the_rest(browser):
    page = page_for(browser, '<h1>Title</h1>', width=320)
    try:
        page.set_viewport_size({'width': 320, 'height': 256})
        page.evaluate('''() => {
            window.tapped = [];
            for (const n of [1, 2, 3]) {
                ui.notify(`${n} ` + 'word '.repeat(1000), {error: true, actions: [{label: `Act ${n}`, onClick: () => tapped.push(n)}]});
            }
        }''')
        page.wait_for_timeout(250)
        newest = page.get_by_role('button', name='Act 3').bounding_box()
        assert newest['y'] >= 0 and newest['y'] + newest['height'] <= 256
        page.mouse.move(newest['x'] + newest['width'] / 2, newest['y'] + newest['height'] / 2)
        page.mouse.wheel(0, -100000)
        page.wait_for_function("document.getElementById('request-feedback').scrollTop === 0")
        page.mouse.wheel(0, 0)
        page.wait_for_timeout(250)
        oldest = page.locator('.toast').first.bounding_box()
        assert oldest['y'] >= 0
        page.get_by_role('button', name='Act 1').click()
        assert page.evaluate('tapped') == [1] and page.evaluate('scrollY') == 0
    finally:
        page.close()
