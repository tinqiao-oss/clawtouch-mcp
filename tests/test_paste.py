# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: 2026 Beijing Tinqiao Technology Co., Ltd.
"""hid.type with method="paste": the server puts the text on the clipboard
and the board presses Ctrl+V.

What must hold: a refusal before the write touches neither the clipboard nor
the keyboard; after the write the result says what the clipboard holds; the
Ctrl+V goes out only when the clipboard still holds exactly the text; and
the text never appears in an error or the log. None of these tests writes
the real clipboard: they use a fake one, and the Windows round trip runs in
a private window station, whose clipboard is not the user's.
"""
from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from clawtouch_mcp import clipboard as clip_mod
from clawtouch_mcp import server as server_mod
from clawtouch_mcp.clipboard import (
    ClipboardError,
    RecordingClipboard,
    WindowsClipboard,
    has_lone_surrogate,
    strip_for_paste,
)
from clawtouch_mcp.server import ClawTouchMcpServer, MockBridge, ServerConfig

SECRET = "机密文字 secret-7f3a"


class FakeClipboard:
    """Records what the server asks of it in ``events`` (shared with the
    bridge, so the order of clipboard and key steps can be checked)."""

    def __init__(self, events, *, blocker=None, write_error=None, holds=True):
        self.events = events
        self.blocker_reason = blocker
        self.write_error = write_error
        self.holds_result = holds
        self.text = None
        self.seq = 0
        self.sequence_values: list[int] = []   # served first, if any

    def blocker(self):
        self.events.append("blocker")
        return self.blocker_reason

    def write(self, text):
        self.events.append(("write", text))
        if self.write_error:
            raise self.write_error
        self.text = text
        self.seq += 1
        return self.seq

    def holds(self, text, seq):
        self.events.append("holds")
        return self.holds_result and text == self.text and seq == self.seq

    def sequence(self):
        if self.sequence_values:
            return self.sequence_values.pop(0)
        return self.seq


class EventBridge(MockBridge):
    def __init__(self, events, *, ping=True, combo=True):
        super().__init__()
        self.events = events
        self.ping_result = ping
        self.combo_result = combo

    async def ping(self):
        self.events.append("ping")
        return self.ping_result

    async def key_combo(self, modifiers, key):
        self.events.append(("key", list(modifiers), key))
        if isinstance(self.combo_result, Exception):
            raise self.combo_result
        return self.combo_result


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(server_mod, "PASTE_SETTLE_S", 0)
    monkeypatch.setattr(server_mod, "PASTE_GAP_S", 0)


def _server(*, clip_kw=None, bridge_kw=None):
    events: list = []
    srv = ClawTouchMcpServer(ServerConfig(screen_w=1920, screen_h=1080, mock=True))
    srv.bridge = EventBridge(events, **(bridge_kw or {}))
    srv._clipboard = FakeClipboard(events, **(clip_kw or {}))
    srv._clipboard_made = True
    return srv, events


def _call(srv, name, arguments):
    return asyncio.run(srv._on_tool_call({"name": name, "arguments": arguments}))


def _paste(srv, text):
    return _call(srv, "hid.type", {"text": text, "method": "paste"})


def _body(resp):
    text = resp["content"][0]["text"]
    try:
        return json.loads(text)
    except ValueError:
        return text


def _keys(events):
    return [e for e in events if isinstance(e, tuple) and e[0] == "key"]


def _writes(events):
    return [e for e in events if isinstance(e, tuple) and e[0] == "write"]


# ── the default stays keys ──

def test_default_method_still_refuses_non_ascii_without_the_clipboard():
    srv, events = _server()
    resp = _call(srv, "hid.type", {"text": "你好"})
    assert resp["isError"] is True
    body = _body(resp)
    assert "nothing was typed" in body
    if sys.platform == "win32":
        assert 'method="paste"' in body, "the refusal must say how to get it typed"
    assert events == [], "keys mode must not touch the clipboard or the board"


