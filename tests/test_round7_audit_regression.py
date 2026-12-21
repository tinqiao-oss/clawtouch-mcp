# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: 2026 Beijing Tinqiao Technology Co., Ltd.
"""Regression tests for the review before 0.7.0.

A review of the whole package before 0.7.0 found the problems below. Each
test reproduces one, and failed before its fix.

- A relative move just before an absolute one was not waited for, so the
  absolute move read the pointer before the relative report had moved it.
- A modifier on its own (``hid.key_press("shift")``, which the tool
  description suggests) was an unknown key.
- Keys held with ``hid.key_press`` changed what a paste or typed text did,
  and stayed down after the server exited.
- Two batch problems:
  - an exception the batch did not expect skipped its release;
  - a button that an earlier batch left down was not released.
- The drag and hold_key presses ran outside their release guards, and a
  drag went on after its press failed.
- Loose argument types: the string "false" was taken as true, and a null
  text was typed as "None".
- A lone surrogate in a request id ended the session.
- Serial problems:
  - a frame length above the protocol limit was read;
  - an old error detail was attached to new failures.
- Smaller problems:
  - ``--ops-per-sec nan``;
  - a window enumeration that failed silently;
  - which monitor the screenshot captured, how it was decoded, and the
    scales it reported;
  - tiny screenshots;
  - a short drag with ``move_ms=0`` did not move.
- A press made while no board could be reached stayed recorded as held,
  letting go was rate-limited, and a hold whose press was not confirmed
  still waited out its duration.
"""
from __future__ import annotations

import asyncio
import io
import json
import sys
import time
import types
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from clawtouch_mcp import screen as screen_mod
from clawtouch_mcp import server as server_mod
from clawtouch_mcp.bridge import SerialHidBridge
from clawtouch_mcp.protocol import (
    FRAME_HEADER,
    MAX_PAYLOAD_LEN,
    CommandType,
    ErrorCode,
    HidCommand,
)
from clawtouch_mcp.server import (
    MAX_TYPE_LEN,
    ClawTouchMcpServer,
    MockBridge,
    ServerConfig,
    _decimate_rgb,
)


def _server(**cfg) -> ClawTouchMcpServer:
    srv = ClawTouchMcpServer(ServerConfig(
        **{"screen_w": 1920, "screen_h": 1080, "mock": True, **cfg}))
    srv.bridge = MockBridge()
    return srv


def _call(srv, name, arguments):
    return asyncio.run(srv._on_tool_call({"name": name, "arguments": arguments}))


def _names(srv):
    return [c[0] for c in srv.bridge._calls]


# ── a relative move is waited for ─────────────────────────────────────────

def test_relative_move_lands_before_an_absolute_click(timed_host):
    """The host moves the pointer 8 ms after a report and the ACK comes
    after 4.6 ms: the click's converge loop read the pointer before the
    relative move showed, found it on the target, and clicked, so the click
    landed where the relative move then put the pointer."""
    srv = ClawTouchMcpServer(ServerConfig(screen_w=5120, screen_h=1440, mock=True))
    host = timed_host(srv, (1000, 500))
    result = asyncio.run(srv._tool_batch(ops=[
        {"type": "move", "x": 300, "y": 0, "relative": True},
        {"type": "click", "x": 1000, "y": 500},
    ]))
    host.let_everything_land()
    assert result["ok"] is True
    assert host.clicks == [(1000, 500)]


def test_a_relative_move_whose_ack_failed_is_still_waited_for():
    srv = _server()

    async def boom(x, y, *, relative=False):
        raise OSError("port gone")
    srv.bridge.mouse_move = boom
    with pytest.raises(OSError):
        asyncio.run(srv._raw_move(10, 0))
    assert srv._raw_moved is not None


def _batch_on(timed_host, ops, start=(100, 200), **kw):
    srv = ClawTouchMcpServer(ServerConfig(screen_w=5120, screen_h=1440, mock=True))
    host = timed_host(srv, start, **kw)
    result = asyncio.run(srv._tool_batch(ops=ops))
    took = host.now
    host.let_everything_land()
    return result, host, took


