"""
Purpose: Prove the suite's network guard (conftest.py) refuses each way this code connects.
Version: v1 (2026-12-02)
Scope: PRODUCTION - part of the passage-planner test suite.
Architecture: Exercises urllib (sa_push) and sync and async httpx (hydro, weather clients).
Invocation: .venv/Scripts/python.exe -m pytest tests/test_network_guard.py
"""

from __future__ import annotations

import asyncio
import urllib.error
import urllib.request

import httpx
import pytest

# TEST-NET-1 (RFC 5737) routes nowhere, so a broken guard cannot reach a real host.
URL = "http://192.0.2.1:8200/route-plan"


def test_urllib_is_refused(network_attempts: list[str]) -> None:
    with pytest.raises(urllib.error.URLError, match="tests may not use the network"):
        urllib.request.urlopen(URL, timeout=1)
    assert network_attempts
    network_attempts.clear()


def test_sync_httpx_is_refused(network_attempts: list[str]) -> None:
    with pytest.raises(httpx.ConnectError, match="tests may not use the network"):
        httpx.get(URL, timeout=1)
    assert network_attempts
    network_attempts.clear()


def test_async_httpx_is_refused(network_attempts: list[str]) -> None:
    async def fetch() -> None:
        async with httpx.AsyncClient(timeout=1) as client:
            await client.get(URL)

    with pytest.raises(httpx.ConnectError):
        asyncio.run(fetch())
    assert network_attempts
    network_attempts.clear()


def test_name_lookup_is_refused(network_attempts: list[str]) -> None:
    with pytest.raises(httpx.ConnectError):
        httpx.get("http://example.invalid/", timeout=1)
    assert network_attempts == ["example.invalid"]
    network_attempts.clear()


def test_loopback_is_refused(network_attempts: list[str]) -> None:
    # mx-inv (:8000) and routing (:8100) are real servers on this PC.
    with pytest.raises(httpx.ConnectError):
        httpx.get("http://127.0.0.1:8000/", timeout=1)
    assert network_attempts
    network_attempts.clear()