def test_keys_method_types_ascii_as_before():
    srv, events = _server()
    resp = _call(srv, "hid.type", {"text": "hello", "method": "keys"})
    assert resp["isError"] is False
    assert _body(resp) == {"ok": True, "chars": 5}
    assert [c for c in srv.bridge._calls if c[0] == "type"] == [("type", {"text": "hello"})]
    assert events == []


@pytest.mark.parametrize("method", ["clipboard", "", False, 0, [], {}])
def test_unknown_method_is_refused_before_anything(method):
    srv, events = _server()
    resp = _call(srv, "hid.type", {"text": "hi", "method": method})
    assert resp["isError"] is True
    assert events == [] and srv.bridge._calls == []


def test_null_method_means_keys():
    srv, events = _server()
    resp = _call(srv, "hid.type", {"text": "hi", "method": None})
    assert _body(resp) == {"ok": True, "chars": 2}
    assert events == []


def test_schema_offers_keys_and_paste():
    srv, _ = _server()
    schema = srv.tools["hid.type"].input_schema
    assert schema["properties"]["method"]["enum"] == ["keys", "paste"]
    assert schema["properties"]["method"]["default"] == "keys"
    assert schema["required"] == ["text"]


# ── the paste itself ──

def test_paste_writes_then_checks_then_presses_ctrl_v():
    srv, events = _server()
    resp = _paste(srv, "你好，世界 🐾")
    assert resp["isError"] is False
    assert _body(resp) == {"ok": True, "chars": 7, "method": "paste", "clipboard": "replaced"}
    assert events == [
        "blocker", "ping", "blocker",
        ("write", "你好，世界 🐾"), "holds", "blocker",
        ("key", ["ctrl"], "v"),
    ]


def test_paste_leaves_out_controls_and_line_separators():
    srv, events = _server()
    resp = _paste(srv, "a\nb\tc\u2028d\u2029e\x85f\x7fg\r")
    assert _body(resp)["chars"] == 7
    assert _writes(events) == [("write", "abcdefg")]


def test_text_of_only_controls_touches_nothing():
    srv, events = _server()
    resp = _paste(srv, "\n\t\u2028")
    assert resp["isError"] is False
    assert _body(resp) == {"ok": True, "chars": 0, "method": "paste", "clipboard": "unchanged"}
    assert events == []


def test_lone_surrogate_is_refused_before_anything():
    srv, events = _server()
    resp = _paste(srv, "ok \ud800 ok")
    assert resp["isError"] is True
    assert "unpaired surrogate" in _body(resp)
    assert events == []


def test_too_long_text_is_refused_before_anything():
    srv, events = _server()
    resp = _paste(srv, "字" * (server_mod.MAX_TYPE_LEN + 1))
    assert resp["isError"] is True
    assert events == []


# ── refusals before the write: clipboard and keyboard untouched ──

def test_blocked_session_touches_nothing():
    srv, events = _server(clip_kw={"blocker": "this server runs in Windows session 0"})
    resp = _paste(srv, SECRET)
    assert resp["isError"] is True
    body = _body(resp)
    assert "clipboard was not touched" in body and "session 0" in body
    assert events == ["blocker"], "no ping, no write, no key"


def test_silent_board_touches_nothing():
    srv, events = _server(bridge_kw={"ping": False})
    resp = _paste(srv, SECRET)
    assert resp["isError"] is True
    assert "board did not answer" in _body(resp)
    assert _writes(events) == [] and _keys(events) == []


def test_block_that_appears_during_the_wait_touches_nothing():
    srv, events = _server()
    answers = iter([None, "the screen is locked"])
    srv._clipboard.blocker = lambda: next(answers)
    resp = _paste(srv, SECRET)
    assert resp["isError"] is True
    assert _writes(events) == [] and _keys(events) == []


# ── failures after the write: the result says what the clipboard holds ──

@pytest.mark.parametrize("state", ["unchanged", "cleared"])
def test_failed_write_reports_the_clipboard_and_presses_nothing(state):
    srv, events = _server(clip_kw={"write_error": ClipboardError("could not", state)})
    resp = _paste(srv, SECRET)
    assert resp["isError"] is True
    body = _body(resp)
    assert body["ok"] is False and body["chars"] == 0
    assert body["clipboard"] == state
    assert _keys(events) == []


