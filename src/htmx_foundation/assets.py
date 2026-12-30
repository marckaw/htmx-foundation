"""Where the packaged files live and how their URLs are written."""
from __future__ import annotations

from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
STATIC_DIR = PACKAGE_DIR / "static"
TEMPLATE_DIR = PACKAGE_DIR / "templates"

STYLESHEET = "css/foundation.css"
# (path under static/, deferred). The order is the shell's: the two scripts every page needs run at once, the rest
# wait for the document.
SCRIPTS = (
    ("js/pwa-register.js", False),
    ("js/menu.js", False),
    ("js/ui.js", True),
    ("js/saving.js", True),
    ("js/combobox.js", True),
    ("js/carousel.js", True),
)

# Loaded by a service worker through importScripts, never by a page.
WORKER_SCRIPTS = ("js/sw-pages.js",)

# Opened as a page of its own (saving.js ends a "Log in" there), never loaded by one.
PAGES = ("logged-in.html",)


def static_paths() -> list[str]:
    """Every packaged static file as a path under `static/`, sorted (for example `css/foundation.css`)."""
    return sorted(path.relative_to(STATIC_DIR).as_posix() for path in STATIC_DIR.rglob("*") if path.is_file())


def template_paths() -> list[str]:
    """Every packaged template as a path under `templates/`, sorted."""
    return sorted(path.relative_to(TEMPLATE_DIR).as_posix() for path in TEMPLATE_DIR.rglob("*") if path.is_file())


def asset_url(path: str, version: str) -> str:
    """The URL a page uses for a packaged static file: `/static/<path>?v=<version>`."""
    return f"/static/{path.removeprefix('static/')}?v={version}"
