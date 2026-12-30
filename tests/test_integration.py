from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from starlette.templating import Jinja2Templates

import htmx_foundation
from htmx_foundation import assets, configure_templates, manifest_response, static_files


@pytest.fixture
def static_dir(tmp_path):
    directory = tmp_path / "static"
    directory.mkdir()
    return directory


@pytest.fixture
def client(static_dir):
    app = FastAPI()
    app.mount("/static", static_files(static_dir), name="static")
    return TestClient(app)


def test_packaged_files_are_served_from_an_empty_static_dir(client):
    response = client.get("/static/js/ui.js")
    assert response.status_code == 200
    assert response.content == (assets.STATIC_DIR / "js/ui.js").read_bytes()
    assert client.get("/static/css/foundation.css").status_code == 200
    assert client.get("/static/logged-in.html").headers["content-type"].startswith("text/html")


def test_every_packaged_file_is_served(client):
    for path in assets.static_paths():
        assert client.get(f"/static/{path}").status_code == 200, path


def test_the_apps_own_file_wins(client, static_dir):
    (static_dir / "js").mkdir()
    (static_dir / "js/ui.js").write_text("// local\n")
    assert client.get("/static/js/ui.js").text == "// local\n"
    assert client.get("/static/js/menu.js").status_code == 200


def test_unknown_file_is_a_404(client):
    assert client.get("/static/js/nope.js").status_code == 404