@pytest.mark.parametrize("dx, kw", [
    (125, {"absolute": True}),   # the hop lands after the relative report
    (1, {"gain": 0.25}),         # a quarter of 1 px never shows
])
def test_a_click_where_a_relative_move_began_waits_for_nothing(timed_host, dx, kw):
    """Clicking back where a relative move began does not wait out
    MOVE_LAG_MS for the pointer to leave."""
    result, host, took = _batch_on(timed_host, [
        {"type": "move", "x": dx, "y": 0, "relative": True},
        {"type": "click", "x": 100, "y": 200},
    ], **kw)
    assert result["ok"] is True
    assert host.clicks == [(100, 200)]
    assert took < 0.1


# ── a modifier on its own ─────────────────────────────────────────────────

def _acking_bridge():
    """A SerialHidBridge whose board ACKs everything; returns it and the
    frames sent."""
    bridge = SerialHidBridge("/dev/null")
    sent: list[HidCommand] = []

    async def fake_send_raw(cmd, *, wait_ack=True):
        sent.append(cmd)
        return SimpleNamespace(cmd_type=CommandType.ACK, seq_id=cmd.seq_id)

    bridge._send_raw = fake_send_raw
    return bridge, sent


def _frames(sent, cmd_type):
    return [c.payload for c in sent if c.cmd_type == cmd_type]


def test_a_modifier_alone_can_be_held_and_released():
    bridge, sent = _acking_bridge()

    async def go():
        assert await bridge.key_press("shift") is True
        assert await bridge.key_release("Shift") is True
    asyncio.run(go())
    assert _frames(sent, CommandType.KEY_PRESS) == [bytes([0x02, 0x00])]
    # Not the all-zero panic stop: only Shift comes up.
    assert _frames(sent, CommandType.KEY_RELEASE) == [bytes([0x02, 0x00])]


def test_a_modifier_alone_can_be_tapped():
    bridge, sent = _acking_bridge()
    assert asyncio.run(bridge.key_combo(["ctrl"], "shift")) is True
    assert _frames(sent, CommandType.KEY_COMBO) == [bytes([0x03, 0x00])]


def test_hid_key_press_shift_works_through_the_server():
    srv = _server()
    resp = _call(srv, "hid.key_press", {"key": "shift"})
    assert not resp.get("isError"), resp


# ── keys held by hid.key_press ────────────────────────────────────────────

class _Clip:
    def __init__(self):
        self.writes: list[str] = []
        self.seq = 0
        self.text = None

    def blocker(self):
        return None

    def write(self, text):
        self.writes.append(text)
        self.text = text
        self.seq += 1
        return self.seq

    def holds(self, text, seq):
        return text == self.text and seq == self.seq

    def sequence(self):
        return self.seq


@pytest.fixture
def paste_srv(monkeypatch):
    monkeypatch.setattr(server_mod, "PASTE_SETTLE_S", 0)
    monkeypatch.setattr(server_mod, "PASTE_GAP_S", 0)
    srv = _server()
    srv._clipboard = _Clip()
    srv._clipboard_made = True
    return srv


def _text(resp):
    return resp["content"][0]["text"]


def test_paste_waits_until_held_keys_are_released(paste_srv):
    srv = paste_srv
    assert not _call(srv, "hid.key_press", {"key": "shift"}).get("isError")
    resp = _call(srv, "hid.type", {"text": "你好", "method": "paste"})
    assert resp["isError"] is True
    assert "shift" in _text(resp)
    assert srv._clipboard.writes == []
    assert "key" not in _names(srv)

    assert not _call(srv, "hid.key_release", {"key": "shift"}).get("isError")
    resp = _call(srv, "hid.type", {"text": "你好", "method": "paste"})
    assert not resp.get("isError"), resp
    assert srv._clipboard.writes == ["你好"]


def test_typing_waits_until_held_keys_are_released(paste_srv):
    srv = paste_srv
    _call(srv, "hid.key_press", {"key": "a", "modifiers": ["ctrl"]})
    resp = _call(srv, "hid.type", {"text": "hello"})
    assert resp["isError"] is True
    assert "type" not in _names(srv)
    _call(srv, "hid.key_release", {})              # the panic stop
    assert not _call(srv, "hid.type", {"text": "hello"}).get("isError")


