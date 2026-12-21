# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: 2026 Beijing Tinqiao Technology Co., Ltd.
"""Closed-loop convergence regression tests.

macOS pointer ballistics non-linearly scales single HID deltas
(~110% in low-speed segment, measured on Ventura ARM64). The
server's ``_converge_to_target`` helper must iterate until the
residual falls within MOVE_TOLERANCE or MOVE_MAX_ITERS is hit,
returning the actual landing position (not the requested target)
when convergence fails. This file pins:

  - already-at-target / within-tolerance short-circuits with
    ``iters=0`` and no mouse_move report,
  - simulated 110% amplification converges within MOVE_MAX_ITERS,
  - a stuck cursor (mock that never reflects deltas) bails after two
    corrections with ``ok=False`` / ``converged=False`` and returns
    the stuck actual position + ``residual_*`` fields,
  - glide mode (``move_ms>0``) runs the post-slide converge stage
    to clean up macOS-style overshoot at the slide's final step,
  - a relative slide that the OS amplifies stops about where the target
    is instead of running the whole planned distance.
"""
from __future__ import annotations

import asyncio

import pytest

from clawtouch_mcp import cursor as _cursor_mod
from clawtouch_mcp.server import (
    MAX_CONSECUTIVE_MOVE_TIMEOUTS,
    MOVE_MAX_ITERS,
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


def _install_overshoot_bridge(server, *, accel: float, start: tuple[int, int]):
    """Replace the server's MockBridge.mouse_move with one that
    simulates pointer-ballistics amplification: the firmware emits
    ``dx`` but the cursor actually moves ``dx * accel``."""
    _cursor_mod._seed_fake_cursor(*start)

    async def amplified(x, y, *, relative=False):
        server.bridge._calls.append(("move", {"x": x, "y": y, "relative": relative}))
        scaled_x = round(x * accel)
        scaled_y = round(y * accel)
        _cursor_mod._update_fake_cursor(scaled_x, scaled_y, relative=relative)
        return True

    server.bridge.mouse_move = amplified


# ── 1. short-circuit when already on / within tolerance of target ──

def test_already_at_target_short_circuits_with_zero_iters(server):
    _cursor_mod._seed_fake_cursor(500, 400)
    result = _run(server._move_to_absolute(500, 400))
    assert result["converged"] is True
    assert result["iters"] == 0
    assert result["x"] == 500
    assert result["y"] == 400
    assert result["target_x"] == 500
    assert result["target_y"] == 400
    moves = [c for c in server.bridge._calls if c[0] == "move"]
    assert moves == []


def test_within_tolerance_short_circuits(server):
    # Start 2 px off target — within MOVE_TOLERANCE (5) so the loop
    # should treat it as converged without emitting any HID report.
    _cursor_mod._seed_fake_cursor(500 - 2, 400 + 2)
    result = _run(server._move_to_absolute(500, 400))
    assert result["converged"] is True
    assert result["iters"] == 0
    moves = [c for c in server.bridge._calls if c[0] == "move"]
    assert moves == []


# ── 2. simulated macOS overshoot converges in ≤ MOVE_MAX_ITERS ─────

def test_macos_overshoot_converges_within_max_iters(server):
    _install_overshoot_bridge(server, accel=1.1, start=(0, 0))
    result = _run(server._move_to_absolute(500, 400))
    assert result["converged"] is True, result
    assert 0 < result["iters"] <= MOVE_MAX_ITERS
    assert abs(result["x"] - 500) <= MOVE_TOLERANCE
    assert abs(result["y"] - 400) <= MOVE_TOLERANCE
    assert result["target_x"] == 500
    assert result["target_y"] == 400


# ── 3. stuck cursor bails after two corrections, returns actual ────

def test_cursor_stuck_bails_with_actual_position(server):
    """When mouse_move never moves the cursor (mock that drops the
    delta), converge must bail with ``converged=False`` / ``ok=False``,
    returning the stuck actual position rather than the target — agent
    inspects residual to decide whether to retry. It used to send the
    same correction MOVE_MAX_ITERS times; on a busy computer all of them
    landed in the end."""
    _cursor_mod._seed_fake_cursor(100, 100)

    async def noop_move(x, y, *, relative=False):
        server.bridge._calls.append(("move", {"x": x, "y": y, "relative": relative}))
        # Intentionally do NOT touch the dynamic cursor state.
        return True

    server.bridge.mouse_move = noop_move
    result = _run(server._move_to_absolute(800, 600))
    assert result["converged"] is False
    assert result["ok"] is False
    assert result["iters"] == 2
    assert result["x"] == 100
    assert result["y"] == 100
    assert result["target_x"] == 800
    assert result["target_y"] == 600
    assert result["residual_x"] == 700
    assert result["residual_y"] == 500
    assert "hint" in result
    moves = [c for c in server.bridge._calls if c[0] == "move"]
    assert len(moves) == 2


# ── 4. glide mode + macOS amplification: post-slide converge ──────

def test_stepped_mode_converges_after_slide(server):
    """Glide mode under simulated 110% amplification: the slide
    itself overshoots, then the post-slide converge stage pulls the
    cursor onto target."""
    _install_overshoot_bridge(server, accel=1.1, start=(0, 0))
    result = _run(server._stepped_move_to_absolute(500, 400, move_ms=100))
    assert result["converged"] is True, result
    assert result["stepped"] is True
    assert abs(result["x"] - 500) <= MOVE_TOLERANCE
    assert abs(result["y"] - 400) <= MOVE_TOLERANCE


def test_stepped_mode_converge_uses_full_iter_budget(server):
    """Glide-mode post-slide converge gets the FULL MOVE_MAX_ITERS
    budget (same as snap), NOT one fewer. The slide's final micro-step
    is itself ballistics-amplified, so it lands tens of px off — the
    same order as a cold-start move — and earns no smaller budget.
    (Regression: an earlier ``MOVE_MAX_ITERS - 1`` left glide landings
    4-7 px off that the click gate then refused; real-hardware mac
    dogfood 2026-06-04.) Use a cursor that moves but never gets there,
    and confirm it bails after exactly MOVE_MAX_ITERS."""
    _cursor_mod._seed_fake_cursor(0, 0)

    async def astray(x, y, *, relative=False):
        _cursor_mod._update_fake_cursor(0, 20, relative=True)
        return True

    server.bridge.mouse_move = astray
    result = _run(server._stepped_move_to_absolute(1500, 10, move_ms=100))
    assert result["converged"] is False
    assert result["iters"] == MOVE_MAX_ITERS


# ── 5. dead-device death-spiral guard (no full-budget grind) ──────

def test_dead_device_bails_early_on_consecutive_ack_timeouts(server):
    """A device that never ACKs (unplugged / firmware hung) must NOT grind
    through the full MOVE_MAX_ITERS at the per-ACK timeout each. converge
    bails after MAX_CONSECUTIVE_MOVE_TIMEOUTS un-ACKed reports, flags
    device_nonresponsive, and reports the (unmoved) actual position. This is
    the fix for the ~110 s single-move hang on a dead device."""
    # Sanity: the guard must actually be tighter than the full budget, else
    # this test would pass trivially.
    assert MAX_CONSECUTIVE_MOVE_TIMEOUTS < MOVE_MAX_ITERS
    _cursor_mod._seed_fake_cursor(100, 100)

    async def dead_move(x, y, *, relative=False):
        server.bridge._calls.append(("move", {"x": x, "y": y, "relative": relative}))
        return False  # firmware never ACKs

    server.bridge.mouse_move = dead_move
    result = _run(server._move_to_absolute(800, 600))
    assert result["ok"] is False
    assert result["converged"] is False
    assert result["device_nonresponsive"] is True
    assert result["iters"] == MAX_CONSECUTIVE_MOVE_TIMEOUTS
    assert result["x"] == 100 and result["y"] == 100   # never moved
    moves = [c for c in server.bridge._calls if c[0] == "move"]
    assert len(moves) == MAX_CONSECUTIVE_MOVE_TIMEOUTS  # not MOVE_MAX_ITERS


def test_dead_device_aborts_glide_without_running_converge(server):
    """Glide mode on a dead device aborts the slide after the consecutive-
    timeout threshold and does NOT run the post-slide converge stage (which
    would only re-spend the same ACK-timeout dead-air). ok:False so a
    dependent click won't fire."""
    _cursor_mod._seed_fake_cursor(0, 0)

    async def dead_move(x, y, *, relative=False):
        server.bridge._calls.append(("move", {"x": x, "y": y, "relative": relative}))
        return False

    server.bridge.mouse_move = dead_move
    result = _run(server._stepped_move_to_absolute(500, 400, move_ms=100))
    assert result["ok"] is False
    assert result["converged"] is False
    assert result["device_nonresponsive"] is True
    assert result["slide_acked"] is False
    moves = [c for c in server.bridge._calls if c[0] == "move"]
    # Bailed during the slide; far fewer than the steps + MOVE_MAX_ITERS the
    # old death-spiral would have emitted.
    assert len(moves) == MAX_CONSECUTIVE_MOVE_TIMEOUTS


def test_a_dead_device_is_not_waited_for(server, timed_host):
    host = timed_host(server, (100, 100))

    async def no_answer(x, y, *, relative=False):
        host.now += 1.0  # the bridge's timeout
        return False

    host.mouse_move = no_answer
    result = _run(server._stepped_move_to_absolute(500, 400, move_ms=100))
    assert result["device_nonresponsive"] is True
    assert host.now <= MAX_CONSECUTIVE_MOVE_TIMEOUTS * 1.0 + 2 * host.TICK


def test_single_transient_drop_does_not_trip_the_guard(server):
    """A lone non-ACK on an otherwise-live device must NOT abort the move —
    the counter resets on the next ACK, so the closed loop still converges."""
    _cursor_mod._seed_fake_cursor(100, 100)
    state = {"first": True}

    async def flaky_move(x, y, *, relative=False):
        server.bridge._calls.append(("move", {"x": x, "y": y, "relative": relative}))
        if state["first"]:
            state["first"] = False
            return False  # one transient drop, but cursor still moves
        _cursor_mod._update_fake_cursor(x, y, relative=relative)
        return True

    server.bridge.mouse_move = flaky_move
    result = _run(server._move_to_absolute(500, 400))
    assert result["converged"] is True       # rode through the single drop
    assert "device_nonresponsive" not in result


def test_stepped_mode_converges_under_strong_amplification(server):
    """Regression (real-hardware mac dogfood 2026-06-04): under stronger
    ballistics amplification the glide's post-slide residual needs MORE
    than the old 3-pass budget to settle. With the full MOVE_MAX_ITERS
    budget (and the looser MOVE_TOLERANCE) the move now converges and the
    click gate is no longer tripped on a 4-7 px near-miss. The same
    scenario at the old (3-iter / 3-px) calibration left converged=False.

    The original assertion here was ``iters > 3`` — a proxy for "the glide
    got the full budget" that only held while every pass shed a fixed ~30%
    of the residual. The loop now divides each command by a gain measured
    from the previous pass, so this converges in a couple of passes
    instead of five; pinning the old pass count would be pinning the old
    inefficiency. What must stay true is the budget, so that is asserted
    directly."""
    from clawtouch_mcp.server import MOVE_MAX_ITERS as _BUDGET
    _install_overshoot_bridge(server, accel=1.3, start=(0, 0))
    result = _run(server._stepped_move_to_absolute(1200, 800, move_ms=130))
    assert result["converged"] is True, result
    # None, where the slide happens to stop within tolerance of the target.
    assert result["iters"] <= _BUDGET, result
    assert abs(result["x"] - 1200) <= MOVE_TOLERANCE
    assert abs(result["y"] - 800) <= MOVE_TOLERANCE


@pytest.mark.parametrize("gain", [1.1, 1.2, 1.7, 2.5])
def test_an_amplified_slide_stops_about_where_the_target_is(
        server, timed_host, gain):
    """840 px in relative steps of about 33. Measured on Windows at 1.2x, the
    slide used to run its whole length and passed the target by 171 px
    before the converge stage brought it back."""
    host = timed_host(server, (0, 500), gain=gain)
    result = _run(server._stepped_move_to_absolute(840, 500, move_ms=400))
    assert result["converged"] is True and abs(result["x"] - 840) <= MOVE_TOLERANCE
    assert max(x for x, _ in host.path) <= 840 + 33 * gain


@pytest.mark.parametrize("target,ahead", [(160, 2), (140, 1), (100, 5)])
def test_a_reading_slightly_ahead_does_not_cost_the_last_step(
        server, timed_host, monkeypatch, target, ahead):
    """Scaled displays round the position. A step left out for a pixel or
    two ends up to a whole step short, within the tolerance of a reading
    that is off."""
    host = timed_host(server, (40, 500))
    monkeypatch.setattr("clawtouch_mcp.server.get_cursor_position", lambda: (
        host.cursor()[0] + (ahead if host.sent else 0), host.cursor()[1]))
    _run(server._stepped_move_to_absolute(target, 500, move_ms=100))
    assert host.path[-1] == (target, 500)


def test_a_diagonal_slide_allows_for_the_tolerance_on_each_axis(
        server, timed_host, monkeypatch):
    """4 px on both axes are 5.7 along the way, and still a reading the
    converge stage takes for arrived: the last step used to be left out."""
    host = timed_host(server, (102, 102))
    monkeypatch.setattr("clawtouch_mcp.server.get_cursor_position", lambda: tuple(
        v + (2 if host.sent else -2) for v in host.cursor()))
    _run(server._stepped_move_to_absolute(134, 134, move_ms=40))
    assert host.path[-1] == (136, 136)  # planned from 2 px too low


def test_a_slide_already_on_the_target_skips_its_last_step(server, timed_host):
    """Three of four 100 px steps, each amplified to 132, are 4 px short.
    The last step used to be sent all the same."""
    host = timed_host(server, (0, 500), gain=1.32)
    result = _run(server._stepped_move_to_absolute(400, 500, move_ms=40))
    assert [x for x, _ in host.path] == [0, 132, 264, 396]
    assert result["converged"] is True and result["iters"] == 0


@pytest.mark.parametrize("gain", [1.1, 1.2, 1.5, 2.0])
@pytest.mark.parametrize("start", [20, 100])
@pytest.mark.parametrize("x", [0, 2])
def test_a_slide_to_the_edge_of_the_screen_does_not_wait_there(
        server, timed_host, monkeypatch, x, start, gain):
    """Amplified, it is there early. What it sent after that could not show,
    and was waited for: half a second, or twice that."""
    host = timed_host(server, (start, 100), gain=gain)
    put = host._put
    monkeypatch.setattr(host, "_put", lambda x, y: put(max(x, 0), y))
    result = _run(server._tool_click(x=x, y=100, move_ms=300))
    assert result["ok"] is True and host.now <= 0.35
    host.let_everything_land()
    assert abs(host.clicks[0][0] - x) <= MOVE_TOLERANCE


@pytest.mark.parametrize("gain", [1.05, 1.2, 1.5])
@pytest.mark.parametrize("sideways", [-20, -5, 5, 10, 20])
def test_a_slide_is_there_once_the_longer_way_is_done(
        server, timed_host, monkeypatch, sideways, gain):
    """At the top edge, with a pixel left to the side. The steps that were
    meant to do that one went up as well, showed nothing, and were waited for
    twice."""
    host = timed_host(server, (500, 528), gain=gain)
    put = host._put
    monkeypatch.setattr(host, "_put", lambda x, y: put(x, max(y, 0)))
    result = _run(server._tool_click(x=500 + sideways, y=0, move_ms=1000))
    assert result["ok"] is True and host.now <= 1.1
    host.let_everything_land()
    x, y = host.clicks[0]
    assert max(abs(x - 500 - sideways), y) <= MOVE_TOLERANCE


def test_a_slide_that_is_there_sends_nothing_more(server, timed_host):
    """It went on as long as a step would not go 5 px too far, not counting
    what the OS makes of it. Where the computer was busy for longer than the
    server waits, the last 3 px landed as 8, after the click."""
    for start in range(0, 250, 15):
        host = timed_host(server, (500, 500), gain=2.5,
                          busy=(start / 1000, start / 1000 + 0.6))
        server._pointer_gain = 1.0
        result = _run(server._tool_click(x=570, y=500, move_ms=250))
        host.let_everything_land()
        assert result["ok"] is True, start
        assert abs(host.clicks[0][0] - 570) <= MOVE_TOLERANCE, start


@pytest.mark.parametrize("nth", range(3, 8))
def test_one_look_that_fails_does_not_end_a_drag(
        server, timed_host, monkeypatch, nth):
    """The third one is for the first step. That was left out, and the rest
    with it: the button went down and up in the same place. As the target was
    within the tolerance from the start, that was a success."""
    host = timed_host(server, (100, 100))
    looks = []

    def look():
        looks.append(host.cursor())
        return None if len(looks) == nth else looks[-1]

    monkeypatch.setattr("clawtouch_mcp.server.get_cursor_position", look)
    result = _run(server._tool_drag(
        from_x=100, from_y=100, to_x=105, to_y=95, move_ms=300))
    assert result["ok"] is True and len(looks) >= nth
    assert host.let_everything_land() == (105, 95)


@pytest.mark.parametrize("dx,dy,move_ms", [
    (840, 0, 400), (50, 0, 1000), (500, 0, 5000), (333, 0, 400), (7, 0, 300),
    (101, 1, 1000), (150, 50, 1000), (-331, 477, 300), (3, -2, 40), (0, 99, 990),
])
def test_a_slide_the_host_does_not_amplify_lands_exactly(
        server, timed_host, dx, dy, move_ms):
    """The early stop must not cost precision where nothing is amplified:
    the last planned step is the one that lands on the target, however
    small the steps are."""
    host = timed_host(server, (500, 500))
    result = _run(server._stepped_move_to_absolute(
        500 + dx, 500 + dy, move_ms=move_ms))
    assert host.path[-1] == (500 + dx, 500 + dy) and result["iters"] == 0
    assert all(min(0, dx) <= x - 500 <= max(0, dx) for x, _ in host.path)
    assert all(min(0, dy) <= y - 500 <= max(0, dy) for _, y in host.path)


@pytest.mark.parametrize("gain,slide_ends", [(1.0, 50), (1.2, 40), (2.0, 25)])
def test_steps_do_not_pile_up_on_a_busy_host(
        server, timed_host, gain, slide_ends):
    """While the host is busy the cursor stands still, at worst a few pixels
    from the target. That was read as having arrived, and the click landed
    95 px further, after the 17 steps sent in the meantime."""
    for start in range(0, slide_ends + 1, 5):  # 0.3 s long, at any moment
        host = timed_host(server, (100, 100), gain=gain,
                          busy=(start / 100, start / 100 + 0.3))
        result = _run(server._tool_click(x=195, y=100, move_ms=500))
        host.let_everything_land()
        assert result["ok"] is True, start
        (clicked_x, _), = host.clicks
        assert abs(clicked_x - 195) <= MOVE_TOLERANCE, start
        assert max(x for x, _ in host.path) <= 195 + 6 * gain + MOVE_TOLERANCE


@pytest.mark.parametrize("nth", range(2, 22))
def test_a_look_that_fails_says_nothing(server, timed_host, monkeypatch, nth):
    """The ``nth`` one does, with a pause at any moment. Taken for the cursor
    having moved, or for no reason to stop, it let the slide go on, and the
    click landed up to 12 px past the target."""
    failed = clicked = 0
    for start in range(0, 200, 10):
        host = timed_host(server, (100, 100), gain=2.0,
                          busy=(start / 1000, start / 1000 + 0.1))
        monkeypatch.setattr(host, "EACH", 0.008)
        server._pointer_gain = 1.0
        looks = []

        def look():
            looks.append(host.cursor())
            return None if len(looks) == nth else looks[-1]

        monkeypatch.setattr("clawtouch_mcp.server.get_cursor_position", look)
        result = _run(server._tool_click(x=220, y=100, move_ms=200))
        host.let_everything_land()
        assert len(host.clicks) == ("error" not in result), start
        assert all(abs(x - 220) <= MOVE_TOLERANCE for x, _ in host.clicks), start
        if len(looks) >= nth:  # only a late pause takes the most looks
            failed += 1
            clicked += len(host.clicks)
    # An error instead where the click depends on that look.
    assert failed >= 5 and clicked >= failed / 4


@pytest.mark.parametrize("start", [130, 140, 150])
def test_a_slide_ends_where_the_cursor_cannot_be_read(
        server, timed_host, monkeypatch, start):
    """Two looks in a row fail. Going on with the last position known, the
    slide was 15 px too long."""
    for nth in range(16, 26):
        host = timed_host(server, (100, 100), gain=1.5,
                          busy=(start / 1000, start / 1000 + 0.2))
        monkeypatch.setattr(host, "EACH", 0.008)
        server._pointer_gain = 1.0
        looks = []

        def look():
            looks.append(host.cursor())
            return None if len(looks) in (nth, nth + 1) else looks[-1]

        monkeypatch.setattr("clawtouch_mcp.server.get_cursor_position", look)
        result = _run(server._tool_click(x=220, y=100, move_ms=200))
        host.let_everything_land()
        assert len(host.clicks) == ("error" not in result), nth
        assert all(abs(x - 220) <= MOVE_TOLERANCE for x, _ in host.clicks), nth


@pytest.mark.parametrize("start", [75, 80, 85])
def test_steps_still_on_their_way_count_against_the_target(
        server, timed_host, monkeypatch, start):
    """The computer hangs for longer than a slide waits. As far as the cursor
    showed there was room for more steps, and once they all landed it was
    175 px past the target."""
    host = timed_host(server, (100, 100), gain=2.5,
                      busy=(start / 1000, start / 1000 + 0.6))
    monkeypatch.setattr(host, "EACH", 0.008)
    result = _run(server._tool_click(x=195, y=100, move_ms=200))
    host.let_everything_land()
    assert result["ok"] is True
    assert abs(host.clicks[0][0] - 195) <= MOVE_TOLERANCE
    assert max(x for x, _ in host.path) <= 195 + 40


def test_a_host_that_stays_slow_is_given_time_at_every_step(
        server, timed_host, monkeypatch):
    """60 ms for each report. The looks in vain were counted over the whole
    slide, and once they had run out the steps piled up."""
    host = timed_host(server, (100, 100), gain=1.5)
    monkeypatch.setattr(host, "LAG", 0.060)
    result = _run(server._tool_click(x=1100, y=100, move_ms=1500))
    host.let_everything_land()
    assert result["ok"] is True
    assert abs(host.clicks[0][0] - 1100) <= MOVE_TOLERANCE
    assert all(c - a >= host.LAG for a, c in zip(host.sent, host.sent[2:-1]))


@pytest.mark.parametrize("move_ms", [0, 200])
@pytest.mark.parametrize("gain", [1.1, 1.5, 2.0, 2.5])
def test_corrections_do_not_pile_up_on_a_busy_host(
        server, timed_host, gain, move_ms):
    """Each correction is for what is left as far as the cursor shows. While
    it did not show, the same one was sent again and again, and the click
    landed wherever they all added up to, or not at all."""
    for start in range(0, 30, 2):  # 0.3 s long, at any moment
        host = timed_host(server, (100, 100), gain=gain,
                          busy=(start / 100, start / 100 + 0.3))
        server._pointer_gain = 1.0
        result = _run(server._tool_click(x=500, y=100, move_ms=move_ms))
        host.let_everything_land()
        assert result["ok"] is True, start
        (clicked_x, _), = host.clicks
        assert abs(clicked_x - 500) <= MOVE_TOLERANCE, start
        assert max(x for x, _ in host.path) <= 100 + 400 * gain, start


@pytest.mark.parametrize("move_ms", [0, 300])
@pytest.mark.parametrize("distance", [6, 7, 8])
def test_a_short_move_with_a_very_slow_pointer(
        server, timed_host, distance, move_ms):
    """A correction of a few px moves the cursor by less than one there. It
    looks stuck, but the next one shows. Waited for half a second each, they
    added up to more than two."""
    host = timed_host(server, (100, 100), gain=1 / 16)
    result = _run(server._tool_click(
        x=100 + distance, y=100, move_ms=move_ms))
    assert host.now <= 1.3 + 2 * move_ms / 1000
    host.let_everything_land()
    assert result["ok"] is True
    assert abs(host.clicks[0][0] - 100 - distance) <= MOVE_TOLERANCE


@pytest.mark.parametrize("distance", [6, 7, 8])
def test_a_correction_of_a_few_px_is_not_waited_for(server, timed_host, distance):
    """A long move taught the server that the OS amplifies 2.5x, so it sends
    2 or 3 px. Slow movement is damped, and they do not show."""
    host = timed_host(server, (100, 100), gain=0.2)
    server._pointer_gain = 2.5
    result = _run(server._tool_click(x=100 + distance, y=100))
    assert result["ok"] is True and host.now <= 0.2


def test_the_last_correction_counts_too(server, timed_host):
    """The tenth one got the cursor there. Nobody looked, and the move was
    reported as failed."""
    host = timed_host(server, (100, 100), gain=1 / 16)
    result = _run(server._tool_click(x=162, y=100, move_ms=40))
    host.let_everything_land()
    assert result["ok"] is True and result["iters"] == MOVE_MAX_ITERS
    assert abs(host.clicks[0][0] - 162) <= MOVE_TOLERANCE


@pytest.mark.parametrize("held", [0.01, 0.1, 0.2, 0.5])
def test_a_correction_that_an_app_swallowed_is_sent_again(
        server, timed_host, held):
    """An app keeps the cursor where it is for a moment: what comes in is
    acknowledged, but lost."""
    host = timed_host(server, (100, 100))
    real = host._report

    def report(effect):
        real(effect if host.now >= held else lambda: None)

    host._report = report
    result = _run(server._tool_click(x=180, y=100))
    assert host.now <= 0.7
    host.let_everything_land()
    assert result["ok"] is True and host.clicks == [(180, 100)]


@pytest.mark.parametrize("distance,move_ms,gain,start,lengths", [
    # A correction, sent again as it did not show: one after the other.
    (12, 0, 1.0, 0, (560, 780)),
    (840, 0, 1.0, 0, (560, 780)),
    # The last steps, and then a correction on top of them.
    (840, 100, 1.0, 0, (600, 630, 1100, 1130)),
    (840, 100, 1.0, 90, (560,)),
    # Amplified, the slide is on the target half-way, the other half to come:
    # later, or just now.
    (50, 300, 2.0, 150, (620, 800, 1000)),
    (400, 100, 2.0, 40, (580,)),
    (95, 500, 2.0, 0, (740,)),
    # There as well, with the last few px to come: one step, two or three.
    (95, 200, 2.0, 110, (100,)),
    (28, 500, 2.0, 270, (100,)),
    (28, 500, 1.2, 420, (100,)),
    (28, 500, 2.0, 240, (420,)),
    # They count when the next step is checked against the target, too.
    (20, 100, 1.5, 80, (600, 800)),
    # The last step sent before the slide got there.
    (16, 300, 2.5, 110, (800,)),
])
def test_what_still_lands_is_waited_for_before_the_click(
        server, timed_host, monkeypatch, distance, move_ms, gain, start, lengths):
    """The computer is busy for longer than a move waits. What was sent in the
    meantime lands one by one, and for a moment the cursor is on the target."""
    for length in lengths:
        host = timed_host(server, (100, 100), gain=gain,
                          busy=(start / 1000, (start + length) / 1000))
        monkeypatch.setattr(host, "EACH", 0.008)
        server._pointer_gain = 1.0
        result = _run(server._tool_click(x=100 + distance, y=100, move_ms=move_ms))
        host.let_everything_land()
        assert result["ok"] is True, length
        assert abs(host.clicks[0][0] - 100 - distance) <= MOVE_TOLERANCE, length


@pytest.mark.parametrize("distance,gain,starts", [
    (30, 2.5, (138, 158, 186)), (30, 1.5, (278, 290, 318)),
    (20, 2.5, (110, 148, 178))])
def test_all_the_steps_that_were_held_up_land_before_the_click(
        server, timed_host, monkeypatch, distance, gain, starts):
    """Small steps and a timer that is precise: several were waiting when the
    computer went on. The cursor had moved with the first of them, which
    does not say that the others have landed, too."""
    for start in starts:
        host = timed_host(server, (100, 100), gain=gain,
                          busy=(start / 1000, start / 1000 + 0.2))
        for name, value in (("TICK", 0.001), ("ACK", 0.002), ("EACH", 0.008)):
            monkeypatch.setattr(host, name, value)
        server._pointer_gain = 1.0
        result = _run(server._tool_click(x=100 + distance, y=100, move_ms=500))
        host.let_everything_land()
        assert result["ok"] is True, start
        assert abs(host.clicks[0][0] - 100 - distance) <= MOVE_TOLERANCE, start


def test_a_glide_whose_steps_all_showed_is_clicked_at_once(server, timed_host):
    host = timed_host(server, (100, 100))
    _run(server._tool_click(x=500, y=100, move_ms=300))
    assert host.sent[-1] - host.sent[-2] == 2 * host.TICK  # MOVE_SETTLE_MS


@pytest.mark.parametrize("gain,iters", [(1.0, 1), (1.5, 2)])
def test_a_correction_that_shows_at_once_costs_one_look(
        server, timed_host, gain, iters):
    host = timed_host(server, (100, 100), gain=gain)
    result = _run(server._tool_click(x=500, y=100))
    assert result["ok"] is True and result["iters"] == iters
    assert host.sent[-1] == iters * 2 * host.TICK


@pytest.mark.parametrize("distance,iters", [(6, 3), (8, 2), (16, 2), (400, 2)])
def test_a_held_cursor_is_given_up_soon(server, timed_host, distance, iters):
    """Ten corrections went out before. Each is waited for, but half as long
    as the one before it."""
    host = timed_host(server, (100, 100), gain=0)
    result = _run(server._tool_click(x=100 + distance, y=100))
    assert result["ok"] is False and host.clicks == []
    assert result["iters"] == iters and host.now <= 1.0


def test_nothing_is_clicked_while_the_cursor_passes_the_target(
        server, timed_host, monkeypatch):
    """After a pause the reports that were waiting land one after another,
    the last of them perhaps past the target."""
    for start in range(0, 40, 4):
        host = timed_host(server, (100, 100),
                          busy=(start / 100, start / 100 + 0.3))
        monkeypatch.setattr(host, "EACH", 0.020)
        result = _run(server._tool_click(x=200, y=100, move_ms=300))
        host.let_everything_land()
        assert result["ok"] is True and host.clicks == [(200, 100)], start


@pytest.mark.parametrize("x", [150, 200, 500, 940])
@pytest.mark.parametrize("move_ms", [40, 100, 300])
def test_a_slide_on_a_slow_host(server, timed_host, monkeypatch, x, move_ms):
    """Every step shows 40 ms after it went out. It is waited for, the last
    one too, but no longer than that: 62 ms a step."""
    host = timed_host(server, (100, 100))
    monkeypatch.setattr(host, "LAG", 0.040)
    result = _run(server._tool_click(x=x, y=100, move_ms=move_ms))
    slide = host.sent[:-1]
    host.let_everything_land()
    assert result["ok"] is True and host.clicks == [(x, 100)]
    assert slide[-1] - slide[0] <= max(move_ms / 1000, 4 * host.TICK * len(slide))


# "." is where the cursor was, "?" a look that fails, letters are elsewhere.
@pytest.mark.parametrize("looks,stop,follows,waited", [
    ("a", True, True, 0),
    ("...a", False, True, 3),
    ("?a", False, True, 1),
    (".?a", False, True, 2),
    ("..abcc", True, True, 5),
    (".?aa", True, True, 3),
    (".", True, False, 16),  # half a second
    ("?", True, False, 16),
])
def test_waiting_for_the_cursor_to_follow(
        server, timed_host, monkeypatch, looks, stop, follows, waited):
    timed_host(server, (0, 0))
    seen = []

    def look():
        seen.append(looks[min(len(seen), len(looks) - 1)])
        return {"?": None, ".": (0, 0)}.get(seen[-1], (ord(seen[-1]), 0))

    monkeypatch.setattr("clawtouch_mcp.server.get_cursor_position", look)
    assert _run(server._follows((0, 0), stop=stop)) is follows
    assert len(seen) - 1 == waited


@pytest.mark.parametrize("looks,alone,follows,waited", [
    ("a", True, True, 0),
    ("abb", False, True, 2),  # what came before it may still land
    (".a", True, False, 0),
    ("?a", False, False, 0),
])
def test_one_look_where_there_is_no_time_to_wait(
        server, timed_host, monkeypatch, looks, alone, follows, waited):
    timed_host(server, (0, 0))
    seen = []

    def look():
        seen.append(looks[len(seen)])
        return {"?": None, ".": (0, 0)}.get(seen[-1], (ord(seen[-1]), 0))

    monkeypatch.setattr("clawtouch_mcp.server.get_cursor_position", look)
    assert _run(server._follows((0, 0), 0, alone=alone)) is follows
    assert len(seen) - 1 == waited


def test_the_last_step_is_read_once_all_of_it_shows(server, timed_host):
    """The board makes several reports of a step longer than 127 px, and
    the first of them shows before the last one has gone out."""
    host = timed_host(server, (100, 100))

    async def in_two_parts(x, y, *, relative=False):
        host._calls.append(("move", {"x": x, "y": y}))
        for part, shows in ((127, 0), (x - 127, host.LAG)):
            host._coming.append((host.now + shows, lambda d=part: host._put(
                host._at[0] + d, 100)))
        host.now += host.ACK
        return True

    host.mouse_move = in_two_parts
    result = _run(server._stepped_move_to_absolute(1100, 100, move_ms=40))
    assert [c[1]["x"] for c in host._calls] == [250] * 4
    assert result["iters"] == 0 and host.path[-1] == (1100, 100)


@pytest.mark.parametrize("gain", [0.25, 0.3, 0.5, 0.9])
@pytest.mark.parametrize("distance", [12, 20, 40])
def test_steps_too_small_to_show_do_not_hold_a_glide_up(
        server, timed_host, distance, gain):
    """Windows, macOS and libinput all damp slow movement, so a short drag's
    steps of 1 or 2 px do not each move the cursor by a whole one."""
    host = timed_host(server, (100, 100), gain=gain)
    _run(server._stepped_move_to_absolute(100 + distance, 100, move_ms=300))
    slide = [t for t in host.sent if t < 0.3]
    assert slide[-1] >= 0.25
    assert max(b - a for a, b in zip(slide, slide[1:])) <= 4 * host.TICK


@pytest.mark.parametrize("gain", [0.25, 0.3, 0.5])
@pytest.mark.parametrize("distance", [6, 7, 8])
def test_the_end_of_a_short_slow_glide_is_not_waited_for_in_vain(
        server, timed_host, distance, gain):
    """The cursor is within the tolerance almost from the start, and its last
    px does not show. Only where the steps were amplified would it matter."""
    host = timed_host(server, (100, 100), gain=gain)
    result = _run(server._tool_click(x=100 + distance, y=100, move_ms=300))
    assert result["ok"] is True and host.now <= 0.3 + 8 * host.TICK


def test_a_cursor_that_does_not_follow_is_not_waited_for_every_time(
        server, timed_host):
    """Some apps keep the cursor where it is during a drag. Once in the
    slide, half a second, and once when it is corrected."""
    host = timed_host(server, (100, 100), gain=0)
    result = _run(server._stepped_move_to_absolute(500, 100, move_ms=400))
    assert result["converged"] is False
    assert host.now <= 0.4 + 2 * 0.5 + 0.35 + 4 * host.TICK


def test_strong_windows_style_amplification_converges(server):
    """Windows with "Enhanced pointer precision" (the shipped default)
    amplifies a large HID delta ~2.5x — measured on real hardware, not
    assumed: commanding 127 px moved the cursor 319, commanding -1000
    moved -2516.

    A loop that commands the raw residual cannot converge at that gain: it
    overshoots by 150% every pass and oscillates until the budget runs
    out, which is exactly what a long click across a wide desktop did.
    Dividing by a gain learned from the previous pass fixes it without any
    per-platform ballistics table."""
    _install_overshoot_bridge(server, accel=2.5, start=(0, 0))
    result = _run(server._move_to_absolute(1800, 1000))
    assert result["converged"] is True, result
    assert abs(result["x"] - 1800) <= MOVE_TOLERANCE, result
    assert abs(result["y"] - 1000) <= MOVE_TOLERANCE, result


@pytest.mark.parametrize("distance", [6, 8, 11])
def test_a_host_at_exactly_twice_the_speed_converges(server, distance):
    """Commanding what is left lands as far on the other side there, and
    distances this short are not measured: the loop took it for crawling
    and bounced around the target until it gave up."""
    _install_overshoot_bridge(server, accel=2.0, start=(500, 500))
    result = _run(server._move_to_absolute(500 + distance, 500))
    assert result["converged"] is True and result["iters"] == 2


def test_arriving_teaches_nothing_about_the_gain(server):
    """On the far side of the target, barely closer, but within tolerance:
    that can be a rounded or jittery reading (macOS). The estimate carries
    over, so a guess made from it would cost the next move."""
    gain, _ = server._update_gain(1.0, (6, 0, (494, 500)), (505, 500), 500, 500, 6)
    assert gain <= 1.0


def test_a_damping_host_also_converges(server):
    """The estimator must work in both directions — a host that moves the
    cursor LESS than commanded (pointer speed turned down) would stall a
    loop that only ever divided by a number bigger than one."""
    _install_overshoot_bridge(server, accel=0.4, start=(0, 0))
    result = _run(server._move_to_absolute(1500, 800))
    assert result["converged"] is True, result
    assert abs(result["x"] - 1500) <= MOVE_TOLERANCE, result


def test_gain_estimate_ignores_an_edge_clipped_pass(server):
    """A move clipped by the screen edge travelled less than the OS would
    have moved it. Folding that into the estimate would teach the loop the
    host damps input and make it overshoot harder on the next pass — the
    opposite of the truth."""
    server.config.screen_w = 1920
    server.config.screen_h = 1080
    gain, residual = server._update_gain(
        2.5,
        # commanded +400 in x, but the cursor stopped dead on the right edge
        (400, 0, (1600, 500)),
        (1919, 500), 1000, 500, None,
    )
    assert gain == 2.5, "an edge-clipped axis must not move the estimate"
    assert residual == 919


def test_pointer_gain_survives_between_moves(server):
    """The gain describes the HOST's mouse settings, not one move. Relearning
    it from scratch every time costs a wasted overshoot per click — visible
    as the cursor flying past the target and coming back."""
    _install_overshoot_bridge(server, accel=2.5, start=(0, 0))
    first = _run(server._move_to_absolute(1500, 900))
    assert first["converged"] is True, first
    learned = server._pointer_gain
    assert 2.0 < learned < 3.0, learned

    _cursor_mod._seed_fake_cursor(0, 0)
    second = _run(server._move_to_absolute(1500, 900))
    assert second["converged"] is True, second
    assert second["iters"] <= first["iters"], (first, second)


def test_a_stale_gain_does_not_strand_a_short_move(server):
    """The counter-example that carrying the gain across moves creates.

    Learn a gain of 2.5, then have the host change under us (the user
    turns pointer speed down, an RDP session takes over, the mouse is
    swapped) so the real gain is 0.25. A short move now commands
    `24 / 2.5 = 10` px, which is under the sampling floor: the estimate
    can never be re-measured, and each pass creeps 2 px. Ten passes later
    it has gone nowhere — strictly worse than never having persisted the
    gain at all.

    The escape is that a pass which teaches nothing AND barely moves walks
    the estimate back toward 1.0, which makes the next command big enough
    to measure.
    """
    _install_overshoot_bridge(server, accel=2.5, start=(0, 0))
    first = _run(server._move_to_absolute(1500, 900))
    assert first["converged"] is True, first
    assert server._pointer_gain > 2.0, server._pointer_gain

    # Same server, different world: 10x less pointer movement per delta.
    _install_overshoot_bridge(server, accel=0.25, start=(1000, 600))
    result = _run(server._move_to_absolute(1024, 624))
    assert result["converged"] is True, (result, server._pointer_gain)
    assert abs(result["x"] - 1024) <= MOVE_TOLERANCE, result


def test_a_position_beyond_the_bounds_is_not_read_as_an_edge_clip(server):
    """The boundary test is equality, not a range.

    A cursor pinned AT the edge really was clipped, and its ratio
    understates the gain. A cursor reported BEYOND the edge was not
    clipped by anything — a real OS never puts it there — so discarding
    that sample threw away the only measurement available and left the
    loop unable to learn at all.
    """
    server.config.screen_w = 1920
    server.config.screen_h = 1080
    gain, _ = server._update_gain(
        1.0, (1000, 0, (0, 500)), (2500, 500), 4000, 500, None)
    assert abs(gain - 2.5) < 1e-6, gain

    pinned, _ = server._update_gain(
        1.0, (1000, 0, (1500, 500)), (1919, 500), 4000, 500, None)
    assert pinned == 1.0, "a pass pinned at the edge must not move the estimate"
