# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: 2026 Beijing Tinqiao Technology Co., Ltd.
"""The clipboard behind ``hid.type`` with ``method="paste"``.

The board presses keys of a US layout, so it cannot type Chinese, emoji or
curly quotes, and a Chinese input method mangles even the letters it can
type. A paste has neither problem: the server puts the text on the clipboard
and the board presses Ctrl+V.

That is safe only if the clipboard written here is the one the Ctrl+V reads.
A server started over SSH, as a service, or inside a Remote Desktop session
or another user's session writes a different clipboard, and the paste would
put whatever the person at the computer copied last (a password, say) into
the focused field. Reading the text back cannot notice, because it reads the same
wrong clipboard. ``WindowsClipboard.blocker`` refuses those cases before
anything is written.

Windows only so far. macOS and Linux have the same hazard but need other
checks (login sessions, X displays, seats), and those are not verified yet.
"""
from __future__ import annotations

import sys
import time
import unicodedata
from typing import Any, Optional

# Dropped before a paste, as hid.type drops control characters before it
# types: C0 and C1 controls and DEL (Cc), and the Unicode line and paragraph
# separators (Zl, Zp), which some apps treat as line breaks. A line break in
# a pasted command runs it in a terminal.
_DROPPED = frozenset({"Cc", "Zl", "Zp"})

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
UOI_NAME = 2
DESKTOP_READOBJECTS = 0x0001
NO_CONSOLE_SESSION = 0xFFFFFFFF
HWND_MESSAGE = -3

# Keeps the text out of Windows clipboard history (Win+V) and cloud sync,
# the way password managers do. Clipboard managers that ignore these may
# still see it.
_PRIVATE_FORMATS = (
    ("ExcludeClipboardContentFromMonitorProcessing", b"\x00\x00\x00\x00"),
    ("CanIncludeInClipboardHistory", b"\x00\x00\x00\x00"),
    ("CanUploadToCloudClipboard", b"\x00\x00\x00\x00"),
)


def strip_for_paste(text: str) -> str:
    """``text`` without the characters a paste leaves out (see _DROPPED)."""
    return "".join(ch for ch in text if unicodedata.category(ch) not in _DROPPED)


def has_lone_surrogate(text: str) -> bool:
    """True when ``text`` holds a UTF-16 surrogate code point. JSON can carry
    one (``"\\ud800"``); it is not a character and cannot be encoded."""
    return any("\ud800" <= ch <= "\udfff" for ch in text)


class ClipboardError(Exception):
    """A write that did not complete. ``state`` is what the clipboard holds
    now: "unchanged" (nothing was written), "cleared" (the old content is
    gone and the text did not go in) or "unknown" (another program wrote at
    the same moment). The message never contains the text."""

    def __init__(self, message: str, state: str) -> None:
        super().__init__(message)
        self.state = state


class RecordingClipboard:
    """For ``--mock``: remembers the last text it was given and never touches
    the real clipboard."""

    def __init__(self) -> None:
        self.last_text: Optional[str] = None
        self.writes = 0

    def blocker(self) -> Optional[str]:
        return None

    def write(self, text: str) -> int:
        self.last_text = text
        self.writes += 1
        return self.writes

    def holds(self, text: str, seq: int) -> bool:
        return seq == self.writes and text == self.last_text

    def sequence(self) -> int:
        return self.writes


class WindowsClipboard:
    """The Win32 clipboard of this process's window station."""

    # Another program may hold the clipboard open for a moment.
    OPEN_TRIES = 25
    OPEN_WAIT_S = 0.02

    def __init__(self, api: Any = None) -> None:
        self._api = api if api is not None else _Win32()

    def blocker(self) -> Optional[str]:
        """Why a paste must not happen here, or None.

        The board's keys go to the session on the physical console, and to
        the desktop that has the keyboard. Only a server in that session, on
        the interactive window station (WinSta0), shares a clipboard with
        that desktop."""
        api = self._api
        session = api.process_session()
        if session is None:
            return "could not tell which Windows session this server runs in"
        console = api.console_session()
        if console is None:
            return "no Windows session is on the physical console right now"
        if session != console:
            return (
                f"this server runs in Windows session {session}, but the board "
                f"types into the console session {console} (was the server "
                "started over SSH, as a service, or in a Remote Desktop or "
                "another user's session?). Its clipboard is not the one Ctrl+V "
                "would paste from"
            )
        station = api.window_station()
        if station is None or station.lower() != "winsta0":
            return (
                f"this server is on window station {station!r}, not WinSta0, "
                "so its clipboard is not the one Ctrl+V would paste from"
            )
        desk = api.input_desktop()
        if desk is None:
            return "the screen is locked, or a sign-in or UAC prompt has the keyboard"
        own = api.thread_desktop()
        if own is None:
            return "could not tell which desktop this server is on"
        if desk.lower() != own.lower():
            return (
                f"the keyboard is on desktop {desk!r} and this server on "
                f"{own!r}: the screen may be locked"
            )
        return None

    def write(self, text: str) -> int:
        """Put ``text`` on the clipboard. Returns the clipboard sequence
        number after the write; raises ClipboardError."""
        return self._api.set_text(text.encode("utf-16-le") + b"\x00\x00")

    def holds(self, text: str, seq: int) -> bool:
        """True when the clipboard still holds exactly ``text`` as written
        with sequence number ``seq``. Says nothing about what it holds
        otherwise: what was read is never returned."""
        api = self._api
        if api.sequence() != seq:
            return False
        want = text.encode("utf-16-le") + b"\x00\x00"
        got = api.read_text(len(want))
        return got == want and api.sequence() == seq

    def sequence(self) -> int:
        return self._api.sequence()