def test_releasing_the_key_alone_leaves_its_modifier_held(paste_srv):
    """The firmware releases what the release names: Ctrl stays down."""
    srv = paste_srv
    _call(srv, "hid.key_press", {"key": "a", "modifiers": ["ctrl"]})
    _call(srv, "hid.key_release", {"key": "a"})
    resp = _call(srv, "hid.type", {"text": "hello"})
    assert resp["isError"] is True
    assert "ctrl" in _text(resp)


def test_a_hold_whose_release_failed_counts_as_held(paste_srv):
    srv = paste_srv

    async def no_ack(key="", modifiers=None):
        return False
    srv.bridge.key_release = no_ack
    _call(srv, "hid.hold_key", {"key": "shift", "duration_ms": 1})
    assert _call(srv, "hid.type", {"text": "hello"})["isError"] is True


def test_a_batch_type_op_waits_for_held_keys(paste_srv):
    srv = paste_srv
    _call(srv, "hid.key_press", {"key": "shift"})
    result = asyncio.run(srv._tool_batch(ops=[{"type": "type", "text": "hi"}]))
    assert result["results"][0]["ok"] is False
    assert "type" not in _names(srv)


def test_a_shortcut_lets_go_of_a_modifier_held_before(paste_srv):
    """KEY_COMBO lifts every key it pressed (firmware _handle_key_combo),
    Ctrl too when hid.key_press held it: still counted, it refused typing."""
    srv = paste_srv
    _call(srv, "hid.key_press", {"key": "ctrl"})
    assert _call(srv, "hid.key", {"key": "ctrl+c"})["isError"] is False
    assert srv._keys_held == {}
    assert _call(srv, "hid.type", {"text": "ok"})["isError"] is False
    _call(srv, "hid.key_press", {"key": "shift"})
    asyncio.run(srv._tool_batch(ops=[{"type": "key", "key": "shift+a"}]))
    assert srv._keys_held == {}


def test_stop_releases_what_is_held():
    """Left down when the process ends, a key stays down on the board."""
    srv = _server()
    _call(srv, "hid.key_press", {"key": "shift"})
    asyncio.run(srv.stop())
    assert _names(srv)[-1] == "release_all"
    assert srv._keys_held == {}


def test_stop_with_nothing_held_sends_nothing():
    srv = _server()
    asyncio.run(srv.stop())
    assert "release_all" not in _names(srv)


def test_stop_does_not_wait_without_end_for_a_board_that_takes_nothing_in(
        monkeypatch, caplog):
    monkeypatch.setattr(server_mod, "EXIT_RELEASE_TIMEOUT_S", 0.05)
    srv = _server()
    srv._keys_held = {0xE1: "shift"}
    closed = []

    async def stuck():
        await asyncio.sleep(30)

    async def close():
        closed.append(True)
    srv.bridge.release_all = stuck
    srv.bridge.close = close
    started = time.monotonic()
    asyncio.run(srv.stop())
    assert time.monotonic() - started < 5
    assert closed == [True]
    assert "may still be down on the board" in caplog.text


def test_stop_says_when_the_release_was_not_acknowledged(caplog):
    srv = _server()
    srv._buttons_held = {"left": float("-inf")}

    async def no_ack(*args, **kwargs):
        return False
    srv.bridge.release_all = no_ack
    asyncio.run(srv.stop())
    assert "may still be down on the board" in caplog.text


def test_the_idle_close_waits_while_a_key_is_held():
    """Closing the port left the key down on the board, for whoever opened
    it next; after a reconnect to another board, a release there counted
    it as up."""
    srv = ClawTouchMcpServer(ServerConfig(
        screen_w=1920, screen_h=1080, idle_close_after=0.05,
        idle_check_interval=0.02))
    board = AsyncMock(spec=SerialHidBridge)
    board.port = "COM6"
    srv.bridge = board
    srv._keys_held = {0xE1: "shift"}
    srv._last_used_at = time.monotonic() - 1.0

    async def go():
        task = asyncio.create_task(srv._idle_watch())
        await asyncio.sleep(0.15)
        assert srv.bridge is board and not task.done()
        srv._keys_held.clear()
        await asyncio.wait_for(task, 1)
    asyncio.run(go())
    assert isinstance(srv.bridge, server_mod.UnavailableBridge)