@pytest.mark.parametrize("name", ["manifest.json", "app.webmanifest"])
def test_a_manifest_is_revalidated_on_every_use(client, static_dir, name):
    (static_dir / name).write_text("{}")
    first = client.get(f"/static/{name}")
    assert first.headers["cache-control"] == "no-cache"
    again = client.get(f"/static/{name}", headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304 and again.headers["cache-control"] == "no-cache"
    assert "cache-control" not in client.get("/static/js/ui.js").headers


def test_a_symlinked_manifest_is_known_by_its_requested_name(client, static_dir):
    (static_dir / "manifest.prod.json").write_text("{}")
    (static_dir / "manifest.json").symlink_to("manifest.prod.json")
    assert client.get("/static/manifest.json").headers["cache-control"] == "no-cache"


def test_manifest_response_for_an_apps_own_route(static_dir):
    (static_dir / "manifest.json").write_text("{}")
    app = FastAPI()
    app.get("/manifest.json")(lambda: manifest_response(static_dir / "manifest.json"))
    response = TestClient(app).get("/manifest.json")
    assert response.headers["content-type"] == "application/manifest+json"
    assert response.headers["cache-control"] == "no-cache"


@pytest.fixture
def templates(tmp_path):
    directory = tmp_path / "templates"
    directory.mkdir()
    (directory / "page.html").write_text(
        '{% from "ui/components.html" import notice %}{{ notice("hello") }}|{{ foundation_asset("js/ui.js") }}')
    (directory / "home.html").write_text(
        '{% extends "htmx_foundation/shell.html" %}{% block nav_links %}<a href="/x">X</a>{% endblock %}'
        '{% block content %}<p>body</p>{% endblock %}')
    return configure_templates(Jinja2Templates(directory=directory), {"app_name": "Demo", "theme_color": "#123456"})


def render(templates, name, authenticated=False):
    request = SimpleNamespace(session={"authenticated": authenticated})
    return templates.env.get_template(name).render(request=request)


def test_components_import_works_from_an_app_template(templates):
    text = render(templates, "page.html")
    assert "hello" in text
    assert text.endswith(f"/static/js/ui.js?v={htmx_foundation.__version__}")


def test_foundation_asset_and_version_globals(templates):
    assert templates.env.globals["foundation_version"] == htmx_foundation.__version__
    assert templates.env.globals["foundation_asset"]("css/foundation.css") == (
        f"/static/css/foundation.css?v={htmx_foundation.__version__}")


def test_foundation_assets_lists_every_packaged_script_and_the_stylesheet(templates):
    tags = templates.env.globals["foundation_assets"]()
    version = htmx_foundation.__version__
    for path in assets.static_paths():
        assert (f'"/static/{path}?v={version}"' in tags) == (path not in assets.WORKER_SCRIPTS + assets.PAGES), path
    assert tags.index("foundation.css") < tags.index("pwa-register.js")
    assert '<script src="/static/js/ui.js?v=%s" defer>' % version in tags
    assert '<script src="/static/js/menu.js?v=%s">' % version in tags
    assert "<script" not in templates.env.globals["foundation_assets"]("css")
    assert "<link" not in templates.env.globals["foundation_assets"]("js")
    with pytest.raises(ValueError):
        templates.env.globals["foundation_assets"]("img")


def test_the_scripts_list_covers_every_packaged_js_file():
    listed = {path for path, _deferred in assets.SCRIPTS}
    assert listed | set(assets.WORKER_SCRIPTS) == {path for path in assets.static_paths() if path.endswith(".js")}
    assert not listed & set(assets.WORKER_SCRIPTS)


def test_shell_renders_values_blocks_and_the_signed_in_nav(templates):
    signed_in = render(templates, "home.html", authenticated=True)
    assert "<title>Demo</title>" in signed_in
    assert '<meta name="theme-color" content="#123456">' in signed_in
    assert '<link rel="manifest" href="/manifest.json">' in signed_in
    assert 'id="site-nav" aria-label="Primary navigation" inert>' in signed_in
    assert '<a href="/x">X</a>' in signed_in
    assert 'action="/logout"' in signed_in
    assert signed_in.index("</main>") < signed_in.index('id="request-feedback"')
    assert "<p>body</p>" in signed_in


def test_shell_hides_the_nav_for_a_signed_out_session(templates):
    signed_out = render(templates, "home.html")
    assert "site-nav" not in signed_out
    assert "logout" not in signed_out
    assert "<p>body</p>" in signed_out


def test_an_app_template_of_the_same_name_wins(tmp_path):
    directory = tmp_path / "templates"
    (directory / "ui").mkdir(parents=True)
    (directory / "ui/components.html").write_text("{% macro toast() %}local toast{% endmacro %}")
    (directory / "p.html").write_text('{% from "ui/components.html" import toast %}{{ toast() }}')
    templates = configure_templates(Jinja2Templates(directory=directory))
    assert templates.env.get_template("p.html").render() == "local toast"


def test_configure_templates_twice_does_not_nest_loaders(tmp_path):
    templates = Jinja2Templates(directory=tmp_path)
    configure_templates(templates)
    loader = templates.env.loader
    configure_templates(templates)
    assert templates.env.loader is loader
    assert len(loader.loaders) == 2


def test_unknown_shell_key_is_an_error(tmp_path):
    with pytest.raises(ValueError, match="unknown shell key"):
        configure_templates(Jinja2Templates(directory=tmp_path), {"appname": "x"})


def test_version_is_the_packaged_version():
    assert htmx_foundation.__version__.count(".") == 2


def test_signed_in_hook_replaces_the_session_check(tmp_path):
    directory = tmp_path / "templates"
    directory.mkdir()
    (directory / "home.html").write_text(
        '{% extends "htmx_foundation/shell.html" %}{% block nav_links %}<a href="/x">X</a>{% endblock %}')
    always = configure_templates(Jinja2Templates(directory=directory), signed_in=lambda _request: True)
    shown = always.env.get_template("home.html").render(request=SimpleNamespace())
    assert '<a href="/x">X</a>' in shown and 'action="/logout"' in shown

    by_role = configure_templates(Jinja2Templates(directory=directory),
                                  signed_in=lambda request: bool(request.state.role))
    hidden = by_role.env.get_template("home.html").render(request=SimpleNamespace(state=SimpleNamespace(role=None)))
    assert "site-nav" not in hidden


def test_body_attrs_and_main_class_blocks(tmp_path):
    directory = tmp_path / "templates"
    directory.mkdir()
    (directory / "plain.html").write_text('{% extends "htmx_foundation/shell.html" %}')
    (directory / "styled.html").write_text(
        '{% extends "htmx_foundation/shell.html" %}{% block body_attrs %} data-role="viewer"{% endblock %}'
        '{% block main_class %}page--wide{% endblock %}')
    templates = configure_templates(Jinja2Templates(directory=directory))
    request = SimpleNamespace(session={})
    plain = templates.env.get_template("plain.html").render(request=request)
    assert "<body>" in plain and '<main class="">' in plain
    styled = templates.env.get_template("styled.html").render(request=request)
    assert '<body data-role="viewer">' in styled and '<main class="page--wide">' in styled


def test_default_sign_in_test_needs_no_session_middleware(tmp_path):
    directory = tmp_path / "templates"
    directory.mkdir()
    (directory / "home.html").write_text(
        '{% extends "htmx_foundation/shell.html" %}{% block content %}<p>body</p>{% endblock %}')
    templates = configure_templates(Jinja2Templates(directory=directory))
    app = FastAPI()

    @app.get("/")
    def home(request: Request):
        return templates.TemplateResponse(request, "home.html")

    response = TestClient(app).get("/")
    assert response.status_code == 200
    assert "<p>body</p>" in response.text and "site-nav" not in response.text
