**English** | [简体中文](usage.zh-CN.md)

# Using clawtouch-mcp

The details behind the [README](../README.md): every tool, how moves and clicks
work, typing text other than ASCII, running the agent on another machine,
screenshots, and writing your own loop.

## Tools

| Tool | Purpose |
|------|---------|
| `hid.click` | Click at (x, y) |
| `hid.move` | Move the mouse to (x, y) |
| `hid.hover` | Move to (x, y), then idle |
| `hid.type` | Type ASCII text (US layout); `method="paste"` enters any text through the clipboard (Windows). See [Typing](#typing) |
| `hid.scroll` | Wheel scroll up / down |
| `hid.key` | Press a named key or shortcut (`enter`, `ctrl+c`, …) |
| `hid.release_all` | Panic stop — release every held button and key |
| `hid.mouse_button_down` | Press a mouse button without releasing (drag start) |
| `hid.mouse_button_up` | Release a held mouse button (drag end) |
| `hid.drag` | Drag from one point to another while holding a button |
| `hid.key_press` | Press a key/shortcut without releasing |
| `hid.key_release` | Release a held key (no args = release everything) |
| `hid.hold_key` | Press, wait, then release |
| `hid.batch` | Run a pre-planned sequence of ≤10 HID actions in one call (strict order) |
| `hid.screenshot` | Screenshot a monitor or a `region` — JPEG q80 default, `format='png'` for lossless. `max_width` bounds the returned width; `markers` stamps two calibration markers for vision-model coordinate work (opt-in, requires `--allow-screenshot`) |
| `screen.windows` | List visible top-level windows with titles and screen rectangles, so a capture can be cropped to one window (opt-in, requires `--allow-screenshot`; Windows + macOS). See [below](#window-list) |
| `device.list` | List candidate HID board ports |
| `device.info` | Active connection info |
| `device.status` | Ask the board what it is: firmware version, board name, and whether moves use the absolute pointer (and if not, why). Opens the port if it is closed; sends no HID report, so nothing is pressed or moved. "No board" and "board silent" come back as answers, not errors |

With `--log-level INFO`, the startup log counts them as `14 HID tools + 3 device
tools + 0 screen tools registered`. With `--allow-screenshot` it reads `15 HID
tools + 3 device tools + 1 screen tools`, because `hid.screenshot` is counted
under its `hid.` prefix.

## Moving and clicking

- **Absolute by default.** `{"x": 640, "y": 360}` lands on that screen pixel.
  The server reads the cursor position (Win32 / CoreGraphics / X11), sends the
  board the offset as a relative move, then reads the cursor again and corrects
  what is left.
- **One step on Windows.** With clawtouch-hid firmware 1.2+, a target on the
  primary monitor is first reached with one absolute-pointer report (measured:
  ~30 ms instead of ~200 ms, on the pixel). The cursor is still read back before
  anything is clicked. Older firmware keeps the relative path, and
  `--no-abs-pointer` turns this off.
- **Glides.** With `move_ms` the cursor slides there in about that many
  milliseconds; reading the position back, and any correction, comes on top.
  Where the point above applies to both ends, every step of the slide is an
  absolute-pointer report, so the cursor goes straight to the target. Elsewhere
  the steps are relative, and a system with pointer acceleration makes them
  longer: the slide gets there early and stops at the target or a step before
  it; the rest is corrected.
- **Raw moves.** `relative=true` skips the cursor query and sends the pixel delta
  as it is.
- **No guessing.** Where the cursor cannot be read (on Wayland, for example),
  the call returns an error instead of clicking somewhere else. The same goes for
  a cursor that does not get within 5 px of the target on each axis, for example
  because the computer is too busy to move it.
- **Screen area.** Without `--screen`, coordinates are kept inside the one display
  found at startup (the primary monitor on Windows). The result says so when a
  coordinate was changed. To reach a second display, pass the size of the whole
  desktop. A display left of or above the primary one has negative coordinates
  and cannot be reached.

## Dragging, holding and batches

- `hid.drag` presses the button, glides to the target (`move_ms`, 300 by default;
  0 glides as fast as it can), stays there for a tenth of a second and releases: a web page needs a moment to
  notice what is dragged onto it. With `relative=true` it releases at once, so a
  drag can end in a flick. It also tries to release the button when something
  fails on the way, wherever the cursor is by then; `up_acked` in the result says
  whether the board confirmed it. If the board does not confirm the press, the
  drag stops at the start point (the press may still have gone through).
- With the absolute pointer, a drag is one device holding the button and another
  moving the cursor. If an app does not follow that, start the server with
  `--no-abs-pointer`.
- `hid.mouse_button_down` / `up`, `hid.key_press` / `key_release` and
  `hid.hold_key` match the held-input actions of Anthropic's Computer Use tool.
  `hid.key_press('shift')` holds just Shift, for shift-clicking several items
  (and `hid.key('win')` taps just the Windows key). While keys pressed this way
  are down, `hid.type` is refused: the text would go out with them held.
  `hid.key_release` with no key releases everything. When the server exits it
  tries to release whatever is still held, and while something is held the
  port is not given up when idle.
- `hid.batch` runs up to 10 actions in one call, in strict order. It is for
  sequences you already know, such as a set of coordinates a solver worked out.
  For "act, look, decide", use separate calls.
- Inside a batch, each click is followed by a pause of about 50 ms so the system
  does not merge or drop clicks, and a button held during a move to a position
  goes up about 100 ms after it at the earliest. `delay_ms` on the click or the
  move changes that; `0` turns it off.

## Typing

- `hid.type` presses one key per character on a US layout, so by default it
  takes plain ASCII. Text with any other character (Chinese, emoji, curly
  quotes) is refused before anything is typed. Newlines and tabs are left out:
  send them with `hid.key`.
- `method="paste"` (Windows for now) enters any text: the server puts it on the
  clipboard and the board presses Ctrl+V. It also gets around an input method
  such as Chinese Pinyin, which turns typed letters into candidates.
  - It replaces what was on the clipboard and does not put it back: a target
    that reads the clipboard late would otherwise paste the old content. The
    text is marked to stay out of Windows clipboard history and cloud sync; if
    the marks cannot be set, the text is not written (the result says whether
    the old content is still there).
  - Before writing the clipboard it checks that a board answers and that this
    server runs where the board's keys go: in the Windows session on the
    physical console, on its interactive window station (WinSta0) and on the
    desktop that has the keyboard. A server started over SSH, as a service, or
    in a Remote Desktop or another user's session fails this, and Ctrl+V would
    paste whatever was copied last. A locked screen is refused too, and so is
    a UAC prompt on the secure desktop (the Windows default).
  - Ctrl+V goes out only while the clipboard still holds exactly the text. If
    the board does not confirm the Ctrl+V, or another program changes the
    clipboard around the paste, the result carries a `warning`. Either way,
    check a screenshot before pressing Enter: the field may refuse a paste, and
    some targets, such as Linux terminals, paste with another shortcut.
  - The result says what the clipboard holds: `"clipboard": "replaced"` while
    it still holds the text, `"unknown"` once another program may have changed
    it, and `"unchanged"` or `"cleared"` when the write failed.
  - Not available inside `hid.batch`, which would go straight on to its next
    action.
- On macOS and Linux, put the text on the clipboard yourself (`pbcopy`,
  `wl-copy`, `xclip`) and send `hid.key` with `cmd+v` or `ctrl+v`.

## When agents should use these tools

The server tells agents to treat physical input as a fallback: use `hid.*` only
when no file, browser or OS API can do the job, or when the user asks for a
physical keyboard and mouse. The advice is in the MCP `instructions` field of
the `initialize` response, and again at the start of every `hid.*` description
in case a client ignores the first. The `device.*` tools only read, so they do
not carry it.

## Agent on another machine

The board takes its commands over the same USB cable that carries its keyboard
and mouse. So it always acts on the computer it is plugged into, and
`clawtouch-mcp` runs there. The agent can be elsewhere: have your MCP client
start `clawtouch-mcp` on that computer through any transport it supports, such
as an SSH command.

Typing, keys and relative moves then work as they do locally. Absolute moves and
clicks read the cursor, and `hid.screenshot` reads the screen, so for those the
server has to run inside the logged-in desktop session. A plain SSH login often
is not:

- **Linux:** set `DISPLAY` (and `XAUTHORITY`) for the desktop's X server.
- **Windows:** OpenSSH sessions sit outside the interactive desktop, so start the
  server from within the desktop session instead.
- **macOS:** it works once Screen Recording is granted. See
  [macOS setup](macos-setup.md).

A computer that runs nothing at all cannot be driven this way. That would need a
second way to send the board commands, which this firmware does not have.

## Screenshots

`hid.screenshot` and `screen.windows` exist only when you pass
`--allow-screenshot`.

| Extra | What it adds |
|---|---|
| `clawtouch-mcp[screenshot]` | mss + Pillow: JPEG, and better downscaling on Retina screens |
| `clawtouch-mcp[screenshot-min]` | mss only: PNG, no native code |
| `clawtouch-mcp[window]` | pyobjc, which macOS needs for `screen.windows`. No effect elsewhere |

A large screen comes back scaled down, and a `region` does not start at the
screen's corner. Every image comes with `capture_rect` and `image_scale`; use both
to turn a point in the image into a point to click:

    x = capture_rect[0] + image_x / image_scale[0]
    y = capture_rect[1] + image_y / image_scale[1]

### Window list

On Windows, each window in `screen.windows` also has `visible_fraction` (how much
of it is really on top, because a capture of a covered window shows whatever
covers it), `enabled`, `raise_point` and `minimized`. `foreground` is measured on
both Windows and macOS. A field that could not be measured is left out: absent
means "not measured", never "measured and fine".

### `ImportError: dlopen(... _imaging ...) code signature ... different Team IDs`

Some Pythons on macOS only load native code signed with their own Team ID, which
blocks Pillow. The server notices and falls back to its `mss-png` backend: you
get a PNG with a `note` in the metadata, and there is nothing to fix. To choose
that backend yourself, pass `--screenshot-backend mss-png` or install
`clawtouch-mcp[screenshot-min]`. To keep JPEG, run `clawtouch-mcp` from a Python
without library validation, or give the host Python the
`com.apple.security.cs.disable-library-validation` entitlement.

## Writing your own loop

[`examples/computer_use/`](../examples/computer_use/) has two reference loops that
send a model's actions straight to the board, without an MCP client:

- [Claude Computer Use](../examples/computer_use/claude_demo.py): `client.beta.messages.stream`
  with the `computer_20251124` tool
- [OpenAI CUA](../examples/computer_use/openai_cua_demo.py): Responses API with
  `computer-use-preview`
