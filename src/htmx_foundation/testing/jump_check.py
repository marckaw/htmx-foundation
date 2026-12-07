"""Jump check: an interaction must not move what the user tapped.

Test-only; never served or precached.

`sweep(page, url)` loads a page on a phone-sized viewport and, one control at a time
(a fresh load each), scrolls the control to mid-screen, uses it, waits for htmx to
settle and measures where the control (or, if it was replaced, its id'd ancestor)
ended up. It covers the controls that change nothing on the server:

- in-page: every <summary>, every hx-get button or link, Done/Close buttons;
- round trips: every plain in-content link whose page offers a Cancel (or
  [data-return]) link back; the trip is link -> Cancel.

A spacer is put at the top of <main> on every load, so a control near the top of a
short page can still sit mid-screen and a landing at the top shows as a jump.
Controls of one kind (same tag, classes, text and route shape) are tried twice at most.
Returns a list of problem strings; `assert_no_jumps` raises with them.
"""
import re

from playwright.sync_api import TimeoutError as PlaywrightTimeout

TOLERANCE = 2
IN_PAGE = 'summary, :is(button, a, [role=button])[hx-get], [data-disclosure-close], [data-panel-close]'
RETURN_LINK = 'a[data-return], a:is(.button, [role=button]):text-matches("^\\\\s*(Cancel|Back)\\\\s*$", "i")'
FRESH_NAV = '[data-fresh-nav], .topbar, nav, .drawer'
# Links the sweep never follows: they end the session, leave the app or fetch a file.
SKIP_HREF = r'/(logout|login|google|oauth|connect|export|download|static)(/|\?|$)|\.(pdf|csv|json|xml|png|jpe?g|webp|zip)(\?|$)'
SPACER_JS = '''
document.addEventListener('DOMContentLoaded', () => {
  const main = document.querySelector('main');
  if (!main || document.getElementById('jump-check-spacer')) return;
  const spacer = document.createElement('div');
  spacer.id = 'jump-check-spacer';
  spacer.style.cssText = 'height:900px;flex:none';
  main.prepend(spacer);
  const tail = spacer.cloneNode();
  tail.id = 'jump-check-tail';
  main.append(tail);
});
window.__jumpInflight = 0;
document.addEventListener('htmx:beforeRequest', () => { window.__jumpInflight += 1; });
document.addEventListener('htmx:afterSettle', () => { window.__jumpInflight = Math.max(0, window.__jumpInflight - 1); });
document.addEventListener('htmx:afterRequest', (e) => { if (e.detail.failed) window.__jumpInflight = Math.max(0, window.__jumpInflight - 1); });
'''
# Tag the candidates in document order and describe them; the order is stable across reloads.
LIST_JS = '''([inPage, freshNav, skipHref]) => {
  const out = [];
  const kind = (el) => [el.tagName, el.className, (el.textContent || '').trim().slice(0, 30),
    (el.getAttribute('hx-get') || el.getAttribute('href') || '').replace(/\\d+/g, 'N')].join('|');
  const visible = (el) => (el.checkVisibility ? el.checkVisibility({ visibilityProperty: true }) : el.getClientRects().length > 0);
  document.querySelectorAll(inPage).forEach((el) => {
    if (visible(el) && !el.closest(freshNav) && !el.closest('[data-jump-ok]')) out.push({ type: 'in-page', kind: kind(el), index: out.length, el });
  });
  document.querySelectorAll('main a[href]').forEach((el) => {
    if (!visible(el) || el.closest(freshNav) || el.closest('[data-jump-ok]') || el.matches('[hx-get], [hx-post], [download], [target]:not([target=_self])')) return;
    const url = new URL(el.href, location.href);
    if (url.origin !== location.origin || new RegExp(skipHref, 'i').test(url.pathname + url.search)) return;
    if (url.pathname === location.pathname && url.search === location.search) return;
    out.push({ type: 'trip', kind: kind(el), index: out.length, el });
  });
  out.forEach((c, i) => c.el.setAttribute('data-jump-candidate', i));
  return out.map(({ type, kind, index }) => ({ type, kind, index }));
}'''
MARK_JS = '''(i) => {
  const el = document.querySelector(`[data-jump-candidate="${i}"]`);
  if (!el) return null;
  window.scrollBy(0, el.getBoundingClientRect().top - innerHeight / 2);
  const tops = {};
  for (let node = el; node && node !== document.body; node = node.parentElement) {
    if (node.id && !node.id.startsWith('jump-check')) tops[node.id] = node.getBoundingClientRect().top;
  }
  el.setAttribute('data-jump-probe', '');
  return { top: el.getBoundingClientRect().top, tops, label: (el.id ? '#' + el.id : el.tagName.toLowerCase()) + ' "' + (el.textContent || '').trim().slice(0, 40) + '"' };
}'''
MEASURE_JS = '''(tops) => {
  const probe = document.querySelector('[data-jump-probe]');
  if (probe && probe.getClientRects().length) return { via: 'control', top: probe.getBoundingClientRect().top };
  for (const id of Object.keys(tops)) {
    const el = document.getElementById(id);
    if (el && el.getClientRects().length) return { via: '#' + id, top: el.getBoundingClientRect().top, before: tops[id] };
  }
  return null;
}'''