def test_a_press_with_no_board_is_not_held_afterwards(monkeypatch):
    srv = _server()
    srv.bridge = server_mod.UnavailableBridge(srv, [], 115200)
    monkeypatch.setattr(server_mod, "auto_detect_ports", lambda: [])
    with pytest.raises(server_mod.HidUnavailableError):
        asyncio.run(srv._tool_key_press(key="shift"))
    with pytest.raises(server_mod.HidUnavailableError):
        asyncio.run(srv._tool_mouse_button_down(button="left"))
    assert srv._keys_held == {} and srv._buttons_held == {}


def test_a_failed_port_search_leaves_nothing_held(monkeypatch):
    srv = _server()
    srv.bridge = server_mod.UnavailableBridge(srv, [], 115200)

    def boom():
        raise OSError("enumeration failed")
    monkeypatch.setattr(server_mod, "auto_detect_ports", boom)
    with pytest.raises(OSError):
        asyncio.run(srv._tool_key_press(key="shift"))
    assert srv._keys_held == {}


def test_letting_go_is_not_rate_limited():
    srv = _server(ops_per_sec=1)
    asyncio.run(srv._tool_key_press(key="shift"))
    asyncio.run(srv._tool_key_release())
    asyncio.run(srv._tool_mouse_button_up())
    assert srv._keys_held == {}


# ── batch: exceptions and earlier presses ─────────────────────────────────

def test_an_unexpected_error_still_releases_what_the_batch_pressed(monkeypatch):
    srv = _server()

    def boom(op):
        raise RuntimeError("boom")
    monkeypatch.setattr(srv, "_op_settle_ms", boom)
    with pytest.raises(RuntimeError):
        asyncio.run(srv._tool_batch(ops=[{"type": "button_down"}]))
    assert "release_all" in _names(srv)


def test_a_failed_batch_releases_a_button_an_earlier_batch_left_down():
    srv = _server()
    first = asyncio.run(srv._tool_batch(ops=[{"type": "button_down"}]))
    assert first["ok"] is True and "release_all" not in _names(srv)
    second = asyncio.run(srv._tool_batch(ops=[{"type": "scroll"}]))  # no delta
    assert second["ok"] is False
    assert second["released_all"] is True
    assert "release_all" in _names(srv)


# ── drag / hold_key presses ───────────────────────────────────────────────

def test_drag_does_not_move_when_the_press_failed():
    srv = _server()

    async def no_ack(button="left"):
        srv.bridge._calls.append(("button_down", {"button": button}))
        return False
    srv.bridge.mouse_button_down = no_ack
    result = asyncio.run(srv._tool_drag(from_x=100, from_y=100, to_x=400, to_y=100))
    assert result["ok"] is False
    assert result["stage"] == "press"
    after = _names(srv)[_names(srv).index("button_down") + 1:]
    assert "move" not in after
    assert "button_up" in after


def test_drag_releases_when_the_press_raises():
    srv = _server()

    async def boom(button="left"):
        raise OSError("gone")
    srv.bridge.mouse_button_down = boom
    with pytest.raises(OSError):
        asyncio.run(srv._tool_drag(from_x=100, from_y=100, to_x=400, to_y=100))
    assert "button_up" in _names(srv)


def test_a_hold_whose_press_is_not_acked_lets_go_at_once(monkeypatch):
    srv = _server()

    async def no_ack(key, modifiers=None):
        return False
    srv.bridge.key_press = no_ack
    slept = []

    async def sleep(seconds):
        slept.append(seconds)
    monkeypatch.setattr(server_mod.asyncio, "sleep", sleep)
    result = asyncio.run(srv._tool_hold_key(key="down", duration_ms=10_000))
    assert result["press_acked"] is False
    assert slept == []


def test_hold_key_releases_when_the_press_raises():
    srv = _server()

    async def boom(key, modifiers=None):
        raise OSError("gone")
    srv.bridge.key_press = boom
    with pytest.raises(OSError):
        asyncio.run(srv._tool_hold_key(key="shift", duration_ms=1))
    assert "key_release" in _names(srv)


# ── loose argument types ──────────────────────────────────────────────────