def test_text_not_confirmed_on_the_clipboard_is_not_pasted():
    srv, events = _server(clip_kw={"holds": False})
    resp = _paste(srv, SECRET)
    body = _body(resp)
    assert resp["isError"] is True
    assert body["clipboard"] == "unknown"
    assert _keys(events) == []


def test_clipboard_changed_just_before_the_key_is_not_pasted():
    srv, events = _server()
    srv._clipboard.sequence_values = [99]          # the last look before Ctrl+V
    resp = _paste(srv, SECRET)
    body = _body(resp)
    assert resp["isError"] is True
    assert body["clipboard"] == "unknown"
    assert _keys(events) == []


@pytest.mark.parametrize("sequence, state", [([], "replaced"), ([99], "unknown")])
def test_block_after_the_write_is_not_pasted(sequence, state):
    srv, events = _server()
    answers = iter([None, None, "the screen is locked"])
    srv._clipboard.blocker = lambda: next(answers)
    srv._clipboard.sequence_values = sequence
    resp = _paste(srv, SECRET)
    body = _body(resp)
    assert resp["isError"] is True
    assert body["clipboard"] == state
    assert _keys(events) == []


def test_unacknowledged_ctrl_v_says_the_paste_is_uncertain():
    srv, events = _server(bridge_kw={"combo": False})
    resp = _paste(srv, "你好")
    body = _body(resp)
    assert resp["isError"] is True
    assert body["ok"] is False
    assert body["chars"] == 0 and body["unconfirmed_chars"] == 2
    assert body["clipboard"] == "replaced"
    assert "may or may not" in body["warning"] and "before retrying" in body["warning"]
    assert srv._last_paste_at is not None, "a Ctrl+V that may have gone out counts for the gap"


def test_serial_error_on_ctrl_v_says_the_paste_is_uncertain():
    srv, events = _server(bridge_kw={"combo": OSError("port vanished")})
    resp = _paste(srv, "你好")
    body = _body(resp)
    assert resp["isError"] is True
    assert body["unconfirmed_chars"] == 2 and body["clipboard"] == "replaced"
    assert "port vanished" in body["error"]
    assert "may or may not" in body["warning"] and "screenshot" in body["warning"]


def test_clipboard_changed_around_the_paste_warns():
    srv, events = _server()
    srv._clipboard.sequence_values = [1, 2]        # before the key: ours; after: changed
    resp = _paste(srv, "你好")
    body = _body(resp)
    assert resp["isError"] is False and body["ok"] is True
    assert body["clipboard"] == "unknown"
    assert "screenshot" in body["warning"] and "retrying" not in body["warning"]


def test_unacknowledged_ctrl_v_with_a_changed_clipboard_says_unknown():
    srv, events = _server(bridge_kw={"combo": False})
    srv._clipboard.sequence_values = [1, 2]
    body = _body(_paste(srv, "你好"))
    assert body["ok"] is False and body["unconfirmed_chars"] == 2
    assert body["clipboard"] == "unknown"
    assert "did not confirm" in body["warning"] and "another program" in body["warning"]


# ── faults nothing expects: a fixed message, a cautious state ──

def test_a_fault_after_the_write_reports_without_the_text(caplog):
    caplog.set_level(logging.DEBUG)
    srv, events = _server()

    def broken(text, seq):
        raise OSError(f"read failed near {text}")

    srv._clipboard.holds = broken
    resp = _paste(srv, SECRET)
    body = _body(resp)
    assert resp["isError"] is True
    assert body["ok"] is False and body["chars"] == 0
    assert body["clipboard"] == "unknown" and "unconfirmed_chars" not in body
    assert "OSError" in body["error"] and "before Ctrl+V" in body["error"]
    assert _keys(events) == []
    assert "secret-7f3a" not in json.dumps(resp) and "机密" not in json.dumps(resp, ensure_ascii=False)
    assert "secret-7f3a" not in caplog.text and "机密" not in caplog.text


