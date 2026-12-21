# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: 2026 Beijing Tinqiao Technology Co., Ltd.
"""Path-stepping (``move_ms``) regression tests.

``hid.click`` / ``hid.move`` / ``hid.hover`` accept an optional
``move_ms`` argument. When > 0, the move is broken into HID reports
~10 ms apart over that total time so the OS cursor visibly slides
to the target instead of teleporting in a single frame — useful
when recording a demo where a single-frame jump is hard to track.

This is purely linear interpolation: no Bezier, no tremor, no
dwell variance. The intent is the same UX convenience PyAutoGUI
exposes as ``duration=``.

Tests pin:
- ``move_ms`` defaults to 0 (single-shot HID report) — strict
  backward compat with pre-v0.2.8 behavior.
- A glide takes the time asked for: where the OS sleeps longer than
  asked, it makes fewer and longer steps, never two at once. With
  ``relative=true`` it keeps the steps and sends late ones at once.
- ``move_ms > 0`` emits N HID reports (4 ≤ N ≤ 100) whose sum of
  per-step deltas equals the requested total move.
- ``move_ms`` works for absolute mode AND ``relative=true`` mode.
- ``hid.hover`` separates ``move_ms`` (path) from ``duration_ms``
  (idle-after-arrival) — they don't conflate.
- ``move_ms`` is clamped to ``MAX_MOVE_MS`` (5000) — agent / typo
  can't lock the handler indefinitely.
"""
from __future__ import annotations

import asyncio

import pytest

from clawtouch_mcp import cursor as _cursor_mod
from clawtouch_mcp.server import (
    DROP_SETTLE_MS,
    MAX_MOVE_MS,
    MOVE_TOLERANCE,
    ClawTouchMcpServer,
    MockBridge,
    ServerConfig,
)


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


@pytest.fixture
def server():
    cfg = ServerConfig(screen_w=1920, screen_h=1080, mock=True)
    srv = ClawTouchMcpServer(cfg)
    srv.bridge = MockBridge()
    return srv


def _move_calls(bridge: MockBridge) -> list[tuple[int, int]]:
    """Pull only mouse_move (dx, dy) tuples out of MockBridge log."""
    return [
        (kw["x"], kw["y"])
        for (name, kw) in bridge._calls
        if name == "move"
    ]


# ── default behavior unchanged ──────────────────────────────────

def test_click_no_move_ms_single_shot(server):
    """Default ``move_ms=0`` (omitted) emits exactly ONE mouse_move
    HID report when the converge loop short-circuits on the second
    query (MockBridge lands cursor exactly on target after the first
    delta — no overshoot to correct for)."""
    _cursor_mod._seed_fake_cursor(100, 100)
    _run(server._tool_click(x=500, y=400))
    moves = _move_calls(server.bridge)
    assert len(moves) == 1
    assert moves[0] == (400, 300)


def test_relative_no_move_ms_single_shot(server):
    """Relative mode default also single-shot."""
    _run(server._tool_move(x=120, y=80, relative=True))
    moves = _move_calls(server.bridge)
    assert len(moves) == 1
    assert moves[0] == (120, 80)


# ── move_ms > 0 emits N stepped reports ─────────────────────────

def test_click_with_move_ms_emits_multiple_reports(server):
    """200 ms / 10 ms per step → up to 20 stepped reports. Sum of step
    deltas must equal requested (400, 300). Under perfect mock the
    slide lands cursor on target, so the post-slide converge stage
    short-circuits and emits no extra reports."""
    _cursor_mod._seed_fake_cursor(100, 100)
    result = _run(server._tool_click(x=500, y=400, move_ms=200))
    moves = _move_calls(server.bridge)
    assert result.get("stepped") is True
    assert result["steps"] == 20
    sum_dx = sum(m[0] for m in moves)
    sum_dy = sum(m[1] for m in moves)
    assert sum_dx == 400
    assert sum_dy == 300
    assert 4 <= len([c for c in server.bridge._calls if c[0] == "move"]) <= 20


def test_relative_move_with_move_ms(server):
    """Relative path stepping works too: chunks agent-supplied delta."""
    result = _run(server._tool_move(x=200, y=150, relative=True, move_ms=100))
    moves = _move_calls(server.bridge)
    assert result.get("stepped") is True
    assert sum(m[0] for m in moves) == 200
    assert sum(m[1] for m in moves) == 150
    # 100ms / 10ms per step = 10 steps
    assert result["steps"] == 10


