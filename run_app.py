"""PhotoProof application launcher.
Entry point for running PhotoProof as a standalone application (including EXE builds).
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from photoproof.core.bootstrap import bootstrap  # noqa: E402
from WebKit.app import serve  # noqa: E402


def main() -> None:
    """Bootstrap and run the PhotoProof web application."""
    app_root = ROOT
    environ = {}

    # Bootstrap the application
    app = bootstrap(app_root, plugin_package="photoproof.plugins", environ=environ)
    app.storage.ensure_layout()
    app.start()

    try:
        serve(app)
    finally:
        app.stop()


if __name__ == "__main__":
    main()