def backend(*, mock: bool) -> Any:
    """The clipboard for a paste on this computer, or None where paste is
    not implemented."""
    if mock:
        return RecordingClipboard()
    if sys.platform == "win32":
        return WindowsClipboard()
    return None


class _Win32:
    """The Win32 calls, with argument and result types declared so 64-bit
    handles are not cut to 32 bits. Uses its own WinDLL objects: setting
    argtypes on the shared ``ctypes.windll`` would change them for every
    other caller in the process."""

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes as w

        self._c = ctypes
        u = ctypes.WinDLL("user32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        H = w.HANDLE
        for fn, args, res in (
            (u.OpenClipboard, [w.HWND], w.BOOL),
            (u.CloseClipboard, [], w.BOOL),
            (u.EmptyClipboard, [], w.BOOL),
            (u.SetClipboardData, [w.UINT, H], H),
            (u.GetClipboardData, [w.UINT], H),
            (u.RegisterClipboardFormatW, [w.LPCWSTR], w.UINT),
            (u.GetClipboardSequenceNumber, [], w.DWORD),
            (u.GetClipboardOwner, [], w.HWND),
            (u.CreateWindowExW, [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD,
                                 ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                 ctypes.c_int, w.HWND, w.HMENU, w.HINSTANCE,
                                 w.LPVOID], w.HWND),
            (u.DestroyWindow, [w.HWND], w.BOOL),
            (u.GetProcessWindowStation, [], H),
            (u.GetThreadDesktop, [w.DWORD], H),
            (u.GetUserObjectInformationW, [H, ctypes.c_int, w.LPVOID, w.DWORD,
                                           ctypes.POINTER(w.DWORD)], w.BOOL),
            (u.OpenInputDesktop, [w.DWORD, w.BOOL, w.DWORD], H),
            (u.CloseDesktop, [H], w.BOOL),
            (k.GlobalAlloc, [w.UINT, ctypes.c_size_t], H),
            (k.GlobalLock, [H], w.LPVOID),
            (k.GlobalUnlock, [H], w.BOOL),
            (k.GlobalFree, [H], H),
            (k.GlobalSize, [H], ctypes.c_size_t),
            (k.GetCurrentProcessId, [], w.DWORD),
            (k.GetCurrentThreadId, [], w.DWORD),
            (k.ProcessIdToSessionId, [w.DWORD, ctypes.POINTER(w.DWORD)], w.BOOL),
            (k.WTSGetActiveConsoleSessionId, [], w.DWORD),
        ):
            fn.argtypes = args
            fn.restype = res
        self._u, self._k, self._w = u, k, w

    # ── where this process is ──

    def process_session(self) -> Optional[int]:
        sid = self._w.DWORD()
        if not self._k.ProcessIdToSessionId(self._k.GetCurrentProcessId(), self._c.byref(sid)):
            return None
        return int(sid.value)

    def console_session(self) -> Optional[int]:
        value = int(self._k.WTSGetActiveConsoleSessionId())
        return None if value == NO_CONSOLE_SESSION else value

    def _object_name(self, handle: Any) -> Optional[str]:
        buf = self._c.create_unicode_buffer(256)
        needed = self._w.DWORD()
        if not self._u.GetUserObjectInformationW(
            handle, UOI_NAME, buf, self._c.sizeof(buf), self._c.byref(needed),
        ):
            return None
        return buf.value

    def window_station(self) -> Optional[str]:
        handle = self._u.GetProcessWindowStation()   # not to be closed
        return self._object_name(handle) if handle else None

    def thread_desktop(self) -> Optional[str]:
        handle = self._u.GetThreadDesktop(self._k.GetCurrentThreadId())  # not to be closed
        return self._object_name(handle) if handle else None

    def input_desktop(self) -> Optional[str]:
        """Name of the desktop that has the keyboard; None when this process
        may not open it (locked screen, sign-in or UAC prompt)."""
        handle = self._u.OpenInputDesktop(0, False, DESKTOP_READOBJECTS)
        if not handle:
            return None
        try:
            return self._object_name(handle)
        finally:
            self._u.CloseDesktop(handle)

    # ── the clipboard ──

    def sequence(self) -> int:
        return int(self._u.GetClipboardSequenceNumber())

    def _open(self, owner: Any) -> bool:
        for attempt in range(WindowsClipboard.OPEN_TRIES):
            if self._u.OpenClipboard(owner):
                return True
            if attempt + 1 < WindowsClipboard.OPEN_TRIES:
                time.sleep(WindowsClipboard.OPEN_WAIT_S)
        return False

    def _global(self, payload: bytes) -> Any:
        handle = self._k.GlobalAlloc(GMEM_MOVEABLE, len(payload))
        if not handle:
            return None
        ptr = self._k.GlobalLock(handle)
        if not ptr:
            self._k.GlobalFree(handle)
            return None
        copied = False
        try:
            self._c.memmove(ptr, payload, len(payload))
            copied = True
        finally:
            self._k.GlobalUnlock(handle)
            if not copied:
                self._k.GlobalFree(handle)
        return handle

    def set_text(self, data: bytes) -> int:
        """Replace the clipboard with ``data`` (UTF-16-LE ending in a NUL
        character) as CF_UNICODETEXT, together with the private formats:
        without all of them the text is not written. Everything is allocated
        before the clipboard is emptied, so most failures leave the old
        content in place. Returns the sequence number of this write."""
        u, k = self._u, self._k
        items: list[list[Any]] = []          # [format, handle or None]
        try:
            for name, payload in _PRIVATE_FORMATS:
                fmt = u.RegisterClipboardFormatW(name)
                handle = self._global(payload) if fmt else None
                if not handle:
                    raise ClipboardError(
                        "could not prepare the marks that keep the text out "
                        "of clipboard history", "unchanged")
                items.append([fmt, handle])
            text = self._global(data)
            if text is None:
                raise ClipboardError("not enough memory for the text", "unchanged")
            items.append([CF_UNICODETEXT, text])   # set last, after the marks
            # SetClipboardData needs an owner window: with OpenClipboard(NULL)
            # EmptyClipboard leaves no owner and the data may be refused.
            owner = u.CreateWindowExW(0, "STATIC", None, 0, 0, 0, 0, 0,
                                      self._w.HWND(HWND_MESSAGE), None, None, None)
            if not owner:
                raise ClipboardError("could not create a window to own the clipboard", "unchanged")
            try:
                if not self._open(owner):
                    raise ClipboardError("another program kept the clipboard open", "unchanged")
                try:
                    if not u.EmptyClipboard():
                        raise ClipboardError("the clipboard could not be emptied", "unchanged")
                    for item in items:
                        if not u.SetClipboardData(item[0], item[1]):
                            what = ("the text" if item[0] == CF_UNICODETEXT
                                    else "the clipboard-history marks")
                            raise ClipboardError(f"the clipboard did not take {what}", "cleared")
                        item[1] = None               # the system owns it now
                finally:
                    closed = u.CloseClipboard()
                if not closed:
                    raise ClipboardError("the clipboard could not be closed", "unknown")
                # CloseClipboard moves the sequence number itself, so it is
                # read after. Another program that wrote in between took the
                # clipboard over: the number is this write's only while the
                # window still owns the clipboard, after the read.
                seq = self.sequence()
                if u.GetClipboardOwner() != owner:
                    raise ClipboardError(
                        "another program wrote the clipboard at the same moment", "unknown")
            finally:
                u.DestroyWindow(owner)
            return seq
        finally:
            for _fmt, handle in items:
                if handle:
                    k.GlobalFree(handle)

    def read_text(self, limit: int) -> Optional[bytes]:
        """At most ``limit`` bytes of the CF_UNICODETEXT data, or None when
        there is none or the clipboard stayed busy."""
        u, k = self._u, self._k
        if not self._open(None):
            return None
        got: Optional[bytes] = None
        try:
            handle = u.GetClipboardData(CF_UNICODETEXT)
            ptr = k.GlobalLock(handle) if handle else None
            if ptr:
                try:
                    got = self._c.string_at(ptr, min(int(k.GlobalSize(handle)), limit))
                finally:
                    k.GlobalUnlock(handle)
        finally:
            closed = u.CloseClipboard()
        # Left open, the clipboard would refuse the target its paste.
        return got if closed else None
