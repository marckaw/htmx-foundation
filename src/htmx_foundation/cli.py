"""The `htmx-foundation` command: check an app against the installed package, and adopt a new version.

An app serves the foundation from the package (`static_files`, `configure_templates`), so nothing is copied. What can
go stale is the app's own text: hard-coded asset URLs in templates, and the service worker's precache list and cache
version. `check` reports those, and `adopt` fixes them.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

from . import __version__
from .assets import asset_url, static_paths, template_paths

# Packaged files that a release has taken out. A precache entry that names one answers 404 and the worker never installs.
REMOVED_FILES = ("js/write-queue.js", "js/outbox-sync.js")
PRECACHE_ARRAY = re.compile(r"(const (?:PRECACHE_URLS|SHELL_ASSETS) = \[)")


def url_pattern(path: str) -> re.Pattern[str]:
    """Matches a packaged file's URL at any version; group 1 is the version."""
    return re.compile(re.escape(asset_url(path, "")) + r"([^\"'\s<]+)")


def cache_version_pattern(text: str) -> re.Pattern[str]:
    """The service worker's cache version line: `const VERSION = "v3";` or `const CACHE_NAME = "name-v3";`."""
    if re.search(r"^\s*const VERSION\s*=", text, re.MULTILINE):
        return re.compile(r"(?m)^(\s*const VERSION\s*=\s*[\"']v)(\d+)([\"'];.*)$")
    return re.compile(r"(?m)^(\s*const CACHE_NAME\s*=\s*[\"'][^\"']*-v)(\d+)([\"'];.*)$")


def app_templates(templates_dir: Path) -> list[Path]:
    return sorted(templates_dir.rglob("*.html")) if templates_dir.is_dir() else []


def validate_structure(label: str, worker: Path, precache: bool = True) -> list[str]:
    """The worker exists, declares a cache version and (with `precache`) lists every packaged static file."""
    if not worker.is_file():
        return [f"{label}: service worker is missing: {worker}"]
    text = worker.read_text()
    errors = []
    if precache:
        errors += [f"{label}: no service-worker precache reference for {path}"
                   for path in static_paths() if not url_pattern(path).search(text)]
    if not cache_version_pattern(text).search(text):
        errors.append(f"{label}: cannot find a VERSION or CACHE_NAME cache declaration")
    return errors


def shadowed(label: str, templates_dir: Path, static_dir: Path) -> list[str]:
    """Files in the app that hide a packaged file, because the app's own directories are searched first."""
    errors = [f"{label}: {static_dir / path} shadows the packaged static/{path}; delete it"
              for path in static_paths() if (static_dir / path).exists()]
    errors += [f"{label}: {templates_dir / path} shadows the packaged templates/{path}; delete it"
               for path in template_paths() if (templates_dir / path).exists()]
    return errors


def stale_urls(label: str, root: Path, files: list[Path], version: str = __version__) -> list[str]:
    errors = []
    for file in files:
        if not file.is_file():
            continue
        text = file.read_text()
        for path in static_paths():
            versions = {match.group(1) for match in url_pattern(path).finditer(text)}
            if versions and versions != {version}:
                errors.append(f"{label}: {file.relative_to(root)} references {path} at "
                              f"v{', v'.join(sorted(versions))}, expected v{version}")
    return errors


def removed_files(label: str, root: Path, files: list[Path], static_dir: Path) -> list[str]:
    errors = []
    for file in files:
        if not file.is_file():
            continue
        text = file.read_text()
        errors += [f"{label}: {file.relative_to(root)} names static/{path}, which the package no longer has; remove it"
                   for path in REMOVED_FILES if f"/static/{path}" in text and not (static_dir / path).exists()]
    return errors


def check_app(root: Path, worker: Path, templates: Path, static: Path) -> list[str]:
    label = root.name
    if not root.is_dir():
        return [f"{label}: app directory not found at {root}"]
    errors = validate_structure(label, worker)
    errors += stale_urls(label, root, app_templates(templates) + [worker])
    errors += removed_files(label, root, app_templates(templates) + [worker], static)
    errors += shadowed(label, templates, static)
    return errors


def replace_asset_urls(text: str, version: str = __version__) -> str:
    for path in static_paths():
        text = url_pattern(path).sub(lambda _match, path=path: asset_url(path, version), text)
    return text


def increment_cache_version(text: str) -> str:
    pattern = cache_version_pattern(text)

    def replace(match: re.Match[str]) -> str:
        return f"{match.group(1)}{int(match.group(2)) + 1}{match.group(3)}"

    updated, count = pattern.subn(replace, text, count=1)
    if count != 1:
        raise ValueError("cannot increment cache version")
    return updated


def is_dirty(root: Path, path: Path) -> bool:
    result = subprocess.run(
        ["git", "-C", str(root), "status", "--porcelain", "--", str(path.relative_to(root))],
        check=False, capture_output=True, text=True,
    )
    if result.returncode:
        raise ValueError(f"cannot inspect git state for {root}: {result.stderr.strip()}")
    return bool(result.stdout.strip())


def adopt_app(root: Path, worker: Path, templates: Path, version: str = __version__) -> list[str]:
    """Bring the app's text to `version`; write nothing unless the whole change can be made."""
    label = root.name
    errors = validate_structure(label, worker, precache=False)
    if errors:
        return errors

    # Preflight everything before writing anything.
    updates: dict[Path, str] = {}
    for path in app_templates(templates):
        current = path.read_text()
        updated = replace_asset_urls(current, version)
        if updated != current:
            updates[path] = updated

    current_worker = worker.read_text()
    updated_worker = replace_asset_urls(current_worker, version)
    for path in static_paths():
        if not url_pattern(path).search(updated_worker):
            updated_worker, count = PRECACHE_ARRAY.subn(
                lambda m, path=path: m.group(0) + f"\n  '{asset_url(path, version)}',", updated_worker, count=1)
            if count != 1:
                return [f"{label}: cannot find the PRECACHE_URLS or SHELL_ASSETS array in {worker.name}"]
    if updates or updated_worker != current_worker:
        # Any changed page or asset URL invalidates what the worker cached: bump the cache version once.
        updated_worker = increment_cache_version(updated_worker)
    if updated_worker != current_worker:
        updates[worker] = updated_worker

    for path in updates:
        if is_dirty(root, path):
            return [f"{label}: refusing to overwrite uncommitted {path.relative_to(root)}"]
    for path, content in updates.items():
        path.write_text(content)
    return []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="htmx-foundation", description=__doc__.split("\n\n")[0])
    parser.add_argument("--version", action="version", version=f"htmx-foundation {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (("check", "report stale URLs, a stale worker and shadowing files"),
                            ("adopt", "rewrite URLs to the installed version, fix the precache list, bump the cache")):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("app_dir", type=Path, help="the app's root directory")
        command.add_argument("--worker", type=Path, required=True,
                             help="the service worker file, relative to the app directory")
        command.add_argument("--templates", type=Path, default=Path("app/templates"),
                             help="the app's template directory, relative to the app directory (default app/templates)")
        command.add_argument("--static", type=Path, default=Path("app/static"),
                             help="the app's static directory, relative to the app directory (default app/static)")
    args = parser.parse_args(argv)

    root = args.app_dir.resolve()
    worker, templates, static = (root / args.worker, root / args.templates, root / args.static)
    try:
        errors = adopt_app(root, worker, templates) if args.command == "adopt" else []
        if not errors:
            errors = check_app(root, worker, templates, static)
    except ValueError as exc:
        errors = [str(exc)]
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print(f"OK: {root.name} matches htmx-foundation v{__version__}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