@pytest.mark.parametrize("tool, arguments", [
    ("hid.click", {"x": 10, "y": 10, "relative": "false"}),
    ("hid.click", {"x": 10, "y": 10, "double": "false"}),
    ("hid.move", {"x": 10, "y": 10, "relative": "true"}),
    ("hid.drag", {"from_x": 1, "from_y": 1, "to_x": 5, "to_y": 5,
                  "relative": "false"}),
    ("hid.type", {"text": None}),
    ("hid.type", {"text": 123}),
    ("hid.batch", {"ops": [{"type": "scroll", "delta": 1}],
                   "stop_on_error": "false"}),
])
def test_loose_types_are_refused_before_anything_is_sent(tool, arguments):
    srv = _server()
    resp = _call(srv, tool, arguments)
    assert resp["isError"] is True
    assert srv.bridge._calls == []


def test_a_loose_flag_fails_its_batch_op_before_it_moves():
    srv = _server()
    result = asyncio.run(srv._tool_batch(ops=[
        {"type": "click", "x": 10, "y": 10, "double": "false"},
    ]))
    assert result["results"][0]["ok"] is False
    assert srv.bridge._calls == []


# ── stdio ─────────────────────────────────────────────────────────────────

class _Stdout:
    def __init__(self):
        self.buffer = io.BytesIO()

    def flush(self):
        pass


def _serve(monkeypatch, data: bytes):
    srv = _server()
    out = _Stdout()
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(data)))
    monkeypatch.setattr(sys, "stdout", out)
    asyncio.run(server_mod.run_stdio(srv))
    raw = out.buffer.getvalue()
    messages = [json.loads(line) for line in raw.decode("utf-8").splitlines()]
    return messages, srv, raw


PING = b'{"jsonrpc":"2.0","id":7,"method":"ping"}\n'


def _ids(out):
    return [m.get("id") for m in out]


def test_a_lone_surrogate_id_is_answered(monkeypatch):
    msg = b'{"jsonrpc":"2.0","id":"\\ud800","method":"ping"}\n'
    out, _, _ = _serve(monkeypatch, PING + msg + PING)
    assert _ids(out) == [7, "\ud800", 7]


# ── serial frames and errors ──────────────────────────────────────────────

class _Serial:
    """Serves ``data`` to reads; a write queues ``reply`` (if given)."""

    is_open = True
    in_waiting = 0

    def __init__(self, data=b"", reply=b""):
        self.data = bytearray(data)
        self.reply = reply
        self.reads: list[int] = []

    def read(self, n):
        self.reads.append(n)
        chunk = bytes(self.data[:n])
        del self.data[:n]
        return chunk

    def write(self, d):
        self.data.extend(self.reply)
        return len(d)

    def flush(self):
        pass

    def reset_input_buffer(self):
        pass


def test_a_frame_longer_than_the_protocol_allows_is_not_read():
    bridge = SerialHidBridge("/dev/null", timeout=0.05)
    head = (bytes([FRAME_HEADER]) + (1).to_bytes(2, "little")
            + bytes([CommandType.ACK]) + (60000).to_bytes(2, "little"))
    bridge._serial = _Serial(head)
    assert bridge._read_one_frame() is None
    assert "length" in bridge.last_error_detail
    assert max(bridge._serial.reads) <= MAX_PAYLOAD_LEN + 1


def test_firmware_error_detail_is_utf8():
    bridge = SerialHidBridge("/dev/null")
    reply = HidCommand(CommandType.ERROR,
                       bytes([ErrorCode.INVALID_PAYLOAD]) + "参数".encode(),
                       1).serialize()
    bridge._serial = _Serial(reply=reply)
    asyncio.run(bridge._send_raw(HidCommand(CommandType.PING, b"", 1)))
    assert "参数" in bridge.last_error_detail


class _StaleBridge(MockBridge):
    def __init__(self):
        super().__init__()
        self._last_error_detail = ("ACK timeout after 1.0s "
                                   "(no frame header received from firmware)")

    @property
    def last_error_detail(self):
        return self._last_error_detail


def test_a_stale_error_neither_stops_a_batch_nor_tags_a_new_failure():
    srv = _server()
    srv.bridge = _StaleBridge()
    result = asyncio.run(srv._tool_batch(stop_on_error=False, ops=[
        {"type": "type", "text": "x" * (MAX_TYPE_LEN + 1)},
        {"type": "scroll", "delta": 1},
    ]))
    assert result["results"][0]["ok"] is False
    assert "bridge_diagnostic" not in result["results"][0]
    assert len(result["results"]) == 2 and result["results"][1]["ok"] is True


