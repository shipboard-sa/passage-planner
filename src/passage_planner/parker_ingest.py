"""Chris Parker email drop folder: one file per email, newest-fresh wins.

Purpose: store Parker (MWXC) email text received by any route (web paste box,
    the Gmail grab task, a manual copy) and pick the newest one inside the
    freshness window for briefing section 3d and the weather dashboard.
Version: v1 (2026-12-23)
Scope: PRODUCTION - passage-planner subsystem. The folder is git-ignored:
    subscriber content never goes into git, the public repos or the website.
Architecture: files live in ``var/parker/drop/`` named
    ``<UTC YYYYMMDDTHHMMSSZ>__<source>[__<message id>].txt`` (the stamp is the
    email's date; ``source`` is ``paste`` / ``gmail`` / ``file``). Written by
    backend/main.py (POST /api/parker) and the Gmail grab scheduled task;
    read by service.run_brief and wx_dashboard.parker_data. The freshness
    window default (48 h) is in config/parker.toml; see chris_parker.py.
Invocation: imported; no CLI.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

log = logging.getLogger("passage_planner.parker")

MAX_BYTES = 400_000
_NAME_RE = re.compile(
    r"^(\d{8}T\d{6}Z)__([a-z0-9-]+)(?:__([A-Za-z0-9-]+))?(?:_\d+)?\.txt$")
_STAMP = "%Y%m%dT%H%M%SZ"


def drop_dir(var_dir: Path) -> Path:
    return var_dir / "parker" / "drop"


@dataclass(frozen=True, slots=True)
class ParkerDrop:
    path: Path
    received: datetime
    source: str
    msg_id: str | None

    def text(self) -> str:
        return self.path.read_text(encoding="utf-8", errors="replace")

    def age_hours(self, now: datetime) -> float:
        return round((now - self.received).total_seconds() / 3600, 1)


def save_drop(var_dir: Path, text: str, *, received: datetime | None = None,
              source: str = "paste", msg_id: str | None = None) -> Path:
    """Write one email's text. ``received`` defaults to now (UTC). A message id
    already on file is not written twice (returns the existing path)."""
    body = text.strip()
    if not body:
        raise ValueError("empty text")
    if len(body.encode("utf-8")) > MAX_BYTES:
        raise ValueError("text too large for one forecast email")
    src = re.sub(r"[^a-z0-9-]", "", source.lower()) or "paste"
    mid = re.sub(r"[^A-Za-z0-9-]", "", msg_id) if msg_id else None
    d = drop_dir(var_dir)
    d.mkdir(parents=True, exist_ok=True)
    if mid:
        for existing in list_drops(var_dir):
            if existing.msg_id == mid:
                return existing.path
    when = (received or datetime.now(UTC)).astimezone(UTC)
    name = f"{when.strftime(_STAMP)}__{src}" + (f"__{mid}" if mid else "") + ".txt"
    path = d / name
    n = 1
    while path.exists():  # two pastes in the same second
        path = d / name.replace(".txt", f"_{n}.txt")
        n += 1
    path.write_text(body + "\n", encoding="utf-8")
    return path


def list_drops(var_dir: Path) -> list[ParkerDrop]:
    """All well-named drops, newest first. Other files are ignored (a stray
    file can never break a briefing); a bad name falls back to nothing."""
    d = drop_dir(var_dir)
    if not d.is_dir():
        return []
    out: list[ParkerDrop] = []
    for p in d.glob("*.txt"):
        m = _NAME_RE.match(p.name)
        if m:
            try:
                when = datetime.strptime(m.group(1), _STAMP).replace(tzinfo=UTC)
            except ValueError:
                continue
            out.append(ParkerDrop(p, when, m.group(2), m.group(3)))
        else:
            # hand-dropped file: use its modified time, source "file"
            try:
                when = datetime.fromtimestamp(p.stat().st_mtime, UTC)
            except OSError:
                continue
            out.append(ParkerDrop(p, when, "file", None))
    return sorted(out, key=lambda x: x.received, reverse=True)


def latest(var_dir: Path, now: datetime | None = None,
           window_hours: float = 48.0) -> tuple[ParkerDrop | None, ParkerDrop | None]:
    """(fresh, newest_any): ``fresh`` is the newest drop no older than the
    window (None if none), ``newest_any`` the newest overall, so a caller can
    say "latest update is N h old, not used"."""
    now = now or datetime.now(UTC)
    drops = list_drops(var_dir)
    if not drops:
        return None, None
    newest = drops[0]
    if now - newest.received <= timedelta(hours=window_hours):
        return newest, newest
    return None, newest