def test_a_fault_after_the_ctrl_v_says_the_paste_is_uncertain():
    srv, events = _server()
    reads = iter([1])                              # the last look before the key: ours

    def sequence():
        for value in reads:
            return value
        raise OSError("gone")

    srv._clipboard.sequence = sequence
    body = _body(_paste(srv, "你好"))
    assert body["ok"] is False and body["chars"] == 0 and body["unconfirmed_chars"] == 2
    assert body["clipboard"] == "unknown" and "after the Ctrl+V" in body["error"]
    assert "may or may not" in body["warning"] and "screenshot" in body["warning"]
    assert len(_keys(events)) == 1


def test_back_to_back_pastes_wait_for_the_gap(monkeypatch):
    monkeypatch.setattr(server_mod, "PASTE_GAP_S", 0.3)
    srv, events = _server()
    assert _body(_paste(srv, "一"))["ok"] is True
    start = time.monotonic()
    assert _body(_paste(srv, "二"))["ok"] is True
    # asyncio may wake a timer up to one clock tick early (~16 ms on Windows).
    assert time.monotonic() - start >= 0.3 - 0.05


def test_the_text_stays_out_of_errors_and_logs(caplog):
    caplog.set_level(logging.DEBUG)
    for kw in ({"clip_kw": {"holds": False}},
               {"clip_kw": {"write_error": ClipboardError("could not", "cleared")}},
               {"bridge_kw": {"combo": False}},
               {"clip_kw": {"blocker": "locked"}}):
        srv, _ = _server(**kw)
        resp = _paste(srv, SECRET)
        assert SECRET not in json.dumps(resp, ensure_ascii=False)
        assert "secret-7f3a" not in json.dumps(resp)
    assert "secret-7f3a" not in caplog.text and "机密" not in caplog.text


# ── batches ──

def test_paste_in_a_batch_is_refused_before_any_op_runs():
    srv, events = _server()
    resp = _call(srv, "hid.batch", {"ops": [
        {"type": "click", "x": 10, "y": 10},
        {"type": "type", "text": "你好", "method": "paste"},
        {"type": "key", "key": "enter"},
    ]})
    assert resp["isError"] is True
    assert "not available inside" in _body(resp)
    assert srv.bridge._calls == [] and events == []


def test_batch_type_with_keys_still_types():
    srv, events = _server()
    result = asyncio.run(srv._tool_batch(ops=[
        {"type": "type", "text": "hi", "method": "keys"},
    ]))
    assert result["ok"] is True
    assert result["results"][0]["chars"] == 2
    assert events == []


# ── which clipboard ──

def test_mock_mode_records_instead_of_writing():
    srv = ClawTouchMcpServer(ServerConfig(screen_w=1920, screen_h=1080, mock=True))
    srv.bridge = MockBridge()
    resp = _paste(srv, "你好")
    assert _body(resp)["ok"] is True
    assert isinstance(srv._clipboard, RecordingClipboard)
    assert srv._clipboard.last_text == "你好"
    assert ("key", {"modifiers": ["ctrl"], "key": "v"}) in srv.bridge._calls


def test_paste_is_windows_only_for_now(monkeypatch):
    monkeypatch.setattr(clip_mod, "sys", SimpleNamespace(platform="darwin"))
    assert clip_mod.backend(mock=False) is None
    srv = ClawTouchMcpServer(ServerConfig(screen_w=1920, screen_h=1080, mock=False))
    srv.bridge = MockBridge()
    resp = _paste(srv, "你好")
    assert resp["isError"] is True
    assert "only implemented on Windows" in _body(resp)
    assert srv.bridge._calls == []


def test_strip_and_surrogate_helpers():
    assert strip_for_paste("a\x00b\x1fc\x7fd\x85e\x9ff\u2028g\u2029h") == "abcdefgh"
    assert strip_for_paste("é “x” 🐾 \u200b") == "é “x” 🐾 \u200b"
    assert has_lone_surrogate("a\udfffb") and not has_lone_surrogate("🐾")