def test_a_stale_error_is_not_attached_to_an_unrelated_failure():
    srv = _server()
    srv.bridge = _StaleBridge()
    resp = _call(srv, "hid.type", {"text": "x" * (MAX_TYPE_LEN + 1)})
    assert resp["isError"] is True
    assert "ACK timeout" not in _text(resp)


# ── command line ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("value", ["nan", "inf"])
def test_ops_per_sec_must_be_finite(monkeypatch, value):
    from clawtouch_mcp import __main__ as main_mod
    monkeypatch.setattr(sys, "argv",
                        ["clawtouch-mcp", "--mock", "--ops-per-sec", value])
    # Never serve stdin, whatever happens.
    monkeypatch.setattr(main_mod, "asyncio",
                        SimpleNamespace(run=lambda coro: coro.close()))
    with pytest.raises(SystemExit):
        main_mod.main()


# ── windows, screenshots ──────────────────────────────────────────────────

@pytest.mark.skipif(sys.platform != "win32", reason="Win32 enumeration")
def test_a_failed_window_enumeration_is_not_an_empty_desktop(monkeypatch):
    import ctypes

    class User32:
        def GetForegroundWindow(self):  # noqa: N802 - Win32 name
            return 0

        def EnumWindows(self, callback, lparam):  # noqa: N802 - Win32 name
            return 0
    monkeypatch.setattr(ctypes, "windll",
                        SimpleNamespace(user32=User32(), dwmapi=User32()))
    with pytest.raises(screen_mod.WindowInfoUnavailable):
        screen_mod._list_windows_win32(False)


def _mss_with(monitors, shot_factory):
    grabbed = []

    class FakeMSS:
        def __init__(self):
            self.monitors = monitors

        def grab(self, monitor):
            grabbed.append(monitor)
            return shot_factory(monitor)

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    FakeMSS.primary_monitor = property(lambda self: next(
        (m for m in self.monitors[1:] if m.get("is_primary")), self.monitors[1]))
    fake = types.ModuleType("mss")
    fake.MSS = FakeMSS
    fake.tools = SimpleNamespace(to_png=lambda rgb, size: b"\x89PNG")
    return fake, grabbed


class _RgbShot:
    def __init__(self, monitor):
        self.width, self.height = monitor["width"], monitor["height"]
        self.size = (self.width, self.height)
        self.rgb = bytes(self.width * self.height * 3)


def test_full_screen_capture_is_the_primary_monitor(monkeypatch):
    fake, grabbed = _mss_with([
        {"left": -200, "top": 0, "width": 400, "height": 100},
        {"left": -200, "top": 0, "width": 200, "height": 80},
        {"left": 0, "top": 0, "width": 200, "height": 100, "is_primary": True},
    ], _RgbShot)
    monkeypatch.setitem(sys.modules, "mss", fake)
    srv = _server(screen_w=200, screen_h=100, allow_screenshot=True)
    asyncio.run(srv._tool_screenshot(format="png"))
    assert grabbed[0]["left"] == 0 and grabbed[0]["width"] == 200


def test_the_screenshot_description_gives_the_conversion_that_holds():
    srv = _server(allow_screenshot=True)
    desc = srv.tools["hid.screenshot"].description
    assert "capture_rect" in desc and "image_scale" in desc


def test_pillow_decodes_the_raw_bgra(monkeypatch):
    pytest.importorskip("PIL")
    from PIL import Image

    class BgraShot:
        def __init__(self, monitor):
            self.width, self.height, self.size = 2, 1, (2, 1)
            self.bgra = bytes([255, 0, 0, 0, 0, 0, 255, 0])   # blue, red

        @property
        def rgb(self):
            raise AssertionError("the Python RGB conversion is not needed")
    fake, _ = _mss_with([
        {"left": 0, "top": 0, "width": 2, "height": 1},
        {"left": 0, "top": 0, "width": 2, "height": 1},
    ], BgraShot)
    monkeypatch.setitem(sys.modules, "mss", fake)
    srv = _server(screen_w=2, screen_h=1, allow_screenshot=True,
                  screenshot_backend="pillow")
    result = asyncio.run(srv._tool_screenshot(format="png"))
    img = Image.open(io.BytesIO(result.image_bytes)).convert("RGB")
    assert [img.getpixel((0, 0)), img.getpixel((1, 0))] == [(0, 0, 255), (255, 0, 0)]


