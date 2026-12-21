# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: 2026 Beijing Tinqiao Technology Co., Ltd.
"""Absolute-pointer hop (firmware 1.2+, MOUSE_MOVE_ABS 0x15).

A snap move may start with ONE absolute report and let the existing
converge loop finish; a glide makes every step that way. What is pinned
here:

  - the bridge maps ACK / ERROR(UNKNOWN_COMMAND) / anything else to
    "ok" / "unsupported" / "failed", and stops asking after the firmware
    said it does not know the opcode — until the next connect;
  - the server converts a pixel on the primary monitor to 1..32767 the way
    Windows was measured to map it, and never sends (0, 0), which Windows
    drops;
  - the hop is skipped off Windows, off the primary monitor, under
    --no-abs-pointer, and in --mock;
  - a hop that lands where the mapping did not predict switches hops off
    for good, and the converge loop still delivers the move;
  - the converge loop always runs after a hop, so a hop can never be what
    vouches for a move;
  - a glide (``move_ms``, ``hid.drag``) goes along the straight line in
    absolute steps, with or without a button held, and falls back to
    relative steps exactly where a hop would not be used.
"""
from __future__ import annotations

import asyncio
import sys
from types import SimpleNamespace

import pytest

from clawtouch_mcp import cursor as _cursor_mod
from clawtouch_mcp import server as server_mod
from clawtouch_mcp.bridge import SerialHidBridge
from clawtouch_mcp.protocol import ABS_POINTER_MAX, CommandType, ErrorCode
from clawtouch_mcp.server import (
    ABS_HOP_TRUST_PX,
    ClawTouchMcpServer,
    MockBridge,
    ServerConfig,
)

PRIMARY = (5120, 1440)


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


# ── bridge ──────────────────────────────────────────────────────────


def _bridge_answering(*responses):
    bridge = SerialHidBridge("/dev/null", baudrate=115200)
    sent = []
    queue = list(responses)

    async def fake_send_raw(cmd):
        sent.append(cmd)
        return queue.pop(0)

    bridge._send_raw = fake_send_raw
    return bridge, sent


def _ack():
    return SimpleNamespace(cmd_type=CommandType.ACK, payload=b"")


def _err(code, tail=b""):
    return SimpleNamespace(cmd_type=CommandType.ERROR, payload=bytes([code]) + tail)


def test_bridge_ok_sends_move_abs_frame():
    bridge, sent = _bridge_answering(_ack())
    assert asyncio.run(bridge.mouse_move_absolute(16387, 9)) == "ok"
    assert sent[0].cmd_type == CommandType.MOUSE_MOVE_ABS
    assert sent[0].payload == bytes([0x03, 0x40, 0x09, 0x00])


def test_bridge_unknown_command_is_unsupported_and_remembered():
    bridge, sent = _bridge_answering(_err(ErrorCode.UNKNOWN_COMMAND, b"0x15"))
    assert asyncio.run(bridge.mouse_move_absolute(1, 1)) == "unsupported"
    # No second frame: the answer is remembered for this connection.
    assert asyncio.run(bridge.mouse_move_absolute(1, 1)) == "unsupported"
    assert len(sent) == 1
    # An older firmware answering as documented is not a device fault.
    assert bridge._last_error_detail is None


def test_bridge_forgets_unsupported_on_connect():
    """A replug can bring different firmware, so connect() re-arms the
    probe. connect() itself is not run (it would open a port); the reset
    it performs is."""
    bridge, _ = _bridge_answering(_err(ErrorCode.UNKNOWN_COMMAND))
    asyncio.run(bridge.mouse_move_absolute(1, 1))
    assert bridge._abs_unsupported is True
    import inspect
    assert "self._abs_unsupported = False" in inspect.getsource(SerialHidBridge.connect)


@pytest.mark.parametrize("resp", [None, _err(ErrorCode.INVALID_PAYLOAD)])
def test_bridge_other_answers_are_failed_not_unsupported(resp):
    bridge, sent = _bridge_answering(resp, _ack())
    assert asyncio.run(bridge.mouse_move_absolute(5, 5)) == "failed"
    # Not remembered: a timeout says nothing about the firmware.
    assert asyncio.run(bridge.mouse_move_absolute(5, 5)) == "ok"
    assert len(sent) == 2


# ── server ──────────────────────────────────────────────────────────


