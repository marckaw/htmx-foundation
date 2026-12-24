"""Wiring for a FastAPI (Starlette) app: the static mount and the Jinja environment."""
from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from os import PathLike

from jinja2 import ChoiceLoader, FileSystemLoader
from markupsafe import Markup, escape
from starlette.responses import FileResponse, Response
from starlette.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from .assets import SCRIPTS, STYLESHEET, TEMPLATE_DIR, asset_url

DEFAULT_SHELL = {
    "app_name": "App",
    "theme_color": "#ffffff",
    "manifest_url": "/manifest.json",
    "icon_url": "/static/icons/icon-192.png",
    "htmx_url": "/static/js/htmx.min.js",
    "home_url": "/",
    "logout_url": "/logout",
}


# A browser must ask before reusing a manifest: a copy kept without asking installs old icons.
_MANIFEST_HEADERS = {"Cache-Control": "no-cache"}


class _StaticFiles(StaticFiles):
    def file_response(self, full_path, stat_result, scope, status_code: int = 200) -> Response:
        response = super().file_response(full_path, stat_result, scope, status_code)  # the file, or a 304
        name = os.path.basename(scope["path"])  # the requested name: `full_path` has symlinks resolved
        if name == "manifest.json" or name.endswith(".webmanifest"):
            response.headers.update(_MANIFEST_HEADERS)
        return response


def manifest_response(path: str | PathLike[str]) -> FileResponse:
    """The web app manifest, for an app that serves it from a route of its own (`/manifest.json`)."""
    return FileResponse(path, media_type="application/manifest+json", headers=_MANIFEST_HEADERS)


def session_signed_in(request) -> bool:
    """The default sign-in test: the session's `authenticated` key. Signed out when the app has no session."""
    scope = getattr(request, "scope", None)
    if scope is not None and "session" not in scope:
        return False
    return bool(request.session.get("authenticated"))


def static_files(directory: str | PathLike[str]) -> StaticFiles:
    """A `StaticFiles` app for the app's own directory that falls back to the packaged files.

    The app's directory is searched first, so a file of the same name in it shadows the packaged one (`htmx-foundation
    check` reports that). Asset URLs stay `/static/css/foundation.css` and `/static/js/ui.js`. A manifest
    (`manifest.json`, `*.webmanifest`) is sent with `Cache-Control: no-cache`.
    """
    return _StaticFiles(directory=directory, packages=[("htmx_foundation", "static")])


def configure_templates(templates: Jinja2Templates, shell: Mapping[str, str] | None = None, *,
                        signed_in: Callable[..., bool] = session_signed_in) -> Jinja2Templates:
    """Add the packaged templates and the shell globals to `templates`; returns it.

    App templates are searched first, then the package's, so `{% from "ui/components.html" import ... %}` and
    `{% extends "htmx_foundation/shell.html" %}` work. `shell` overrides `DEFAULT_SHELL` (unknown keys are an error).
    `signed_in(request)` decides whether the shell shows the navigation and the log-out button; the default reads the
    session's `authenticated` key. The globals are `shell`, `shell_signed_in`, `foundation_version`,
    `foundation_asset(path)` and `foundation_assets(kind)`.
    """
    from . import __version__

    values = dict(DEFAULT_SHELL)
    for key, value in (shell or {}).items():
        if key not in DEFAULT_SHELL:
            raise ValueError(f"unknown shell key {key!r}; known keys: {', '.join(DEFAULT_SHELL)}")
        values[key] = value

    env = templates.env
    package_loader = FileSystemLoader(TEMPLATE_DIR)
    loader = env.loader
    already = isinstance(loader, ChoiceLoader) and any(
        isinstance(member, FileSystemLoader) and member.searchpath == package_loader.searchpath
        for member in loader.loaders
    )
    if not already:
        env.loader = ChoiceLoader([loader, package_loader] if loader is not None else [package_loader])

    def foundation_asset(path: str) -> str:
        return asset_url(path, __version__)

    def foundation_assets(kind: str = "all") -> Markup:
        """The `<link>` and `<script>` tags for the packaged files at the installed version.

        `kind` is `"css"`, `"js"` or `"all"` (stylesheet first).
        """
        if kind not in ("all", "css", "js"):
            raise ValueError("kind must be 'all', 'css' or 'js'")
        tags = []
        if kind in ("all", "css"):
            tags.append(f'<link rel="stylesheet" href="{escape(foundation_asset(STYLESHEET))}">')
        if kind in ("all", "js"):
            tags.extend(
                f'<script src="{escape(foundation_asset(path))}"{" defer" if deferred else ""}></script>'
                for path, deferred in SCRIPTS
            )
        return Markup("\n".join(tags))

    env.globals.update(
        shell=values,
        shell_signed_in=signed_in,
        foundation_version=__version__,
        foundation_asset=foundation_asset,
        foundation_assets=foundation_assets,
    )
    return templates