# ── WindowsClipboard.blocker and holds, on a fake Win32 ──

class FakeWin32:
    def __init__(self, **kw):
        self.values = {"process_session": 1, "console_session": 1,
                       "window_station": "WinSta0", "input_desktop": "Default",
                       "thread_desktop": "Default", **kw}
        self.seq = 5
        self.data = None

    def __getattr__(self, name):
        if name in ("process_session", "console_session", "window_station",
                    "input_desktop", "thread_desktop"):
            return lambda: self.values[name]
        raise AttributeError(name)

    def sequence(self):
        return self.seq

    def read_text(self, limit):
        return None if self.data is None else self.data[:limit]


@pytest.mark.parametrize("kw, expect", [
    ({}, None),
    ({"process_session": 0}, "session 0"),
    ({"process_session": None}, "could not tell"),
    ({"console_session": None}, "no Windows session"),
    ({"window_station": "Service-0x0-3e7$"}, "not WinSta0"),
    ({"window_station": None}, "not WinSta0"),
    ({"input_desktop": None}, "locked"),
    ({"input_desktop": "Winlogon"}, "locked"),
    ({"thread_desktop": None}, "could not tell which desktop"),
    ({"window_station": "winsta0", "input_desktop": "default"}, None),
])
def test_windows_blocker(kw, expect):
    reason = WindowsClipboard(FakeWin32(**kw)).blocker()
    if expect is None:
        assert reason is None
    else:
        assert reason and expect in reason


def test_windows_holds_needs_the_same_sequence_and_exact_text():
    api = FakeWin32()
    clip = WindowsClipboard(api)
    api.data = "你好".encode("utf-16-le") + b"\x00\x00"
    assert clip.holds("你好", 5)
    assert not clip.holds("你好", 6), "another write in between"
    assert not clip.holds("你", 5), "longer text on the clipboard"
    api.data = "你好吗".encode("utf-16-le") + b"\x00\x00"
    assert not clip.holds("你好", 5), "a different text with the same start"
    api.data = None
    assert not clip.holds("你好", 5), "nothing readable"


# ── _Win32.set_text, on fake user32 and kernel32 ──

MARKS = [name for name, _ in clip_mod._PRIVATE_FORMATS]


class FakeUser32:
    """One clipboard, enough for set_text. ``intruder``: another program
    writes the clipboard right after set_text closes it."""

    def __init__(self, *, register_fails_for=None, refuse_format=None, intruder=False,
                 close_fails=False):
        self.register_fails_for = register_fails_for
        self.refuse_format = refuse_format
        self.intruder = intruder
        self.close_fails = close_fails
        self.data: dict = {}
        self.set_order: list = []
        self.seq = 10
        self.owner = None
        self.opened_by = None
        self.opened = 0
        self.windows: set = set()

    def RegisterClipboardFormatW(self, name):
        return 0 if name == self.register_fails_for else 0xC000 + MARKS.index(name)

    def CreateWindowExW(self, *args):
        self.windows.add(0x51)
        return 0x51

    def DestroyWindow(self, hwnd):
        self.windows.discard(hwnd)
        return True

    def OpenClipboard(self, hwnd):
        self.opened += 1
        self.opened_by = hwnd
        return True

    def EmptyClipboard(self):
        self.data.clear()
        self.owner = self.opened_by
        self.seq += 1
        return True

    def SetClipboardData(self, fmt, handle):
        if fmt == self.refuse_format:
            return None
        self.data[fmt] = handle
        self.set_order.append(fmt)
        self.seq += 1
        return handle

    def CloseClipboard(self):
        self.seq += 3                  # Windows adds the converted text formats
        if self.intruder:
            self.data, self.owner = {13: "theirs"}, None
            self.seq += 2
        return not self.close_fails

    def GetClipboardData(self, fmt):
        return self.data.get(fmt)

    def GetClipboardOwner(self):
        return self.owner

    def GetClipboardSequenceNumber(self):
        return self.seq


