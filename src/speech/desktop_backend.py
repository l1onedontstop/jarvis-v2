"""Pluggable desktop backend for jarvis-v2 ("hands and eyes" seam).

Backends:
  - ``builtin`` (default): the existing coordinate-based implementation in
    ``action_runtime.py`` (SendInput / mouse_event, 0-1000 normalized coords).
    No control tree, foreground only.
  - ``uia``: Windows UI Automation eyes (``uia_tree.py``). Hands are still
    delegated to the builtin implementation until element actions land.

Environment:
  ``JARVIS_DESKTOP_BACKEND`` = ``builtin`` (default) | ``uia``

Selecting a backend here never changes behaviour on its own: callers ask for
capabilities, and unknown/unavailable backends fall back to ``builtin``.
"""

from __future__ import annotations

import os
from typing import Any, Optional

_BACKEND_NAMES = ("builtin", "uia")


class DesktopBackend:
    """Common interface for eyes (see) and hands (execute)."""

    name = "base"

    def capabilities(self) -> dict:
        return {"elements": False, "background": False, "foreground": True, "annotate": False}

    def capture(self):
        """Return the current screen as an RGB numpy array, or None."""
        import action_runtime as rt

        return rt.capture_screen_rgb()

    def execute(self, act: dict, screen_shape: Optional[tuple[int, ...]] = None) -> dict:
        raise NotImplementedError

    def list_elements(self, **kwargs) -> list[dict]:
        """Return filtered control records (see uia_tree.filter_elements)."""
        return []


class BuiltinBackend(DesktopBackend):
    """Legacy coordinate backend: full-screen pixels + SendInput/mouse_event."""

    name = "builtin"

    def execute(self, act: dict, screen_shape: Optional[tuple[int, ...]] = None) -> dict:
        import action_runtime as rt

        return rt.execute_act(act, screen_shape)


class UiaBackend(BuiltinBackend):
    """UIA eyes; hands still go through the builtin coordinate executor."""

    name = "uia"

    def capabilities(self) -> dict:
        caps = super().capabilities()
        caps.update({"elements": True, "annotate": True})
        return caps

    def list_elements(self, **kwargs) -> list[dict]:
        import uia_tree

        try:
            return uia_tree.probe(**kwargs).get("elements", [])
        except Exception:
            return []


def available_backends() -> tuple[str, ...]:
    return _BACKEND_NAMES


def get_backend(name: Optional[str] = None) -> DesktopBackend:
    """Return the configured backend; unknown names fall back to builtin."""
    key = (name or os.environ.get("JARVIS_DESKTOP_BACKEND") or "builtin").strip().lower()
    if key == "uia":
        return UiaBackend()
    return BuiltinBackend()
