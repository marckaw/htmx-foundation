"""Playwright helper around `layout_lint.js`, the whitespace and touch-target lint.

Needs no Playwright import: it only calls `page.evaluate`, so any Playwright page works.
"""
from __future__ import annotations

from pathlib import Path

SCRIPT = Path(__file__).with_name("layout_lint.js")


def script_text() -> str:
    """The lint script's source, for `page.add_init_script` or `page.evaluate`."""
    return SCRIPT.read_text()


def lint(page, coarse: bool = False, ignore=()) -> list[dict]:
    """Return `[{rule, node, detail}]` violations for the page as currently rendered."""
    page.evaluate(script_text())
    return page.evaluate("([coarse, ignore]) => window.foundationLint({coarse, ignore})", [coarse, list(ignore)])


def assert_clean(page, coarse: bool = False, ignore=(), label: str = "") -> None:
    found = lint(page, coarse, ignore)
    assert not found, f"{label} layout lint: " + "; ".join(
        f"{v['rule']} {v['node']}: {v['detail']}" for v in found[:12]
    )
