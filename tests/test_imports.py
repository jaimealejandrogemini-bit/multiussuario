"""Smoke test: import every top-level module so post-refactor SyntaxError /
ImportError regressions are caught cheaply.

We do NOT invoke any GUI window — FreeSimpleGUI windows are interactive and
would block in CI. We just verify the modules load and that the entry-point
hooks (``open_*_window`` factories) exist as callables.
"""

from __future__ import annotations

import importlib


def test_imports_backend_main():
    """Importing src.main must not raise."""
    main = importlib.import_module("src.main")
    assert callable(getattr(main, "main", None))


def test_imports_login_window():
    mod = importlib.import_module("src.gui.login_window")
    assert callable(getattr(mod, "open_login_window", None))


def test_imports_admin_window():
    mod = importlib.import_module("src.gui.admin_window")
    assert callable(getattr(mod, "open_admin_window", None))


def test_imports_tech_window():
    mod = importlib.import_module("src.gui.tech_window")
    assert callable(getattr(mod, "open_tech_window", None))


def test_imports_client_window():
    mod = importlib.import_module("src.gui.client_window")
    assert callable(getattr(mod, "open_client_window", None))


def test_imports_theme():
    """The theme module must expose apply_theme and the colour constants
    referenced by every other GUI module."""
    theme = importlib.import_module("src.gui.theme")
    assert callable(getattr(theme, "apply_theme", None))
    # Spot-check a handful of constants the windows rely on at import time.
    for name in ("COLOR_UP", "COLOR_DOWN", "FONT_BODY", "BTN_PRIMARY"):
        assert hasattr(theme, name), f"theme.{name} missing"
