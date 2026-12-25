"""CSS, JavaScript and Jinja components for server-rendered FastAPI and HTMX apps, ready for use as a PWA."""
from .assets import SCRIPTS, STATIC_DIR, TEMPLATE_DIR, asset_url, static_paths
from .integration import DEFAULT_SHELL, configure_templates, manifest_response, session_signed_in, static_files

__version__ = "0.14.0"

__all__ = [
    "DEFAULT_SHELL",
    "SCRIPTS",
    "STATIC_DIR",
    "TEMPLATE_DIR",
    "__version__",
    "asset_url",
    "configure_templates",
    "session_signed_in",
    "static_files",
    "manifest_response",
    "static_paths",
]