def _load(page, url):
    page.goto(url)
    page.wait_for_load_state('load')


def _settle(page):
    page.wait_for_function('window.__jumpInflight === 0', timeout=10000)
    page.evaluate('new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)))')


def _shape(url):
    return re.sub(r'\d+', 'N', url)


def sweep(page, url, ignore=(), per_kind=2, limit=60, tolerance=TOLERANCE):
    """Return problems for the page at `url` (absolute). `ignore`: CSS selectors to skip."""
    if not getattr(page, '_jump_spacer', False):
        page.add_init_script(SPACER_JS)
        page._jump_spacer = True
    problems = []
    _load(page, url)
    for selector in ignore:
        page.evaluate("(s) => document.querySelectorAll(s).forEach((el) => el.setAttribute('data-jump-ok', ''))", selector)
    candidates = page.evaluate(LIST_JS, [IN_PAGE, FRESH_NAV, SKIP_HREF])
    seen = {}
    tried = 0
    for candidate in candidates:
        if seen.get(candidate['kind'], 0) >= per_kind or tried >= limit:
            continue
        seen[candidate['kind']] = seen.get(candidate['kind'], 0) + 1
        tried += 1
        _load(page, url)
        for selector in ignore:
            page.evaluate("(s) => document.querySelectorAll(s).forEach((el) => el.setAttribute('data-jump-ok', ''))", selector)
        page.evaluate(LIST_JS, [IN_PAGE, FRESH_NAV, SKIP_HREF])
        mark = page.evaluate(MARK_JS, candidate['index'])
        if not mark:
            continue
        where = f"{_shape(url)} {candidate['type']} {mark['label']}"
        probe = page.locator('[data-jump-probe]')
        if candidate['type'] == 'in-page':
            before_url = page.url
            probe.click()
            _settle(page)
            if page.url.split('#')[0] != before_url.split('#')[0]:
                continue  # it navigated (hx-push-url): a new view, not a jump
        else:
            before_url = page.url
            probe.click()
            try:
                page.wait_for_url(lambda now: now != before_url, timeout=5000)
            except PlaywrightTimeout:
                pass
            if page.url == before_url:  # an app script kept it in the page (a panel): measure it there
                _settle(page)
                after = page.evaluate(MEASURE_JS, mark['tops'])
                if after is not None:
                    before = mark['top'] if after['via'] == 'control' else after['before']
                    if abs(after['top'] - before) > tolerance:
                        problems.append(f"{where}: moved {after['top'] - before:+.0f}px (measured on {after['via']})")
                continue
            page.wait_for_load_state('load')
            back = page.locator(RETURN_LINK).first
            if not back.count():
                continue  # no Cancel back to the list: not a round trip
            with page.expect_navigation():
                back.click()
            page.wait_for_load_state('load')
            _settle(page)
            if _shape(page.url.split('#')[0]) != _shape(url.split('#')[0]):
                continue  # Cancel goes somewhere else (a detail page)
            # the probe attribute is gone after a navigation; find the control again by its candidate index
            page.evaluate(LIST_JS, [IN_PAGE, FRESH_NAV, SKIP_HREF])
            page.evaluate("(i) => document.querySelector(`[data-jump-candidate=\"${i}\"]`)?.setAttribute('data-jump-probe', '')", candidate['index'])
        after = page.evaluate(MEASURE_JS, mark['tops'])
        if after is None:
            continue  # the control and every id'd ancestor are gone (a removed row)
        before = mark['top'] if after['via'] == 'control' else after['before']
        if abs(after['top'] - before) > tolerance:
            problems.append(f"{where}: moved {after['top'] - before:+.0f}px (measured on {after['via']})")
    return problems


def assert_no_jumps(page, urls, ignore=(), label=''):
    problems = []
    for url in urls:
        problems += sweep(page, url, ignore)
    assert not problems, f'{label} jumps:\n' + '\n'.join(problems[:30])
