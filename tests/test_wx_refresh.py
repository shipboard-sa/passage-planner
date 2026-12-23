"""
Purpose: Assert the weather dashboard asks Open-Meteo at most once in 4 hours, and that one
    refresh asks for each location once and stays under the per-minute allowance.
Version: v1 (2026-12-02)
Scope: PRODUCTION - part of the passage-planner test suite.
Architecture: passage_planner.wx_refresh with a fake clock; fetch_dashboard_grids against a
    mock transport.
Invocation: .venv/Scripts/python.exe -m pytest tests/test_wx_refresh.py
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from passage_planner.weather.field import fetch_dashboard_grids
from passage_planner.weather.openmeteo import OpenMeteoConfig
from passage_planner.wx_refresh import (
    MAX_AGE_S,
    REFRESH_INTERVAL_S,
    DashboardRefresher,
    DashboardUnavailable,
)

HOUR = 3600.0


class Rig:
    def __init__(self, tmp_path: Path) -> None:
        self.now = 1_000_000.0
        self.builds = 0
        self.fail = False
        self.path = tmp_path / "state.json"

    def build(self) -> dict[str, Any]:
        self.builds += 1
        if self.fail:
            raise RuntimeError("HTTP 429 - Daily API request limit exceeded")
        return {"n": self.builds}

    def refresher(self, spawn: Callable[[Callable[[], None]], None] | None = None) -> Any:
        return DashboardRefresher(
            self.path, self.build, clock=lambda: self.now,
            spawn=spawn or (lambda work: work()),
        )


def test_interval_is_four_hours() -> None:
    assert REFRESH_INTERVAL_S == 4 * HOUR


def test_many_requests_make_one_fetch_every_four_hours(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    store = rig.refresher()
    for _ in range(48):  # every 5 minutes for 4 hours
        assert store.get() == {"n": 1}
        rig.now += 300
    assert store.get() == {"n": 2}
    assert rig.builds == 2


def test_a_failing_feed_is_not_asked_any_more_often(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.fail = True
    store = rig.refresher()
    for _ in range(47):
        with pytest.raises(DashboardUnavailable, match="Daily API request limit"):
            store.get()
        rig.now += 300
    assert rig.builds == 1
    rig.fail = False
    rig.now += 300
    assert store.get() == {"n": 2}


def test_last_good_forecast_is_served_until_it_is_too_old(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    store = rig.refresher()
    store.get()
    rig.fail = True
    rig.now += REFRESH_INTERVAL_S
    assert store.get() == {"n": 1}
    rig.now = 1_000_000.0 + MAX_AGE_S
    with pytest.raises(DashboardUnavailable, match="next attempt in"):
        store.get()


def test_a_restart_does_not_fetch_early(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.refresher().get()
    rig.now += HOUR
    assert rig.refresher().get() == {"n": 1}
    assert rig.builds == 1


def test_no_request_waits_and_only_one_fetch_runs(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    queued: list[Callable[[], None]] = []
    store = rig.refresher(spawn=queued.append)
    for _ in range(3):
        with pytest.raises(DashboardUnavailable, match="in progress"):
            store.get()
    assert len(queued) == 1
    queued[0]()
    assert store.get() == {"n": 1}


@pytest.mark.parametrize("content", ["", "not json", '{"attempt": 1}', "[]"])
def test_unreadable_state_starts_clean(tmp_path: Path, content: str) -> None:
    rig = Rig(tmp_path)
    rig.path.write_text(content, encoding="utf-8")
    assert rig.refresher().get() == {"n": 1}


def test_clock_set_back_does_not_block_the_next_fetch(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.refresher().get()
    rig.now -= 30 * 24 * HOUR
    assert rig.refresher().get() == {"n": 2}


def test_dashboard_refresh_asks_each_location_once_and_paces_itself() -> None:
    minute: list[int] = [0]
    asked: list[tuple[int, str, str]] = []
    waits: list[float] = []

    def reply(req: httpx.Request) -> httpx.Response:
        q = req.url.params
        n = len(q["latitude"].split(","))
        asked.append((n, q["start_date"], q["end_date"]))
        minute[-1] += n
        start = datetime.fromisoformat(q["start_date"]).replace(tzinfo=UTC)
        times = [start + timedelta(hours=h) for h in range(24 * 6)]
        hourly: dict[str, object] = {"time": [t.strftime("%Y-%m-%dT%H:%M") for t in times]}
        for key in q["hourly"].split(","):
            # the value says which day it is for, so a mixed-up day shows
            hourly[key] = [float((t - start).days) for t in times]
        return httpx.Response(200, json=[{"hourly": hourly} for _ in range(n)])

    async def sleep(seconds: float) -> None:
        waits.append(seconds)
        minute.append(0)

    async def go() -> Any:
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
            return await fetch_dashboard_grids(
                config=OpenMeteoConfig(max_points_per_request=200), client=client, sleep=sleep,
            )

    grids = asyncio.run(go())

    assert sum(n for n, _, _ in asked) == 29 * 33  # each location once, not once per day
    assert max(minute) <= 400 and len(waits) == 2 and min(waits) >= 60
    first, last = grids[0].valid_time, grids[-1].valid_time
    assert {(s, e) for _, s, e in asked} == {
        (first.astimezone(UTC).date().isoformat(), last.astimezone(UTC).date().isoformat())
    }
    assert len(grids) == 5
    assert len(grids[0].pressure_hpa) == 29 and len(grids[0].pressure_hpa[0]) == 33
    seen = [g.pressure_hpa[0][0] for g in grids]
    assert seen == [0.0, 1.0, 2.0, 3.0, 4.0]
