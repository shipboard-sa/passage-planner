"""
Purpose: Hold the weather dashboard to one Open-Meteo refresh per 4 hours, whoever asks
    and however often, and keep serving the last good one in between (RT-D-17).
Version: v1 (2026-12-02)
Scope: PRODUCTION - passage-planner subsystem.
Architecture: backend/main.py owns one DashboardRefresher for GET /api/wx-dashboard. The
    caller supplies the (slow, network) build function; a due refresh runs in a thread, so
    no request waits for it. The attempt time, the last good payload and the last error are
    kept in a JSON file, so a service restart does not fetch again early.
Invocation: imported by backend/main.py.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

# the owner 2026-12-02: once every 4 hours is plenty. Counted from the last ATTEMPT, so a
# failing feed is not asked any more often than a working one.
REFRESH_INTERVAL_S = 4 * 3600
# Older than this the last good forecast is no longer served (three missed refreshes).
MAX_AGE_S = 12 * 3600


class DashboardUnavailable(Exception):
    """There is no dashboard recent enough to serve; the message says why."""


def _in_thread(work: Callable[[], None]) -> None:
    threading.Thread(target=work, name="wx-dashboard-refresh", daemon=True).start()


class DashboardRefresher:
    def __init__(
        self,
        state_path: Path,
        build: Callable[[], dict[str, Any]],
        *,
        clock: Callable[[], float] = time.time,
        spawn: Callable[[Callable[[], None]], None] = _in_thread,
    ) -> None:
        self._path = state_path
        self._build = build
        self._clock = clock
        self._spawn = spawn
        self._lock = threading.Lock()
        self._running = False
        self._attempt = 0.0
        self._built = 0.0
        self._error = ""
        self._payload: dict[str, Any] | None = None
        self._load()

    def get(self) -> dict[str, Any]:
        """The newest dashboard, after starting a refresh if one is due.

        Raises :class:`DashboardUnavailable` when nothing recent enough is on hand."""
        with self._lock:
            now = self._clock()
            # an attempt time in the future (the clock was set back) does not block
            due = not self._running and not 0 <= now - self._attempt < REFRESH_INTERVAL_S
            if due:
                self._running = True
                self._attempt = now
                self._save()
        if due:
            self._spawn(self._refresh)
        with self._lock:
            if self._payload is not None and self._clock() - self._built < MAX_AGE_S:
                return dict(self._payload)
            raise DashboardUnavailable(self._why())

    def _why(self) -> str:
        if self._running:
            return "a fetch is in progress, try again in a few minutes"
        wait_min = max(0.0, self._attempt + REFRESH_INTERVAL_S - self._clock()) / 60
        reason = self._error or "the last fetch did not finish"
        return f"{reason}; next attempt in {wait_min:.0f} min"

    def _refresh(self) -> None:
        payload: dict[str, Any] | None = None
        error = ""
        try:
            payload = self._build()
        except Exception as exc:  # whatever failed, keep what we have and wait
            error = str(exc) or type(exc).__name__
            log.warning("wx-dashboard refresh failed: %s", error)
        with self._lock:
            if payload is not None:
                self._payload = payload
                self._built = self._clock()
            self._error = error
            self._running = False
            self._save()

    def _load(self) -> None:
        try:
            state = json.loads(self._path.read_text(encoding="utf-8"))
            attempt, built = float(state["attempt"]), float(state["built"])
            error, payload = str(state["error"]), state["payload"]
        except (OSError, ValueError, KeyError, TypeError):
            return  # no state yet, or unreadable: start clean
        self._attempt, self._built, self._error = attempt, built, error
        self._payload = payload if isinstance(payload, dict) else None

    def _save(self) -> None:
        state = {
            "attempt": self._attempt, "built": self._built,
            "error": self._error, "payload": self._payload,
        }
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(state), encoding="utf-8")
            os.replace(tmp, self._path)
        except OSError as exc:
            log.warning("wx-dashboard state not saved: %s", exc)
