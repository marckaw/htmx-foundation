"""`check` and `adopt` must be atomic, repeatable and cache-safe."""
import subprocess
import sys

import pytest

from htmx_foundation import __version__, assets, cli

GIT = ["git", "-c", "user.email=test@" + "example.invalid", "-c", "user.name=Test"]


def old_worker(version="0.0.1", entries=("css/foundation.css", "js/menu.js", "js/pwa-register.js")):
    urls = "".join(f"  '/static/{path}?v={version}',\n" for path in entries)
    return f"const CACHE_NAME = 'demo-shell-v1';\nconst SHELL_ASSETS = [\n{urls}];\n"


class App:
    def __init__(self, root):
        self.root = root
        self.templates = root / "app/templates"
        self.static = root / "app/static"
        self.worker = self.static / "js/sw.js"
        self.page = self.templates / "page.html"
        self.templates.mkdir(parents=True)
        self.worker.parent.mkdir(parents=True)
        self.worker.write_text(old_worker())
        self.page.write_text('<link rel="stylesheet" href="/static/css/foundation.css?v=0.0.1">\n'
                             '<script src="/static/js/menu.js?v=0.0.1"></script>\n')
        self.git("init", "-q")
        self.commit("fixture")

    def git(self, *args):
        return subprocess.run([*GIT, "-C", str(self.root), *args], check=True, capture_output=True)

    def commit(self, message="change"):
        self.git("add", "-A")
        self.git("commit", "-qm", message)

    def check(self):
        return cli.check_app(self.root, self.worker, self.templates, self.static)

    def adopt(self):
        return cli.adopt_app(self.root, self.worker, self.templates)

    def run(self, command, *extra):
        return cli.main([command, str(self.root), "--worker", "app/static/js/sw.js", *extra])


@pytest.fixture
def app(tmp_path):
    return App(tmp_path / "demo")


def test_adopt_rewrites_urls_adds_precache_entries_and_bumps_once(app):
    assert app.adopt() == []
    worker = app.worker.read_text()
    assert "demo-shell-v2" in worker
    for path in assets.static_paths():
        assert f"/static/{path}?v={__version__}" in worker, path
    assert f"/static/css/foundation.css?v={__version__}" in app.page.read_text()
    assert "?v=0.0.1" not in worker + app.page.read_text()
    assert app.check() == []


def test_adopt_again_changes_nothing(app):
    app.adopt()
    app.commit("adopt")
    before = app.worker.read_bytes()
    assert app.adopt() == []
    assert app.worker.read_bytes() == before
    assert app.git("status", "--porcelain").stdout == b""


def test_a_template_only_change_still_bumps_the_cache(app):
    app.adopt()
    app.commit("adopt")
    app.page.write_text(app.page.read_text().replace(f"?v={__version__}", "?v=0.0.1"))
    app.commit("stale page")
    assert app.adopt() == []
    assert "demo-shell-v3" in app.worker.read_text()


def test_a_dirty_file_refuses_the_whole_adoption(app):
    app.page.write_text(app.page.read_text() + "<!-- local -->")
    before = app.worker.read_bytes()
    errors = app.adopt()
    assert any("refusing to overwrite uncommitted app/templates/page.html" in error for error in errors)
    assert app.worker.read_bytes() == before


def test_a_dirty_worker_refuses_the_whole_adoption(app):
    app.worker.write_text(app.worker.read_text() + "// local\n")
    page = app.page.read_bytes()
    errors = app.adopt()
    assert any("refusing" in error and "sw.js" in error for error in errors)
    assert app.page.read_bytes() == page


def test_an_untracked_target_directory_is_refused(tmp_path):
    root = tmp_path / "plain"
    app = App.__new__(App)
    app.root, app.templates = root, root / "app/templates"
    app.static, app.worker = root / "app/static", root / "app/static/js/sw.js"
    app.templates.mkdir(parents=True)
    app.worker.parent.mkdir(parents=True)
    app.worker.write_text(old_worker())
    (app.templates / "page.html").write_text('<script src="/static/js/menu.js?v=0.0.1"></script>')
    with pytest.raises(ValueError, match="cannot inspect git state"):
        app.adopt()


def test_check_reports_stale_urls_and_a_missing_precache_entry(app):
    app.adopt()
    app.page.write_text(app.page.read_text().replace(f"menu.js?v={__version__}", "menu.js?v=0.0.1"))
    app.worker.write_text(app.worker.read_text().replace(f"  '/static/js/ui.js?v={__version__}',\n", ""))
    errors = app.check()
    assert any("expected v" + __version__ in error and "js/menu.js" in error for error in errors)
    assert any("no service-worker precache reference for js/ui.js" in error for error in errors)


def test_the_importscripts_url_is_checked_and_rewritten(app):
    app.worker.write_text('importScripts("/static/js/sw-pages.js?v=0.0.1");\n' + old_worker())
    app.commit("import")
    assert any("js/sw-pages.js at v0.0.1" in error for error in app.check())
    assert app.adopt() == []
    assert f'importScripts("/static/js/sw-pages.js?v={__version__}");' in app.worker.read_text()
    assert app.check() == []


def test_check_reports_a_missing_worker_and_a_missing_cache_declaration(app):
    app.adopt()
    app.worker.write_text(app.worker.read_text().replace("const CACHE_NAME", "const NAME"))
    assert any("cannot find a VERSION or CACHE_NAME" in error for error in app.check())
    app.worker.unlink()
    assert any("service worker is missing" in error for error in app.check())


def test_check_reports_a_missing_app_directory(tmp_path):
    errors = cli.check_app(tmp_path / "none", tmp_path / "none/sw.js", tmp_path / "none/t", tmp_path / "none/s")
    assert errors == [f"none: app directory not found at {tmp_path / 'none'}"]


