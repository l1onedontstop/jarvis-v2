"""Cached installed-application index for concise session-level injection.

Scans desktop / start-menu shortcuts (Windows), /Applications (macOS) or
.desktop entries (Linux) once and caches the result briefly so repeated voice
turns cost ~0 ms.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from typing import Iterable, Optional

CACHE_TTL_SECONDS = 60.0
_BAD_NAME = ("卸载", "uninstall", "帮助", "help", "readme", "修复", "repair", "license", "网站", "website")


def default_roots(platform: Optional[str] = None) -> list[str]:
    platform = platform or sys.platform
    home = os.path.expanduser("~")
    if platform.startswith("win"):
        appdata = os.environ.get("APPDATA", "")
        programdata = os.environ.get("ProgramData", r"C:\ProgramData")
        roots = [
            os.path.join(home, "Desktop"),
            os.path.join(os.environ.get("PUBLIC", r"C:\Users\Public"), "Desktop"),
            os.path.join(appdata, "Microsoft", "Windows", "Start Menu", "Programs") if appdata else "",
            os.path.join(programdata, "Microsoft", "Windows", "Start Menu", "Programs"),
        ]
        return [r for r in roots if r and os.path.isdir(r)]
    if platform == "darwin":
        roots = ["/Applications", os.path.join(home, "Applications"), "/System/Applications"]
        return [r for r in roots if os.path.isdir(r)]
    roots = ["/usr/share/applications", os.path.join(home, ".local", "share", "applications")]
    return [r for r in roots if os.path.isdir(r)]


class AppIndex:
    def __init__(self, roots: Optional[Iterable[str]] = None, ttl: float = CACHE_TTL_SECONDS,
                 platform: Optional[str] = None):
        self._roots = list(roots) if roots is not None else default_roots(platform)
        self.ttl = ttl
        self._cache: list[dict] = []
        self._built_at = 0.0
        self._lock = threading.Lock()

    def invalidate(self) -> None:
        with self._lock:
            self._built_at = 0.0

    def _scan(self) -> list[dict]:
        seen: dict[str, str] = {}
        platform = sys.platform
        for root in self._roots:
            if not root or not os.path.isdir(root):
                continue
            for dirpath, dirnames, filenames in os.walk(root):
                # keep scan shallow (root + 2 levels)
                depth = os.path.relpath(dirpath, root).count(os.sep)
                if depth >= 2:
                    dirnames[:] = []
                for fn in filenames:
                    lower = fn.lower()
                    if platform == "darwin" and lower.endswith(".app"):
                        pass
                    if not any(lower.endswith(ext) for ext in (".lnk", ".url", ".exe", ".app", ".desktop")):
                        continue
                    name = os.path.splitext(fn)[0].strip()
                    if not name or any(b in name.lower() for b in _BAD_NAME):
                        continue
                    path = os.path.join(dirpath, fn)
                    seen.setdefault(name, path)
        return [{"name": n, "path": p} for n, p in sorted(seen.items(), key=lambda kv: kv[0].lower())]

    def get(self, limit: int = 75, refresh: bool = False) -> list[dict]:
        with self._lock:
            now = time.time()
            if refresh or not self._built_at or (now - self._built_at) > self.ttl:
                try:
                    self._cache = self._scan()
                except Exception:
                    self._cache = []
                self._built_at = now
            return self._cache[: max(1, limit)]

    def summary(self, limit: int = 75) -> str:
        return "、".join(a["name"] for a in self.get(limit=limit))


_default_index = AppIndex()


def installed_app_summary(limit: int = 75) -> str:
    try:
        return _default_index.summary(limit)
    except Exception:
        return ""


def refresh_installed_apps() -> None:
    _default_index.invalidate()