class _AbsBridge(MockBridge):
    """MockBridge whose firmware has an absolute pointer. ``land`` maps a
    sent (nx, ny) to where the OS puts the cursor; the default is the
    Windows mapping measured on hardware (primary monitor, floor)."""

    def __init__(self, land=None, status="ok"):
        super().__init__()
        self.status = status
        self.land = land or (lambda nx, ny: (
            nx * PRIMARY[0] // (ABS_POINTER_MAX + 1),
            ny * PRIMARY[1] // (ABS_POINTER_MAX + 1)))

    async def mouse_move_absolute(self, x, y):
        self._calls.append(("move_abs", {"x": x, "y": y}))
        if self.status == "ok":
            _cursor_mod._update_fake_cursor(*self.land(x, y), relative=False)
        return self.status


@pytest.fixture
def win(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(server_mod, "_detect_screen", lambda: PRIMARY)
    _cursor_mod._seed_fake_cursor(3782, 1053)


def _server(bridge, **cfg):
    srv = ClawTouchMcpServer(ServerConfig(screen_w=7680, screen_h=1440, mock=True, **cfg))
    srv.bridge = bridge
    return srv


def _calls(bridge, kind):
    return [c for c in bridge._calls if c[0] == kind]


@pytest.mark.parametrize("tx,ty", [(0, 0), (2560, 720), (5119, 1439), (1, 1), (4097, 3)])
def test_hop_lands_on_the_pixel_and_converge_confirms(win, tx, ty):
    bridge = _AbsBridge()
    srv = _server(bridge)
    result = _run(srv._move_to_absolute(tx, ty))
    assert result["abs_hop"] is True
    assert result["converged"] is True and result["iters"] == 0
    assert (result["x"], result["y"]) == (tx, ty)
    assert _calls(bridge, "move") == []  # no relative leg was needed
    (_, sent), = _calls(bridge, "move_abs")
    assert 1 <= sent["x"] <= ABS_POINTER_MAX and 1 <= sent["y"] <= ABS_POINTER_MAX


def test_hop_never_sends_zero_zero(win):
    """Windows drops an absolute report of exactly (0, 0) (measured)."""
    bridge = _AbsBridge()
    _run(_server(bridge)._move_to_absolute(0, 0))
    (_, sent), = _calls(bridge, "move_abs")
    assert (sent["x"], sent["y"]) != (0, 0)


def test_hop_skipped_off_the_primary_monitor(win):
    """Windows maps the absolute pointer to the primary monitor only; a
    point on the secondary goes the relative way."""
    bridge = _AbsBridge()
    result = _run(_server(bridge)._move_to_absolute(6000, 700))
    assert "abs_hop" not in result
    assert _calls(bridge, "move_abs") == []
    assert result["converged"] is True


def test_hop_skipped_off_windows(win, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    bridge = _AbsBridge()
    result = _run(_server(bridge)._move_to_absolute(100, 100))
    assert _calls(bridge, "move_abs") == [] and "abs_hop" not in result


def test_hop_skipped_with_no_abs_pointer_flag(win):
    bridge = _AbsBridge()
    result = _run(_server(bridge, abs_pointer=False)._move_to_absolute(100, 100))
    assert _calls(bridge, "move_abs") == [] and "abs_hop" not in result


def test_mock_bridge_stays_on_the_relative_path(win):
    bridge = MockBridge()
    result = _run(_server(bridge)._move_to_absolute(100, 100))
    assert "abs_hop" not in result
    assert _calls(bridge, "move")  # relative moves did the work


@pytest.mark.parametrize("status", ["unsupported", "failed"])
def test_hop_that_does_not_ack_falls_back_to_relative(win, status):
    bridge = _AbsBridge(status=status)
    result = _run(_server(bridge)._move_to_absolute(400, 300))
    assert "abs_hop" not in result
    assert result["converged"] is True
    assert _calls(bridge, "move")


def test_hop_that_misses_switches_hops_off_and_the_move_still_lands(win):
    """A mapping other than the measured one (here: the whole 7680-wide
    virtual desktop) must not be trusted again, and the converge loop must
    still deliver the cursor."""
    virtual = lambda nx, ny: (nx * 7680 // (ABS_POINTER_MAX + 1),  # noqa: E731
                              ny * 1440 // (ABS_POINTER_MAX + 1))
    bridge = _AbsBridge(land=virtual)
    srv = _server(bridge)
    first = _run(srv._move_to_absolute(2000, 700))
    assert "abs_hop" not in first
    assert first["converged"] is True and (first["x"], first["y"]) == (2000, 700)
    assert srv._abs_hop_off and "px off" in srv._abs_hop_off
    _run(srv._move_to_absolute(100, 100))
    assert len(_calls(bridge, "move_abs")) == 1  # never tried again


def test_hop_within_trust_is_kept(win):
    off = ABS_HOP_TRUST_PX  # exactly at the limit still counts as landed
    bridge = _AbsBridge(land=lambda nx, ny: (500 + off, 400))
    srv = _server(bridge)
    result = _run(srv._move_to_absolute(500, 400))
    assert result["abs_hop"] is True and srv._abs_hop_off is None
    assert result["converged"] is True and (result["x"], result["y"]) == (500, 400)


@pytest.mark.parametrize("move_ms", [0, 400])
def test_a_busy_host_is_not_taken_for_a_wrong_mapping(win, timed_host, move_ms):
    """One look 20 ms after the report switched hops off for good when the
    host was busy just then, with a correction sent on top."""
    srv = _server(None)
    end = move_ms / 1000
    host = timed_host(srv, (3782, 1053), absolute=True, busy=(end - 0.05, end + 0.15))
    result = _run(srv._tool_click(x=400, y=300, move_ms=move_ms))
    host.let_everything_land()
    assert host.clicks == [(400, 300)] and _calls(host, "move") == []
    assert result["abs_hop"] is True and srv._abs_hop_off is None


@pytest.mark.parametrize("distance", [8, 12])  # 8 px off is still trusted
@pytest.mark.parametrize("move_ms,lengths", [
    (0, (560, 1060)), (100, (610, 640, 1110, 1140))])
def test_a_report_that_lands_late_is_waited_for_before_the_click(
        win, timed_host, monkeypatch, move_ms, lengths, distance):
    """The host is busy for longer than a move waits. The absolute reports then
    put the cursor on the target, with a relative correction right behind."""
    for length in lengths:
        srv = _server(None)
        host = timed_host(srv, (100, 300), absolute=True, busy=(0, length / 1000))
        monkeypatch.setattr(host, "EACH", 0.008)
        result = _run(srv._tool_click(x=100 + distance, y=300, move_ms=move_ms))
        host.let_everything_land()
        assert result["ok"] is True, length
        assert abs(host.clicks[0][0] - 100 - distance) <= server_mod.MOVE_TOLERANCE, length


def test_a_hop_that_seemed_to_fail_may_still_land(win, timed_host, monkeypatch):
    """A garbled answer comes back at once, not after the timeout."""
    srv = _server(None)
    host = timed_host(srv, (100, 300), absolute=True)
    monkeypatch.setattr(host, "LAG", 0.024)
    monkeypatch.setattr(host, "EACH", 0.015)
    real = host.mouse_move_absolute

    async def garbled(x, y):
        await real(x, y)
        return "failed"

    host.mouse_move_absolute = garbled
    result = _run(srv._tool_click(x=500, y=300))
    host.let_everything_land()
    assert result["ok"] is True and host.clicks == [(500, 300)]


def test_a_last_step_that_seemed_to_fail_may_still_land(
        win, timed_host, monkeypatch):
    """Its answer was garbled while the host was busy. The step then landed
    right before the correction, which took the click 54 px past the target."""
    for start in range(50, 130, 5):
        srv = _server(None)
        host = timed_host(srv, (100, 300), gain=1.5, absolute=True,
                          busy=(start / 1000, start / 1000 + 0.1))
        monkeypatch.setattr(host, "EACH", 0.008)
        real = host.mouse_move_absolute

        async def garbled(x, y, real=real):
            await real(x, y)
            on_target = x * 5120 // 32768 == 220
            return "failed" if on_target else "ok"

        host.mouse_move_absolute = garbled
        result = _run(srv._tool_click(x=220, y=300, move_ms=100))
        host.let_everything_land()
        assert result["ok"] is True, start
        assert abs(host.clicks[0][0] - 220) <= server_mod.MOVE_TOLERANCE, start


# "x" is on the target, "." and "," are elsewhere, "?" a look that fails.
@pytest.mark.parametrize("looks,arrives,looked", [
    ("x", True, 1),
    (".xx", True, 3),
    ("?xx", True, 3),
    (".x,.xx", True, 6),  # a hand on the mouse, across it and back
    (".x," * 6, False, 16),  # half a second
    (".", False, 16),
])
def test_arriving(win, timed_host, monkeypatch, looks, arrives, looked):
    srv = _server(None)
    timed_host(srv, (0, 0))
    seen = []

    def look():
        seen.append(looks[min(len(seen), len(looks) - 1)])
        return {"x": (400, 300), ".": (380, 300), ",": (420, 300)}.get(seen[-1])

    monkeypatch.setattr(server_mod, "get_cursor_position", look)
    assert _run(srv._arrives(400, 300)) is arrives and len(seen) == looked


def test_older_firmware_moves_as_fast_as_before(win, timed_host):
    srv = _server(None)
    host = timed_host(srv, (100, 300))
    result = _run(srv._tool_click(x=500, y=300))
    assert result["ok"] is True and host.sent[-1] == 2 * host.TICK


@pytest.mark.parametrize("last_step", range(5, 10))
def test_a_last_step_still_on_its_way_is_waited_for(
        win, timed_host, monkeypatch, last_step):
    """A few px short of the target the cursor counted as having arrived,
    yet not as on target: a correction went out every 20 ms until the host
    had time for all of them."""
    srv = _server(None)
    host = timed_host(srv, (400 - 4 * last_step, 300), absolute=True,
                      busy=(0.022, 0.2))
    monkeypatch.setattr(host, "TICK", 0.001)
    _run(srv._tool_click(x=400, y=300, move_ms=4))
    host.let_everything_land()
    # The four reports went out at 0, 6, 12 and 18 ms; only the last was late.
    assert [x for x, _ in host.path][-2:] == [400 - last_step, 400]
    assert host.clicks == [(400, 300)] and _calls(host, "move") == []


@pytest.mark.parametrize("move_ms", [0, 100])
def test_one_failed_reading_is_not_an_answer(win, timed_host, monkeypatch, move_ms):
    srv = _server(None)
    host = timed_host(srv, (3782, 1053), absolute=True)
    looks = []

    def cursor():
        looks.append(host.cursor())
        sent = len(_calls(host, "move_abs"))
        if sent and looks[-1] == (400, 300) and looks.count((400, 300)) == 1:
            return None
        return looks[-1]

    monkeypatch.setattr(server_mod, "get_cursor_position", cursor)
    result = _run(srv._tool_click(x=400, y=300, move_ms=move_ms))
    host.let_everything_land()
    assert host.clicks == [(400, 300)] and result["abs_hop"] is True
    assert _calls(host, "move") == [] and srv._abs_hop_off is None


# ── glides ─────────────────────────────────────────────────────────


def test_glide_goes_straight_to_the_target_in_absolute_steps(win, timed_host):
    """The relative glide ran past the target and came back (171 px on an
    840 px drag, measured): Windows amplifies every relative step."""
    srv = _server(None)
    host = timed_host(srv, (3782, 1053), absolute=True)
    result = _run(srv._stepped_move_to_absolute(400, 300, move_ms=200))
    assert _calls(host, "move") == []
    assert len(host.path) > 10 and host.path[-1] == (400, 300)
    assert host.path == sorted(host.path, reverse=True)  # never back
    for x, y in host.path:
        assert abs(y - (300 + (x - 400) * 753 / 3382)) <= 1
    assert result["abs_hop"] is True and result["converged"] is True
    assert result["iters"] == 0


def test_a_busy_host_does_not_hold_an_absolute_glide_up(win, timed_host):
    """Absolute steps do not add up, so none has to wait for the one before
    it to show."""
    srv = _server(None)
    host = timed_host(srv, (100, 300), absolute=True, busy=(0.05, 0.35))
    result = _run(srv._tool_click(x=500, y=300, move_ms=400))
    assert host.now <= 0.4 + 3 * host.TICK
    host.let_everything_land()
    assert result["ok"] is True and host.clicks == [(500, 300)]


def test_drag_glides_in_absolute_steps_with_the_button_down(win, timed_host):
    srv = _server(None)
    host = timed_host(srv, (3782, 1053), absolute=True)
    out = _run(srv._tool_drag(from_x=100, from_y=100, to_x=900, to_y=500))
    assert out["ok"] is True and (out["to_x"], out["to_y"]) == (900, 500)
    first, down, *steps, up = [c[0] for c in host._calls]
    assert (first, down, up) == ("move_abs", "button_down", "button_up")
    assert len(steps) > 10 and set(steps) == {"move_abs"}
    path = host.path[1:]
    assert path[0] == (100, 100) and path[-1] == (900, 500)
    assert path == sorted(path)  # never past the target, never back
    assert not srv._buttons_held


@pytest.mark.parametrize("start,target", [
    ((100, 100), (6000, 700)),   # target on the secondary monitor
    ((6000, 700), (100, 100)),   # start on the secondary monitor
])
def test_glide_off_the_primary_monitor_stays_relative(win, start, target):
    _cursor_mod._seed_fake_cursor(*start)
    bridge = _AbsBridge()
    result = _run(_server(bridge)._stepped_move_to_absolute(*target, move_ms=100))
    assert _calls(bridge, "move_abs") == [] and "abs_hop" not in result
    assert result["converged"] is True and (result["x"], result["y"]) == target


def test_glide_stays_relative_with_hops_off(win):
    bridge = _AbsBridge()
    srv = _server(bridge, abs_pointer=False)
    result = _run(srv._stepped_move_to_absolute(400, 300, move_ms=100))
    assert _calls(bridge, "move_abs") == [] and "abs_hop" not in result
    assert (result["x"], result["y"]) == (400, 300)


def test_glide_on_older_firmware_goes_on_with_relative_steps(win):
    """The first step is where a pre-1.2 firmware says it does not know the
    opcode; that step must be made again the relative way, not lost."""
    bridge = _AbsBridge(status="unsupported")
    result = _run(_server(bridge)._stepped_move_to_absolute(400, 300, move_ms=100))
    assert len(_calls(bridge, "move_abs")) == 1
    moves = [c for _, c in _calls(bridge, "move")]
    assert len(moves) >= 4
    assert (sum(m["x"] for m in moves), sum(m["y"] for m in moves)) == (-3382, -753)
    assert "abs_hop" not in result and result["iters"] == 0


def test_dead_device_aborts_an_absolute_glide(win):
    bridge = _AbsBridge(status="failed")

    async def no_answer(x, y, *, relative=False):
        bridge._calls.append(("move", {"x": x, "y": y}))
        return False

    bridge.mouse_move = no_answer
    result = _run(_server(bridge)._stepped_move_to_absolute(400, 300, move_ms=200))
    assert result["ok"] is False and result["device_nonresponsive"] is True
    assert len(bridge._calls) == server_mod.MAX_CONSECUTIVE_MOVE_TIMEOUTS


@pytest.mark.parametrize("start", [(3782, 1053), (440, 300)])
@pytest.mark.parametrize("bad", ["first", "middle", "last"])
@pytest.mark.parametrize("landed", [False, True])
@pytest.mark.parametrize("after", [0.0046, 1.0])
def test_a_failed_absolute_step_leaves_the_rest_to_relative_ones(
        win, timed_host, start, bad, landed, after):
    """A board whose absolute pointer fails is not a dead one, and the step
    may or may not have moved the cursor, or not yet: a garbled answer comes
    at once, a missing one after the bridge's timeout. Taking a step of 4 px
    for made when it was not ends within the tolerance, so nothing corrects
    it."""
    srv = _server(None)
    host = timed_host(srv, start, absolute=True)
    _run(srv._stepped_move_to_absolute(400, 300, move_ms=100))
    count = len(_calls(host, "move_abs"))
    bad = {"first": 1, "middle": count // 2, "last": count}[bad]

    host = timed_host(srv, start, absolute=True)
    plain = host.mouse_move_absolute

    async def failing(x, y):
        if len(_calls(host, "move_abs")) + 1 < bad:
            return await plain(x, y)
        answered = host.now + after
        if landed:
            await plain(x, y)
        else:
            host._calls.append(("move_abs", {"x": x, "y": y}))
        host.now = answered
        return "failed"

    host.mouse_move_absolute = failing
    result = _run(srv._stepped_move_to_absolute(400, 300, move_ms=100))
    assert len(_calls(host, "move_abs")) == bad
    assert result["ok"] is True and (result["x"], result["y"]) == (400, 300)
    assert result["slide_acked"] is False
    assert srv._abs_hop_off is None and "abs_hop" not in result


def test_glide_that_misses_still_lands(win):
    """The converge stage finishes it. What a miss says about the mapping is
    left to the hops, which have nothing else going on."""
    bridge = _AbsBridge(land=lambda nx, ny: (nx * 7680 // (ABS_POINTER_MAX + 1),
                                             ny * 1440 // (ABS_POINTER_MAX + 1)))
    srv = _server(bridge)
    result = _run(srv._stepped_move_to_absolute(2000, 700, move_ms=100))
    assert "abs_hop" not in result and srv._abs_hop_off is None
    assert result["converged"] is True and (result["x"], result["y"]) == (2000, 700)


# ── held buttons, and the one width with no exact mapping ──────────


def test_no_hop_while_a_button_is_held(win):
    """A hop is one mouse event: on real hardware it cancelled a web page's
    drag-and-drop. A glide makes many and stays absolute."""
    bridge = _AbsBridge()
    srv = _server(bridge)
    _run(srv._press("left"))
    result = _run(srv._move_to_absolute(400, 300))
    assert "abs_hop" not in result and _calls(bridge, "move_abs") == []
    assert result["converged"] is True and (result["x"], result["y"]) == (400, 300)
    moves = len(_calls(bridge, "move"))
    assert _run(srv._stepped_move_to_absolute(900, 300, move_ms=100))["abs_hop"] is True
    assert len(_calls(bridge, "move")) == moves
    _run(srv._release("left"))
    assert _run(srv._move_to_absolute(500, 300))["abs_hop"] is True


def test_failed_release_keeps_hops_off_until_release_all(win):
    bridge = _AbsBridge()
    srv = _server(bridge)

    async def failing_up(button="left"):
        return False

    _run(srv._press("left"))
    bridge.mouse_button_up = failing_up
    _run(srv._release("left"))
    assert _run(srv._move_to_absolute(400, 300)).get("abs_hop") is None
    _run(srv._release_everything())
    assert _run(srv._move_to_absolute(450, 300))["abs_hop"] is True


def test_a_glide_to_where_the_cursor_is_sends_and_claims_nothing(win):
    _cursor_mod._seed_fake_cursor(500, 400)
    bridge = _AbsBridge()
    result = _run(_server(bridge)._stepped_move_to_absolute(500, 400, move_ms=40))
    assert bridge._calls == [] and "abs_hop" not in result
    assert result["ok"] is True and result["iters"] == 0


def test_panic_key_release_clears_held_buttons(win):
    bridge = _AbsBridge()
    srv = _server(bridge)
    _run(srv._press("left"))
    _run(srv._tool_key_release())
    assert not srv._buttons_held


def test_no_hop_on_a_32768_wide_primary(win, monkeypatch):
    """One unit per pixel: the forced minimum of 1 would land on pixel 1."""
    monkeypatch.setattr(server_mod, "_detect_screen", lambda: (32768, 1440))
    bridge = _AbsBridge()
    result = _run(_server(bridge)._move_to_absolute(0, 10))
    assert _calls(bridge, "move_abs") == [] and "abs_hop" not in result


def test_button_names_are_matched_case_insensitively(win):
    bridge = _AbsBridge()
    srv = _server(bridge)
    _run(srv._press("LEFT"))
    _run(srv._release("left"))
    assert not srv._buttons_held


def test_empty_key_release_with_modifiers_is_still_the_panic_stop(win):
    """bridge.key_release sends KEY_RELEASE(0, 0) for any empty key."""
    bridge = _AbsBridge()
    srv = _server(bridge)
    _run(srv._press("left"))
    _run(srv._tool_key_release(modifiers=["shift"]))
    assert not srv._buttons_held


def test_a_click_releases_the_button_it_clicks(win):
    """MOUSE_CLICK presses and releases, so a button held before it is up."""
    bridge = _AbsBridge()
    srv = _server(bridge)
    _run(srv._press("left"))
    _run(srv._tool_batch(ops=[{"type": "click", "x": 300, "y": 300}]))
    assert not srv._buttons_held
    assert _run(srv._move_to_absolute(600, 300))["abs_hop"] is True


def test_unknown_button_name_is_not_recorded(win):
    bridge = _AbsBridge()
    srv = _server(bridge)
    _run(srv._press("thumb"))  # MockBridge accepts anything; the real bridge raises
    assert not srv._buttons_held