def test_a_copied_static_file_shadows_the_package_and_is_an_error(app):
    app.adopt()
    copy = app.static / "css/foundation.css"
    copy.parent.mkdir(parents=True)
    copy.write_text("/* old copy */")
    errors = app.check()
    assert len(errors) == 1
    assert "shadows the packaged static/css/foundation.css" in errors[0]


def test_a_copied_template_shadows_the_package_and_is_an_error(app):
    app.adopt()
    (app.templates / "ui").mkdir()
    (app.templates / "ui/components.html").write_text("{# old copy #}")
    (app.templates / "htmx_foundation").mkdir()
    (app.templates / "htmx_foundation/shell.html").write_text("{# old shell #}")
    errors = app.check()
    assert len(errors) == 2
    assert all("shadows the packaged templates/" in error for error in errors)


def test_adopt_with_no_precache_array_changes_nothing(app):
    app.worker.write_text("const CACHE_NAME = 'demo-shell-v1';\n")
    app.commit("no array")
    page = app.page.read_bytes()
    errors = app.adopt()
    assert errors and "PRECACHE_URLS or SHELL_ASSETS" in errors[0]
    assert app.page.read_bytes() == page


def test_adopt_needs_a_cache_declaration(app):
    app.worker.write_text(app.worker.read_text().replace("const CACHE_NAME", "const NAME"))
    app.commit("no cache")
    assert any("cannot find a VERSION or CACHE_NAME" in error for error in app.adopt())


def test_precache_array_may_be_named_precache_urls(app):
    app.worker.write_text(old_worker().replace("SHELL_ASSETS", "PRECACHE_URLS"))
    app.commit("renamed")
    assert app.adopt() == []
    assert app.check() == []


def test_version_constant_worker_is_bumped(app):
    app.worker.write_text(old_worker().replace("const CACHE_NAME = 'demo-shell-v1';", "const VERSION = 'v7';"))
    app.commit("version const")
    assert app.adopt() == []
    assert "const VERSION = 'v8';" in app.worker.read_text()


def test_increment_cache_version():
    assert cli.increment_cache_version("const CACHE_NAME = 'a-v9';\n") == "const CACHE_NAME = 'a-v10';\n"
    assert cli.increment_cache_version("  const VERSION = \"v1\"; // x\n") == "  const VERSION = \"v2\"; // x\n"
    with pytest.raises(ValueError):
        cli.increment_cache_version("const NAME = 'x';")


def test_replace_asset_urls_only_touches_packaged_files():
    text = ('<script src="/static/js/ui.js?v=0.0.1"></script>'
            '<script src="/static/js/app.js?v=0.0.1"></script><img src="/static/js/ui.js">')
    result = cli.replace_asset_urls(text, "9.9")
    assert "/static/js/ui.js?v=9.9" in result
    assert "/static/js/app.js?v=0.0.1" in result
    assert '<img src="/static/js/ui.js">' in result


def test_command_line_check_then_adopt_then_check(app, capsys):
    assert app.run("check") == 1
    assert "ERROR:" in capsys.readouterr().err
    assert app.run("adopt") == 0
    assert f"OK: demo matches htmx-foundation v{__version__}" in capsys.readouterr().out
    app.commit("adopt")
    assert app.run("check") == 0


def test_command_line_adopt_reports_a_shadowing_file_after_adopting(app, capsys):
    copy = app.static / "js/ui.js"
    copy.write_text("// old copy")
    app.commit("copy")
    assert app.run("adopt") == 1
    assert "shadows the packaged static/js/ui.js" in capsys.readouterr().err
    assert "demo-shell-v2" in app.worker.read_text()


def test_command_line_options_name_other_directories(tmp_path, capsys):
    root = tmp_path / "other"
    (root / "views").mkdir(parents=True)
    (root / "web").mkdir()
    (root / "sw.js").write_text(old_worker())
    (root / "views/p.html").write_text('<script src="/static/js/ui.js?v=0.0.1"></script>')
    (root / "web").joinpath("x.txt").write_text("")
    for command in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "x"]):
        subprocess.run([*GIT, "-C", str(root), *command], check=True, capture_output=True)
    argv = [str(root), "--worker", "sw.js", "--templates", "views", "--static", "web"]
    assert cli.main(["adopt", *argv]) == 0
    assert cli.main(["check", *argv]) == 0
    assert "?v=0.0.1" not in (root / "views/p.html").read_text()


def test_version_flag(capsys):
    with pytest.raises(SystemExit) as stop:
        cli.main(["--version"])
    assert stop.value.code == 0
    assert capsys.readouterr().out.strip() == f"htmx-foundation {__version__}"


def test_the_module_runs_as_a_script():
    result = subprocess.run([sys.executable, "-m", "htmx_foundation.cli", "--version"],
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0
    assert __version__ in result.stdout


def test_check_reports_a_file_the_package_no_longer_has(app):
    app.adopt()
    app.page.write_text(app.page.read_text() + f'<script src="/static/js/write-queue.js?v={__version__}"></script>\n')
    app.worker.write_text(app.worker.read_text() + "// '/static/js/outbox-sync.js?v=0.15.0'\n")
    errors = app.check()
    assert any("app/templates/page.html names static/js/write-queue.js" in error for error in errors), errors
    assert any("sw.js names static/js/outbox-sync.js" in error for error in errors), errors


def test_an_apps_own_file_of_a_removed_name_is_not_an_error(app):
    app.adopt()
    (app.static / "js/write-queue.js").write_text("// the app's own\n")
    app.page.write_text(app.page.read_text() + '<script src="/static/js/write-queue.js"></script>\n')
    assert app.check() == []