def test_move_ms_minimum_4_steps(server):
    """``move_ms`` < 40 still gets at least 4 steps so motion is
    visible. ``move_ms=20`` should produce 4 reports, not 2.
    Post-slide converge short-circuits under perfect mock."""
    _cursor_mod._seed_fake_cursor(0, 0)
    result = _run(server._tool_move(x=100, y=100, move_ms=20))
    assert result["steps"] == 4
    moves = _move_calls(server.bridge)
    assert len(moves) == 4
    assert sum(m[0] for m in moves) == 100
    assert sum(m[1] for m in moves) == 100


@pytest.mark.parametrize("move_ms", [1, 2, 3, 5, 6, 9, 10, 39])
@pytest.mark.parametrize("relative", [False, True])
def test_the_shortest_glides_go_in_four_equal_steps(
        server, timed_host, move_ms, relative):
    """However late each of them is: one report for the whole way would be
    a jump, and a long one does not fit into a report."""
    host = timed_host(server, (0, 0))
    _run(server._tool_move(x=1200, y=800, move_ms=move_ms, relative=relative))
    assert _move_calls(host) == [(300, 200)] * 4


# ── hover decouples move_ms (path) from duration_ms (idle) ──────

def test_hover_move_ms_and_duration_ms_independent(server):
    """hover's ``duration_ms`` (idle after arrival) and ``move_ms``
    (path stepping) are separate axes. Setting move_ms should NOT
    change the idle behavior."""
    _cursor_mod._seed_fake_cursor(0, 0)
    # move_ms=100 (10 steps) + duration_ms=50 idle (a 50ms sleep)
    result = _run(server._tool_hover(x=200, y=100, move_ms=100, duration_ms=50))
    moves = _move_calls(server.bridge)
    assert 4 <= len(moves) <= 10  # stepped (post-slide converge short-circuits)
    assert result["steps"] == 10
    assert sum(m[0] for m in moves) == 200
    assert sum(m[1] for m in moves) == 100


def test_hover_move_ms_zero_still_idles(server):
    """move_ms=0 (default) → snap mode, then idle for duration_ms."""
    _cursor_mod._seed_fake_cursor(0, 0)
    _run(server._tool_hover(x=200, y=100, duration_ms=50))
    moves = _move_calls(server.bridge)
    assert len(moves) == 1  # snap (converge short-circuits in 1 iter)
    assert moves[0] == (200, 100)


# ── safety cap ──────────────────────────────────────────────────

def test_move_ms_clamped_to_max(server):
    """A huge ``move_ms`` request is silently clamped to MAX_MOVE_MS
    so the handler can't lock for arbitrary duration. 100 step cap
    means even at MAX_MOVE_MS (5 s) we emit at most 100 reports."""
    _cursor_mod._seed_fake_cursor(0, 0)
    # Request 999999 ms; should be clamped to MAX_MOVE_MS and capped
    # at 100 steps.
    result = _run(server._tool_move(x=500, y=500, move_ms=999_999))
    assert result["move_ms"] == MAX_MOVE_MS
    assert result["steps"] == 100  # max step count


# ── edge: zero-distance move with move_ms ───────────────────────

def test_stepped_zero_distance_no_report(server):
    """Stepping a (0, 0) move shouldn't emit any HID reports —
    every per-step delta rounds to 0 and the post-slide converge
    short-circuits because cursor is already on target."""
    _cursor_mod._seed_fake_cursor(500, 500)
    _run(server._tool_move(x=500, y=500, move_ms=100))
    moves = _move_calls(server.bridge)
    assert moves == []


# ── pacing ──────────────────────────────────────────────────────

@pytest.mark.parametrize("move_ms", [100, 300, 400, 1500, 5000])
def test_a_glide_takes_the_time_asked_for(server, timed_host, move_ms):
    """A fixed 10 ms pause after each step made a 400 ms glide take about
    800 (measured): Windows sleeps 15.6 ms when asked for 10, and the ACK
    came on top. Steps that are overdue are not sent in a bunch either: a
    host that is behind already would fall behind further."""
    host = timed_host(server, (0, 0))
    result = _run(server._tool_move(x=800, y=400, move_ms=move_ms))
    took = host.now
    assert result["ok"] is True and host.let_everything_land() == (800, 400)
    for sent, (x, _) in zip(host.sent, host.path[1:]):
        ahead = x / 800 * move_ms - sent * 1000
        assert -4 <= ahead <= move_ms / result["steps"] + 4  # one step
    assert all(b - a >= 0.010 for a, b in zip(host.sent, host.sent[1:]))
    assert took <= move_ms / 1000 + 4 * host.TICK  # 31 ms to see the last one


