"""
Purpose: Suite-wide pytest guard - no test contacts a real server (the live Ship's
    Automation engine, mx-inv on this PC, NOAA, Open-Meteo, Garmin, ...).
Version: v1 (2026-12-02)
Scope: PRODUCTION - part of the passage-planner test suite.
Architecture: Loaded by pytest for every test under tests/. Three layers: (1) the
    service-level route-plan push is replaced by a recorder; (2) service tokens and proxy
    settings are removed from the environment; (3) every outbound TCP connect and DNS
    lookup in the test process is refused - loopback included, since mx-inv and the
    routing service listen there - and the test that tried it FAILS, even when the code
    under test swallowed the error and degraded gracefully. Subprocesses are not covered.
Invocation: automatic (pytest conftest).
"""

from __future__ import annotations

import asyncio.proactor_events
import asyncio.selector_events
import ipaddress
import socket
import threading
from collections.abc import Iterator
from typing import Any

import pytest

from passage_planner import service

_SCRUBBED_ENV = (
    "ENGINE_SA_TOKEN", "ACTIVECAPTAIN_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY",
    "PASSAGE_INFLUX_TOKEN",
    "http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
)

_attempts: list[str] = []
_exempt = threading.local()

_real_connect = socket.socket.connect
_real_connect_ex = socket.socket.connect_ex
_real_socketpair = socket.socketpair
_real_getaddrinfo = socket.getaddrinfo


class NetworkBlocked(ConnectionRefusedError):
    """Raised in place of any real network traffic during tests."""


def _refuse(target: object) -> NetworkBlocked:
    _attempts.append(str(target))
    return NetworkBlocked(f"tests may not use the network (tried {target})")


def _guarded(sock: socket.socket) -> bool:
    inet = sock.family in (socket.AF_INET, socket.AF_INET6)
    return inet and not getattr(_exempt, "socketpair", False)


def _connect(self: socket.socket, address: Any) -> None:
    if _guarded(self):
        raise _refuse(address)
    _real_connect(self, address)


def _connect_ex(self: socket.socket, address: Any) -> int:
    if _guarded(self):
        raise _refuse(address)
    return _real_connect_ex(self, address)


def _socketpair(*args: Any, **kwargs: Any) -> tuple[socket.socket, socket.socket]:
    # On Windows socketpair() is emulated with a loopback connect, and every asyncio
    # event loop needs one for its wake-up pipe.
    _exempt.socketpair = True
    try:
        return _real_socketpair(*args, **kwargs)
    finally:
        _exempt.socketpair = False


def _getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
    if host is not None:
        name = host.decode() if isinstance(host, bytes) else str(host)
        try:
            ipaddress.ip_address(name)
        except ValueError:
            if name != "localhost":
                raise _refuse(name) from None
    return _real_getaddrinfo(host, *args, **kwargs)


async def _sock_connect(self: Any, sock: socket.socket, address: Any) -> None:
    # asyncio's Windows (proactor) loop connects through overlapped I/O, which never
    # reaches socket.connect.
    raise _refuse(address)


# Installed at import, so test collection is covered too.
socket.socket.connect = _connect  # type: ignore[method-assign]
socket.socket.connect_ex = _connect_ex  # type: ignore[method-assign]
socket.socketpair = _socketpair
socket.getaddrinfo = _getaddrinfo
asyncio.proactor_events.BaseProactorEventLoop.sock_connect = _sock_connect  # type: ignore[method-assign]
asyncio.selector_events.BaseSelectorEventLoop.sock_connect = _sock_connect  # type: ignore[method-assign]


@pytest.fixture
def network_attempts() -> list[str]:
    """Targets refused so far in this test. A test of the guard itself empties it."""
    return _attempts


@pytest.fixture
def sa_pushes() -> list[dict[str, Any]]:
    """Route-plan pushes that run_brief() would have sent to Ship's Automation."""
    return []


@pytest.fixture(autouse=True)
def _no_live_services(
    monkeypatch: pytest.MonkeyPatch, sa_pushes: list[dict[str, Any]]
) -> Iterator[None]:
    for name in _SCRUBBED_ENV:
        monkeypatch.delenv(name, raising=False)

    def _record_push(cfg: Any, route: Any, analysis: Any, **kwargs: Any) -> dict[str, object]:
        sa_pushes.append(kwargs)
        return {"status": "recorded by tests"}

    monkeypatch.setattr(service, "_sa_push", _record_push)
    yield
    if _attempts:
        tried = sorted(set(_attempts))
        _attempts.clear()
        pytest.fail(f"test tried to reach the network: {tried}", pytrace=False)
