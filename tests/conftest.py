# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: 2026 Beijing Tinqiao Technology Co., Ltd.
"""Shared pytest fixtures.

The autouse ``_fake_cursor_for_tests`` fixture sets
``CLAWTOUCH_FAKE_CURSOR`` in the test process environment so every
test (and every subprocess spawned by stdio integration tests) sees
a deterministic cursor position when ``hid.click`` / ``hid.move`` /
``hid.hover`` exercise their absolute-coordinate path. Real OS
cursor queries (Win32 / CoreGraphics / X11) are not invoked under
test, which keeps headless CI from flaking.

The closed-loop convergence path (``_converge_to_target``) needs the
mock cursor to reflect each emitted delta — ``MockBridge.mouse_move``
seeds + updates ``cursor._FAKE_DYNAMIC_STATE`` on the first call so
the converge loop terminates in one iteration under perfect mock
hardware. This fixture clears that dynamic state between tests so
state from one test never leaks into the next.

Tests that specifically want to test the missing-cursor / error path
should ``monkeypatch.delenv("CLAWTOUCH_FAKE_CURSOR", raising=False)``
inside their body AND call ``cursor._clear_fake_cursor()`` if a
prior ``MockBridge.mouse_move`` already seeded it.
"""
import importlib.util as _ilu
import math
import sys
import time
from types import SimpleNamespace

import pytest

from clawtouch_mcp import cursor as _cursor_mod
from clawtouch_mcp import server as _server_mod

# Async tests (test_release_on_idle / test_unavailable_bridge) require
# pytest-asyncio. Without it pytest silently SKIPS them, producing a
# false-green "N passed, M skipped". Fail loudly at collection instead.
# Install the test extra: pip install -e ".[test]"
if _ilu.find_spec("pytest_asyncio") is None:  # pragma: no cover
    raise RuntimeError(
        "pytest-asyncio is not installed — the async tests would silently "
        'skip. Install the test extra: pip install -e ".[test]"'
    )


@pytest.fixture(autouse=True)
def _fake_cursor_for_tests(monkeypatch):
    # Centred on a 1920x1080 screen so deltas in tests come out as
    # `target - 960` / `target - 540` — easy to reason about.
    monkeypatch.setenv("CLAWTOUCH_FAKE_CURSOR", "960,540")
    # The env hook is gated OFF by default (real-hardware safety); the test
    # suite is the canonical place it's allowed. Enable it for every test and
    # restore the default on teardown so the gating itself stays testable.
    _cursor_mod._set_fake_cursor_allowed(True)
    # Always start each test with a clean dynamic state — prior tests
    # may have left MockBridge-seeded state behind.
    _cursor_mod._clear_fake_cursor()
    yield
    _cursor_mod._clear_fake_cursor()
    _cursor_mod._set_fake_cursor_allowed(False)


class TimedHost(_server_mod.MockBridge):
    """A board and its Windows-like host on a clock of their own.

    A sleep ends on the next 15.6 ms tick. A report costs one ACK round trip
    and moves the cursor LAG after it was sent; sent while the host is
    ``busy`` (from, to: seconds), only when that is over. The host takes EACH
    for a report, however many are waiting. It multiplies
    relative reports by ``gain``. With ``absolute``, the firmware has the
    absolute pointer, mapped to a 5120x1440 primary monitor the way Windows
    was measured to."""

    TICK = 0.015625
    ACK = 0.0046
    LAG = 0.008
    EACH = 0

    def __init__(self, start, *, gain=1.0, absolute=False, busy=(0, 0)):
        super().__init__()
        self.now = 0.0
        self.gain = gain
        self.absolute = absolute
        self.busy = busy
        self.sent = []       # when each mouse report went out
        self.path = [start]  # where the cursor has been
        self.clicks = []     # where it was clicked
        self._at = start     # unrounded: hosts carry the fractions over
        self._coming = []    # (when it takes effect, what it does)

    def _report(self, effect):
        self.sent.append(self.now)
        lands = self.now + self.LAG
        if self.busy[0] <= lands < self.busy[1]:
            lands = self.busy[1]
        if self._coming:
            lands = max(lands, self._coming[-1][0] + self.EACH)
        self._coming.append((lands, effect))
        self.now += self.ACK

    def _put(self, x, y):
        self._at = (x, y)
        self.path.append((round(x), round(y)))

    def cursor(self):
        while self._coming and self._coming[0][0] <= self.now:
            self._coming.pop(0)[1]()
        return self.path[-1]

    def let_everything_land(self):
        self.now += 60
        return self.cursor()

    async def sleep(self, seconds):
        if seconds > 0:
            self.now = math.ceil((self.now + seconds) / self.TICK) * self.TICK

    async def mouse_move(self, x, y, *, relative=False):
        self._calls.append(("move", {"x": x, "y": y}))
        self._report(lambda: self._put(
            self._at[0] + x * self.gain, self._at[1] + y * self.gain))
        return True

    async def mouse_move_absolute(self, x, y):
        if not self.absolute:
            return "unsupported"
        self._calls.append(("move_abs", {"x": x, "y": y}))
        self._report(lambda: self._put(x * 5120 // 32768, y * 1440 // 32768))
        return "ok"

    async def mouse_click(self, button="left", *, double=False):
        self._report(lambda: self.clicks.append(self.path[-1]))
        return True


@pytest.fixture
def timed_host(monkeypatch):
    """Puts a server on a TimedHost: its bridge, its clock and its cursor."""
    def install(server, start, **kw):
        host = TimedHost(start, **kw)
        server.bridge = host
        monkeypatch.setattr(_server_mod, "get_cursor_position", host.cursor)
        monkeypatch.setattr(_server_mod.asyncio, "sleep", host.sleep)
        monkeypatch.setattr(_server_mod, "time", SimpleNamespace(
            perf_counter=lambda: host.now, monotonic=time.monotonic))
        # Its screen, not that of the machine running the tests.
        monkeypatch.setattr(_server_mod, "_detect_screen", lambda: (5120, 1440))
        if host.absolute:
            monkeypatch.setattr(sys, "platform", "win32")
        return host
    return install