@pytest.mark.parametrize("move_ms", [100, 300, 400, 1500, 5000])
def test_a_raw_glide_keeps_its_steps(server, timed_host, move_ms):
    """The OS amplifies longer steps more, and with ``relative=true``
    nothing corrects that. Steps merged to keep the time landed a click 58 px
    from where it used to be."""
    host = timed_host(server, (0, 0))
    result = _run(server._tool_move(x=800, y=400, move_ms=move_ms, relative=True))
    took = host.now
    assert result["ok"] is True and host.let_everything_land() == (800, 400)
    assert len(host.sent) == result["steps"]
    assert max(x for x, _ in _move_calls(host)) <= 800 / result["steps"] + 1
    for i, sent in enumerate(host.sent):
        assert -0.001 <= sent - i * move_ms / 1000 / result["steps"] <= 2 * host.TICK
    assert took <= move_ms / 1000 + 2 * host.TICK


@pytest.mark.parametrize("dx,move_ms,x", [
    (40, 20, 120), (40, 20, 130), (80, 40, 160), (200, 100, 280)])
def test_a_click_right_after_a_raw_glide(
        server, timed_host, monkeypatch, dx, move_ms, x):
    """In a hid.batch the click reads the cursor at once. The last steps were
    still on their way, the cursor on the target just then, and the click 10
    or 20 px past it."""
    host = timed_host(server, (100, 100))
    monkeypatch.setattr(host, "EACH", 0.008)
    result = _run(server._tool_batch(ops=[
        {"type": "move", "x": dx, "y": 0, "relative": True, "move_ms": move_ms},
        {"type": "click", "x": x, "y": 100}]))
    host.let_everything_land()
    assert result["ok"] is True and host.clicks == [(x, 100)]


def test_a_click_while_a_raw_glide_still_lands(server, timed_host, monkeypatch):
    """200 px sent within 10 ms take the host 32. The cursor passed the
    target of the click on the way, and it landed 50 px further."""
    for x in range(150, 320, 10):
        host = timed_host(server, (100, 100))
        for name, value in (("TICK", 0.001), ("ACK", 0.002), ("EACH", 0.008)):
            monkeypatch.setattr(host, name, value)
        server._pointer_gain = 1.0
        result = _run(server._tool_batch(ops=[
            {"type": "move", "x": 200, "y": 0, "relative": True, "move_ms": 10},
            {"type": "click", "x": x, "y": 100}]))
        host.let_everything_land()
        assert result["ok"] is True, x
        assert abs(host.clicks[0][0] - x) <= MOVE_TOLERANCE, x


@pytest.mark.parametrize("busy", [0.1, 0.3])
def test_a_click_after_a_raw_glide_on_a_busy_host(
        server, timed_host, monkeypatch, busy):
    """The steps that were held up landed together with the corrections for
    them, and the click up to 210 px past the target."""
    for start in range(0, 340, 20):
        host = timed_host(server, (100, 100),
                          busy=(start / 1000, start / 1000 + busy))
        monkeypatch.setattr(host, "EACH", 0.008)
        server._pointer_gain = 1.0
        result = _run(server._tool_batch(ops=[
            {"type": "move", "x": 300, "y": 0, "relative": True, "move_ms": 300},
            {"type": "click", "x": 400, "y": 100}]))
        host.let_everything_land()
        assert result["ok"] is True, start
        assert abs(host.clicks[0][0] - 400) <= MOVE_TOLERANCE, start


def test_a_raw_glide_itself_waits_for_nothing(server, timed_host, monkeypatch):
    """Only the next move that reads the cursor does, and only that one."""
    host = timed_host(server, (100, 100))
    looks = []
    monkeypatch.setattr(
        "clawtouch_mcp.server.get_cursor_position",
        lambda: looks.append(host.now) or host.cursor())

    def looks_for_a_click(x):
        looks.clear()
        _run(server._tool_click(x=x, y=100))
        return len(looks)

    usual = looks_for_a_click(400)
    looks.clear()
    _run(server._tool_move(x=40, y=0, relative=True, move_ms=40))
    assert host.now == host.sent[-1] + host.ACK and not looks
    assert looks_for_a_click(700) > usual == looks_for_a_click(1000)