class FakeKernel32:
    def __init__(self):
        self.live: set = set()
        self.freed: list = []
        self.locked: set = set()
        self.next = 0x100
        self.sizes: dict = {}
        self.contents: dict = {}

    def GlobalAlloc(self, flags, size):
        self.next += 1
        self.live.add(self.next)
        self.sizes[self.next] = size
        return self.next

    def GlobalSize(self, handle):
        return self.sizes[handle]

    def GlobalLock(self, handle):
        self.locked.add(handle)
        return handle

    def GlobalUnlock(self, handle):
        self.locked.discard(handle)
        return True

    def GlobalFree(self, handle):
        assert handle in self.live, "freed twice, or not ours"
        self.live.discard(handle)
        self.freed.append(handle)


def _fake_api(user, kernel, memmove=None):
    def copy(ptr, data, size):
        kernel.contents[ptr] = bytes(data[:size])

    api = clip_mod._Win32.__new__(clip_mod._Win32)
    api._u, api._k = user, kernel
    api._w = SimpleNamespace(HWND=lambda value: value)
    api._c = SimpleNamespace(memmove=memmove or copy,
                             string_at=lambda ptr, size: kernel.contents[ptr][:size])
    return api


TEXT = "hi".encode("utf-16-le") + b"\x00\x00"


def test_set_text_sets_the_marks_first_and_returns_the_closed_sequence():
    u, k = FakeUser32(), FakeKernel32()
    seq = _fake_api(u, k).set_text(TEXT)
    assert u.set_order == [0xC000, 0xC001, 0xC002, 13], "the marks before the text"
    assert seq == u.seq == 10 + 1 + 4 + 3, "read after CloseClipboard moved it"
    assert k.freed == [] and not k.locked
    assert not u.windows, "the owner window is destroyed"


def test_set_text_without_the_history_marks_writes_nothing():
    u, k = FakeUser32(register_fails_for=MARKS[1]), FakeKernel32()
    with pytest.raises(ClipboardError) as err:
        _fake_api(u, k).set_text(TEXT)
    assert err.value.state == "unchanged"
    assert u.opened == 0 and u.set_order == []
    assert not k.live, "what was allocated is freed"


@pytest.mark.parametrize("refused", [0xC001, 13])
def test_a_refused_format_leaves_a_cleared_clipboard_without_the_text(refused):
    u, k = FakeUser32(refuse_format=refused), FakeKernel32()
    with pytest.raises(ClipboardError) as err:
        _fake_api(u, k).set_text(TEXT)
    assert err.value.state == "cleared"
    assert 13 not in u.data
    assert k.live == set(u.data.values()), "only what the clipboard took is left"
    assert not u.windows


def test_another_writer_right_after_the_close_is_noticed():
    u, k = FakeUser32(intruder=True), FakeKernel32()
    with pytest.raises(ClipboardError) as err:
        _fake_api(u, k).set_text(TEXT)
    assert err.value.state == "unknown"
    assert k.freed == [], "what the clipboard took is not ours to free"
    assert not u.windows


def test_a_clipboard_left_open_is_reported_as_unknown():
    u, k = FakeUser32(close_fails=True), FakeKernel32()
    with pytest.raises(ClipboardError) as err:
        _fake_api(u, k).set_text(TEXT)
    assert err.value.state == "unknown"
    assert not u.windows


@pytest.mark.parametrize("close_fails", [False, True])
def test_read_text_gives_nothing_when_the_clipboard_stays_open(close_fails):
    u, k = FakeUser32(), FakeKernel32()
    api = _fake_api(u, k)
    api.set_text(TEXT)
    u.close_fails = close_fails
    assert api.read_text(64) == (None if close_fails else TEXT)
    assert api.read_text(2) == (None if close_fails else TEXT[:2])
    assert not k.locked


def test_a_failed_copy_frees_its_memory():
    u, k = FakeUser32(), FakeKernel32()
    copies = []

    def memmove(ptr, data, size):
        copies.append(ptr)
        if len(copies) == 2:
            raise OSError("copy failed")

    with pytest.raises(OSError):
        _fake_api(u, k, memmove).set_text(TEXT)
    assert not k.live and not k.locked
    assert u.opened == 0


