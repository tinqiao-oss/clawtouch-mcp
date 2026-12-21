<!-- mcp-name: io.github.tinqiao-oss/clawtouch-mcp -->

**English** | [简体中文](https://github.com/tinqiao-oss/clawtouch-mcp/blob/master/README.zh-CN.md)

# clawtouch-mcp

> **Give your AI agent real hands.**
> An MCP server that lets Claude Desktop, Cursor, Cline, OpenClaw, Hermes Agent
> or any other MCP client move a real mouse and press real keys through a USB
> HID device.

[![PyPI version](https://img.shields.io/pypi/v/clawtouch-mcp.svg)](https://pypi.org/project/clawtouch-mcp/)
[![Python](https://img.shields.io/pypi/pyversions/clawtouch-mcp.svg)](https://pypi.org/project/clawtouch-mcp/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://github.com/tinqiao-oss/clawtouch-mcp/blob/master/LICENSE)
[![Website: clawtouch.cn](https://img.shields.io/badge/website-clawtouch.cn-orange.svg)](https://clawtouch.cn/en/open-source.html)
[![clawtouch-mcp MCP server](https://glama.ai/mcp/servers/tinqiao-oss/clawtouch-mcp/badges/score.svg)](https://glama.ai/mcp/servers/tinqiao-oss/clawtouch-mcp)

<p align="center">
  <img src="https://raw.githubusercontent.com/tinqiao-oss/clawtouch-mcp/master/docs/assets/hero.png" alt="clawtouch-mcp data flow: an AI agent sends MCP tool calls over stdio JSON-RPC to clawtouch-mcp, which forwards framed bytes over USB-CDC to a Raspberry Pi Pico 2 or ESP32-S3 running ClawTouch HID firmware, which emits standard USB HID reports to the target OS (Windows / macOS / Linux)." width="900">
</p>

`clawtouch-mcp` runs on the computer you want to control and offers mouse and
keyboard actions as MCP tools. Each call goes over USB serial to a small board
plugged into that computer, and the board passes it on as an ordinary USB mouse
or keyboard report.

- **Real input.** The system sees a physical mouse and keyboard, not synthetic
  events, and needs no input driver.
- **Local.** No account, no API key, and the server makes no network calls.
- **Just the hands.** No LLM and no agent loop. Your agent reads the screen and
  decides what to do.

It suits kiosks and locked-down machines, accessibility, compatibility testing
and test rigs. For everyday desktop apps, software-only control is usually
enough.

> ⚠️ A connected agent can do whatever a person at the keyboard can. Read
> [Safety](#safety) before you connect one.

## Quickstart

1. **Get a board.** Flash a Raspberry Pi Pico 2 (about $8) with the open
   [clawtouch-hid](https://github.com/tinqiao-oss/clawtouch-hid) firmware
   ([guide](https://github.com/tinqiao-oss/clawtouch-hid/blob/master/docs/flash-guide.md)),
   or get a [pre-flashed kit](https://clawtouch.cn/en/open-source.html#get-hardware)
   (ships within China). An ESP32-S3 works too, but always needs `--port`.

2. **Install** (Python 3.10+). Leave out `[screenshot]` if the agent does not
   need to see the screen.

   ```bash
   pip install "clawtouch-mcp[screenshot]"
   ```

3. **Add it to your MCP client.** For Claude Desktop, in
   `claude_desktop_config.json`:

   ```json
   {
     "mcpServers": {
       "clawtouch": {
         "command": "clawtouch-mcp",
         "args": ["--allow-screenshot"]
       }
     }
   }
   ```

   `--allow-screenshot` lets the agent capture this screen; screenshots stay off
   without it. Configs for Claude Code, Cursor, OpenClaw, Hermes Agent, ChatGPT
   Desktop, Codex CLI, Cherry Studio and Trae are in
   [INTEGRATIONS.md](https://github.com/tinqiao-oss/clawtouch-mcp/blob/master/examples/integrations/INTEGRATIONS.md).

4. **Restart the client and try it:** *"Take a screenshot, find the search box,
   click it and type hello world."*

The [Windows](https://github.com/tinqiao-oss/clawtouch-mcp/blob/master/docs/windows-setup.md)
and [macOS](https://github.com/tinqiao-oss/clawtouch-mcp/blob/master/docs/macos-setup.md)
guides cover serial ports, permissions and input methods.

| Option | What it does |
|---|---|
| `--port COM7` | Use this serial port. Without it, a Raspberry Pi board is found automatically |
| `--screen 1920x1080` | Keep coordinates inside this area. Default: the primary monitor |
| `--allow-screenshot` | Turn on `hid.screenshot` and `screen.windows` |
| `--mock` | No board needed: calls succeed, nothing moves |

`clawtouch-mcp --help` lists the rest.

## Tools

17 by default, 19 with `--allow-screenshot`:

| Group | Tools |
|---|---|
| Mouse | `hid.click` `hid.move` `hid.hover` `hid.drag` `hid.scroll` `hid.mouse_button_down` `hid.mouse_button_up` |
| Keyboard | `hid.type` `hid.key` `hid.key_press` `hid.key_release` `hid.hold_key` |
| Batch, panic stop | `hid.batch` `hid.release_all` |
| Board | `device.list` `device.info` `device.status` |
| Screen (opt-in) | `hid.screenshot` `screen.windows` |

- Coordinates are screen pixels (points on a Retina Mac). If the cursor position
  cannot be read, as on Wayland, the call returns an error instead of guessing.
- `hid.type` types plain ASCII, key by key. For Chinese, emoji or curly quotes,
  pass `method="paste"` (Windows for now): the server puts the text on the
  clipboard, replacing what was there, and the board presses Ctrl+V. Elsewhere,
  put the text on the clipboard yourself and paste it.
- The board acts on the computer it is plugged into, so the server runs there.
  The agent can be on
  [another machine](https://github.com/tinqiao-oss/clawtouch-mcp/blob/master/docs/usage.md#agent-on-another-machine).

[Using clawtouch-mcp](https://github.com/tinqiao-oss/clawtouch-mcp/blob/master/docs/usage.md)
describes every tool, how moves and clicks work, and how to write your own loop.

## Safety

An agent connected here can open programs, run commands and delete files. Prompt
injection or a model mistake can make it do things you never asked for, and the
server passes every call to the hardware without judging it.

- Prefer a separate machine you can wipe, and a least-privilege account.
- Keep saved passwords and logged-in accounts off it.
- Keep a person in the loop for anything that cannot be undone.
- The surest way to stop the input is to unplug the board. `hid.release_all` lets
  go of held keys and buttons.

[Safety and acceptable use](https://github.com/tinqiao-oss/clawtouch-mcp/blob/master/docs/safety.md)
has the full risk notice, the built-in limits and more ways to reduce the risk.

## Acceptable use

Built for accessibility, RPA, test automation and kiosks. Not for mass account
creation or multi-account operations, not for getting around a platform's
anti-fraud, anti-abuse or risk controls, and not for accounts you are not
authorized to operate. The
[full statement](https://github.com/tinqiao-oss/clawtouch-mcp/blob/master/docs/safety.md#acceptable-use)
describes what the maintainers support; it adds no restrictions to the MIT License.

## Related projects

If the input does not have to come from a USB device, software-only servers such
as [computer-use-mcp](https://github.com/domdomegg/computer-use-mcp) and
[computer-control-mcp](https://github.com/AB498/computer-control-mcp) are simpler.
[mcp-serial-hid-kvm](https://github.com/sunasaji/mcp-serial-hid-kvm) also sends
input through hardware, using a USB-HID chip and a capture card, and
[HIDAgent](https://arxiv.org/abs/2602.00492) from CMU is a research toolkit with a
similar idea. Here the firmware and the wire protocol are open too, in
[clawtouch-hid](https://github.com/tinqiao-oss/clawtouch-hid).

## Contributing and license

Bug fixes, client configs, docs, translations and tools built on the existing HID
actions are welcome; see
[CONTRIBUTING.md](https://github.com/tinqiao-oss/clawtouch-mcp/blob/master/CONTRIBUTING.md).
A Python + Node SDK, `clawtouch-bridge-sdk`, is planned.

MIT © Beijing Tinqiao Technology Co., Ltd. — see
[LICENSE](https://github.com/tinqiao-oss/clawtouch-mcp/blob/master/LICENSE)
(English, authoritative) and
[LICENSE.zh-CN.md](https://github.com/tinqiao-oss/clawtouch-mcp/blob/master/LICENSE.zh-CN.md)
(non-official Chinese translation, for reference).

Third-party dependencies and their licenses are listed in
[NOTICE](https://github.com/tinqiao-oss/clawtouch-mcp/blob/master/NOTICE).
Trademarks (ClawTouch, Tinqiao, and third-party marks referenced in this
repository) are covered separately in
[TRADEMARKS.md](https://github.com/tinqiao-oss/clawtouch-mcp/blob/master/TRADEMARKS.md)
— the MIT License does **not** grant any trademark rights.

Maintained by Tinqiao Technology, the team behind
[ClawTouch](https://clawtouch.cn). Questions: `support@tinqiao.com`.