def test_a_click_long_after_a_raw_glide(server, timed_host):
    """Nothing of the glide is expected to show any more after a second, so a
    correction too small to show is not waited for, as it is right after."""
    host = timed_host(server, (500, 100), gain=0.2)
    for pause, at_most in ((1.0, 0.2), (0.0, 1.0)):
        server._pointer_gain = 2.5  # out of date: the pointer is slow now
        x = host.cursor()[0] + 40 * 0.2 + 6
        _run(server._tool_move(x=40, y=0, relative=True, move_ms=100))
        host.now += pause
        before = host.now
        result = _run(server._tool_click(x=int(x), y=100))
        assert result["ok"] is True and host.now - before < at_most
        host.let_everything_land()


def test_but_it_waits_until_the_cursor_stands_still(server, timed_host):
    """The computer hung from the start of the glide until long after it, and
    then takes the waiting steps one by one."""
    host = timed_host(server, (100, 100), busy=(0, 0.64))
    host.EACH = 0.008
    result = _run(server._tool_batch(ops=[
        {"type": "move", "x": 300, "y": 0, "relative": True, "move_ms": 300,
         "delay_ms": 500},
        {"type": "click", "x": 400, "y": 100}]))
    host.let_everything_land()
    assert result["ok"] is True and host.clicks == [(400, 100)]


def _time_of_release(host):
    """When the button went up, counted from the last mouse report."""
    real = host.mouse_button_up
    times = []

    async def button_up(button="left"):
        times.append(host.now - host.sent[-1])
        return await real(button)

    host.mouse_button_up = button_up
    return times


@pytest.mark.parametrize("absolute,gain", [(True, 1.0), (False, 1.0), (False, 1.2)])
@pytest.mark.parametrize("move_ms", [40, 300])
def test_a_drag_rests_on_its_target_before_it_lets_go(
        server, timed_host, absolute, gain, move_ms):
    """A web page that has not accepted the drop yet does not get it."""
    host = timed_host(server, (100, 100), absolute=absolute, gain=gain)
    times = _time_of_release(host)
    result = _run(server._tool_drag(
        from_x=100, from_y=100, to_x=500, to_y=100, move_ms=move_ms))
    assert result["ok"] is True
    assert DROP_SETTLE_MS / 1000 <= times[0] <= DROP_SETTLE_MS / 1000 + 0.07


@pytest.mark.parametrize("delay_ms,least,most", [
    (None, 0.1, 0.17), (0, 0, 0.04), (50, 0.05, 0.1), (200, 0.2, 0.25)])
def test_the_same_in_a_batch_unless_it_says_otherwise(
        server, timed_host, delay_ms, least, most):
    host = timed_host(server, (100, 100), absolute=True)
    times = _time_of_release(host)
    result = _run(server._tool_batch(ops=[
        {"type": "button_down"},
        {"type": "move", "x": 500, "y": 100, "move_ms": 100,
         **({} if delay_ms is None else {"delay_ms": delay_ms})},
        {"type": "button_up"}]))
    assert result["ok"] is True and least <= times[0] <= most


def test_only_a_held_move_to_a_position_delays_the_release(server, timed_host):
    """Not a relative one, which a flick needs to end at full speed, nor one
    made before the button went down or a while ago."""
    host = timed_host(server, (100, 100), absolute=True)
    times = _time_of_release(host)
    _run(server._tool_drag(from_x=0, from_y=0, to_x=300, to_y=0, relative=True,
                           move_ms=100))
    assert times[0] <= 0.02
    _run(server._tool_move(x=500, y=100))
    before = host.now
    _run(server._tool_mouse_button_down())
    _run(server._tool_mouse_button_up())
    assert host.now == before
    for x, pause, at_most in ((800, 1, 0), (1100, 0.07, 0.05)):
        _run(server._tool_mouse_button_down())
        _run(server._tool_move(x=x, y=100))
        host.now += pause  # counts
        before = host.now
        _run(server._tool_mouse_button_up())
        assert host.now - before <= at_most


@pytest.mark.parametrize("move_ms", [0, 40])
def test_a_flick_at_the_end_of_a_drag_is_let_go_at_once(server, timed_host, move_ms):
    host = timed_host(server, (100, 100), absolute=True)
    times = _time_of_release(host)
    result = _run(server._tool_batch(ops=[
        {"type": "button_down"},
        {"type": "move", "x": 500, "y": 100},
        {"type": "move", "x": 120, "y": 0, "relative": True, "move_ms": move_ms},
        {"type": "button_up"}]))
    assert result["ok"] is True and times[0] <= 0.02