def test_a_refused_screenshot_reads_nothing(monkeypatch):
    fake, grabbed = _mss_with([
        {"left": 0, "top": 0, "width": 200, "height": 100},
        {"left": 0, "top": 0, "width": 200, "height": 100},
    ], _RgbShot)
    monkeypatch.setitem(sys.modules, "mss", fake)
    srv = _server(screen_w=200, screen_h=100, allow_screenshot=True)
    for bad in ({"markers": "false"}, {"max_width": 10}):
        with pytest.raises(ValueError):
            asyncio.run(srv._tool_screenshot(format="png", **bad))
    assert grabbed == []


def test_without_pillow_the_scale_is_that_of_the_samples(monkeypatch):
    """Every 27th pixel of 2560 is 94 pixels, which cover 2538: image pixel
    90 is screen pixel 2430, and out_w / 2560 put it at 2451."""
    fake, _ = _mss_with([
        {"left": 0, "top": 0, "width": 2560, "height": 1440},
        {"left": 0, "top": 0, "width": 2560, "height": 1440},
    ], _RgbShot)
    monkeypatch.setitem(sys.modules, "mss", fake)
    srv = _server(screen_w=2560, screen_h=1440, allow_screenshot=True,
                  screenshot_backend="mss-png")
    meta = asyncio.run(srv._tool_screenshot(format="png", max_width=96)).metadata
    sx, sy = meta["image_scale"]
    assert (round(90 / sx), round(50 / sy)) == (2430, 1350)
    assert (round(90 / meta["scale_x"]), round(50 / meta["scale_y"])) == (2430, 1350)


def test_the_scales_map_back_to_the_pixel_on_a_very_wide_screen(monkeypatch):
    """Rounded to 4 and 6 decimals, image pixel 62 of a 64 px wide shot of
    10000 px came back as 9688 and 9735; it is 9734."""
    fake, _ = _mss_with([
        {"left": 0, "top": 0, "width": 10000, "height": 3},
        {"left": 0, "top": 0, "width": 10000, "height": 3},
    ], _RgbShot)
    monkeypatch.setitem(sys.modules, "mss", fake)
    srv = _server(screen_w=10000, screen_h=3, allow_screenshot=True,
                  screenshot_backend="mss-png")
    meta = asyncio.run(srv._tool_screenshot(format="png", max_width=64)).metadata
    assert round(62 / meta["image_scale"][0]) == 62 * 157
    assert round(62 / meta["scale_x"]) == 62 * 157


def test_decimation_never_returns_wider_than_the_target():
    out_w, out_h, rgb = _decimate_rgb(bytes(10_000 * 3 * 3), 10_000, 3, 64, 1)
    assert out_w <= 64 and out_h >= 1
    assert len(rgb) == out_w * out_h * 3


def test_decimation_keeps_every_fth_pixel():
    rgb = bytes(v for i in range(10) for v in (i, 0, 0))
    assert server_mod._decimation_factor(10, 1, 3, 1) == 4
    out_w, out_h, out = _decimate_rgb(rgb, 10, 1, 3, 1)
    assert (out_w, out_h) == (2, 1)
    assert [out[0], out[3]] == [0, 4]


def test_markers_need_room_for_two():
    with pytest.raises(ValueError, match="marker"):
        screen_mod.draw_markers(bytes(40 * 40 * 3), 40, 40)


# ── drag with move_ms=0 ───────────────────────────────────────────────────

@pytest.mark.parametrize("absolute", [False, True])
def test_a_short_drag_with_move_ms_zero_still_moves(timed_host, absolute):
    srv = _server(screen_w=5120, screen_h=1440)
    host = timed_host(srv, (100, 200), absolute=absolute)
    result = asyncio.run(srv._tool_drag(
        from_x=100, from_y=200, to_x=105, to_y=200, move_ms=0))
    assert result["ok"] is True
    names = _names(srv)
    held = names[names.index("button_down") + 1:names.index("button_up")]
    assert {"move", "move_abs"} & set(held)
    assert host.let_everything_land() == (105, 200)


def test_drag_reports_a_clamped_end():
    srv = _server()
    result = asyncio.run(srv._tool_drag(
        from_x=100, from_y=100, to_x=5000, to_y=100, move_ms=0))
    assert result.get("to_clamped") is True
    assert "hint" in result