# ── the real Win32 clipboard, in a private window station ──

_PRIVATE_STATION_PROBE = r"""
import ctypes, json, os, sys
from ctypes import wintypes as w
u = ctypes.WinDLL("user32", use_last_error=True)
u.CreateWindowStationW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID]
u.CreateWindowStationW.restype = w.HANDLE
u.SetProcessWindowStation.argtypes = [w.HANDLE]
u.SetProcessWindowStation.restype = w.BOOL
u.CreateDesktopW.argtypes = [w.LPCWSTR, w.LPCWSTR, w.LPVOID, w.DWORD, w.DWORD, w.LPVOID]
u.CreateDesktopW.restype = w.HANDLE
u.SetThreadDesktop.argtypes = [w.HANDLE]
u.SetThreadDesktop.restype = w.BOOL
u.RegisterClipboardFormatW.argtypes = [w.LPCWSTR]
u.RegisterClipboardFormatW.restype = w.UINT
u.IsClipboardFormatAvailable.argtypes = [w.UINT]
u.IsClipboardFormatAvailable.restype = w.BOOL
# Without a name the station is named after the logon session, so there is
# only one, and another program may have it already: Chromium keeps its
# sandbox processes on it. CWF_CREATE_ONLY (1) refuses one that exists, whose
# clipboard is not this test's to write. It only makes sure the station is
# new: another program could still open it during the test's half second.
shared = os.environ.get("CLAWTOUCH_TEST_SPARE_STATION") == "1"
station = u.CreateWindowStationW(None, 0 if shared else 1, 0x37F, None)
if not station:
    err = ctypes.get_last_error()
    print(json.dumps({"skip": "the logon session's spare window station is in use, "
                      "so its clipboard is not private; set "
                      "CLAWTOUCH_TEST_SPARE_STATION=1 to write it anyway"
                      if err == 183 else "no private window station (%d)" % err}))
    sys.exit(0)
if not u.SetProcessWindowStation(station):
    print(json.dumps({"skip": "no private window station (%d)" % ctypes.get_last_error()}))
    sys.exit(0)
desk = u.CreateDesktopW("ctmcp", None, None, 0, 0x10000000, None)
if not desk or not u.SetThreadDesktop(desk):
    print(json.dumps({"skip": "no private desktop (%d)" % ctypes.get_last_error()}))
    sys.exit(0)
from clawtouch_mcp.clipboard import WindowsClipboard, _Win32
api = _Win32()
name = api.window_station()
if not name or name.lower() == "winsta0":
    print(json.dumps({"abort": "still on WinSta0"}))   # never write the user's clipboard
    sys.exit(3)
clip = WindowsClipboard(api)
text = "你好，ClawTouch — emoji 🐾 “quotes” é"
out = {"station": name, "blocker": clip.blocker()}
seq = clip.write(text)
out["holds"] = clip.holds(text, seq)
out["marked"] = bool(u.IsClipboardFormatAvailable(
    u.RegisterClipboardFormatW("ExcludeClipboardContentFromMonitorProcessing")))
out["holds_other"] = clip.holds(text + "x", seq)
out["exact_bytes"] = api.read_text(4096) == text.encode("utf-16-le") + b"\x00\x00"
seq2 = clip.write("second")
out["seq_moved"] = seq2 != seq
out["first_gone"] = not clip.holds(text, seq)
out["second_holds"] = clip.holds("second", seq2)
print(json.dumps(out))
"""


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 clipboard")
def test_windows_clipboard_round_trip_in_a_private_window_station():
    proc = subprocess.run(
        [sys.executable, "-c", _PRIVATE_STATION_PROBE],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    if "skip" in out:
        pytest.skip(out["skip"])
    assert out["station"].lower() != "winsta0"
    assert "not WinSta0" in out["blocker"], "a server off WinSta0 must not paste"
    assert out["holds"] and not out["holds_other"]
    assert out["marked"], "kept out of clipboard history"
    assert out["exact_bytes"]
    assert out["seq_moved"] and out["first_gone"] and out["second_holds"]