@pytest.mark.parametrize("op", [
    {"type": "scroll", "delta": 1, "delay_ms": 0},
    {"type": "move", "x": 0, "y": 0, "relative": True},
    {"type": "button_down"}])
def test_what_leaves_the_cursor_there_does_not_shorten_the_rest(
        server, timed_host, op):
    host = timed_host(server, (100, 100), absolute=True)
    times = _time_of_release(host)
    result = _run(server._tool_batch(ops=[
        {"type": "button_down"}, {"type": "move", "x": 500, "y": 100}, op,
        {"type": "button_up"}]))
    assert result["ok"] is True and times[0] >= DROP_SETTLE_MS / 1000


@pytest.mark.parametrize("release_all", [False, True])
def test_another_button_does_not_wait_for_the_dragging_one(
        server, timed_host, release_all):
    host = timed_host(server, (100, 100), absolute=True)
    _run(server._tool_mouse_button_down())
    _run(server._tool_move(x=500, y=100))
    if release_all:
        _run(server._tool_release_all())
    before = host.now
    _run(server._tool_mouse_button_down(button="right"))
    _run(server._tool_mouse_button_up(button="right"))
    assert host.now == before


@pytest.mark.parametrize("tool,args", [
    ("_tool_drag", {"from_x": 200, "from_y": 100, "to_x": 500, "to_y": 100,
                    "move_ms": 40}),
    ("_tool_batch", {"ops": [
        {"type": "button_down"},
        {"type": "move", "x": 500, "y": 100, "move_ms": 40},
        {"type": "button_up"}]}),
    ("_tool_batch", {"ops": [
        {"type": "button_down", "delay_ms": 300},
        {"type": "button_up"}], "stop_on_error": False}),
])
def test_no_button_stays_down_when_the_call_is_cancelled(
        timed_host, monkeypatch, tool, args):
    """As Ctrl+C does, at any of the waits, the last one included."""
    waits, stop_at = 0, None

    async def sleep(seconds):
        nonlocal waits
        waits += 1
        if waits == stop_at:
            raise asyncio.CancelledError
        await host.sleep(seconds)

    def run():
        """Each time on a new server, which nothing of the last run changed."""
        nonlocal server, host, waits
        waits = 0
        server = ClawTouchMcpServer(ServerConfig(
            screen_w=1920, screen_h=1080, mock=True, ops_per_sec=1e9))
        host = timed_host(server, (100, 100), absolute=True)
        monkeypatch.setattr("clawtouch_mcp.server.asyncio.sleep", sleep)
        return _run(getattr(server, tool)(**args))

    server = host = None
    assert run()["ok"] is True
    held = 0
    for stop_at in range(1, waits + 1):
        with pytest.raises(asyncio.CancelledError):
            run()
        buttons = [name for name, _ in host._calls
                   if name in ("button_down", "button_up", "release_all")]
        held += "button_down" in buttons
        assert buttons[-1:] != ["button_down"] and not server._buttons_held
    assert held


def test_a_stalled_glide_does_not_make_up_for_it_in_one_jump(server, timed_host):
    host = timed_host(server, (0, 0))
    plain = host.mouse_move

    async def stalls_once(x, y, *, relative=False):
        if len(host.sent) == 5:
            host.now += 1.0
        return await plain(x, y, relative=relative)

    host.mouse_move = stalls_once
    result = _run(server._tool_move(x=800, y=0, move_ms=400))
    assert result["ok"] is True and host.path[-1] == (800, 0)
    assert max(b[0] - a[0] for a, b in zip(host.path, host.path[1:])) <= 3 * 20


@pytest.mark.parametrize("lag", [0.008, 0.016])
@pytest.mark.parametrize("gain", [1.0, 1.1, 1.2, 1.32, 1.5])
@pytest.mark.parametrize("x,move_ms", [(220, 60), (400, 40), (940, 400), (500, 1000)])
def test_a_click_after_a_glide_is_where_the_target_is(
        server, timed_host, monkeypatch, x, move_ms, gain, lag):
    """The last step takes effect after its ACK, on a slow host when the
    next one would be due: the position is read once it has, and only a
    confirmed one is clicked."""
    host = timed_host(server, (100, 100), gain=gain)
    monkeypatch.setattr(host, "LAG", lag)
    result = _run(server._tool_click(x=x, y=100, move_ms=move_ms))
    host.let_everything_land()
    assert result["ok"] is True
    (clicked_x, clicked_y), = host.clicks
    assert abs(clicked_x - x) <= MOVE_TOLERANCE and clicked_y == 100
