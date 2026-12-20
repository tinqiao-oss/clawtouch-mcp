<!-- mcp-name: io.github.tinqiao-oss/clawtouch-mcp -->

# Installing clawtouch-mcp (Cline / AI-assisted setup)

This file gives an AI assistant (e.g. Cline) the exact steps to install and
configure **clawtouch-mcp**, an MCP stdio server that exposes physical USB HID
mouse / keyboard actions as agent tools. See [docs/usage.md](docs/usage.md) for
the full reference; this is the condensed install path.

## Prerequisites

- **Python 3.10+** with `pip` available.
- **Hardware (for real input):** a ClawTouch HID device, or any Raspberry Pi
  Pico 2 / RP2350 board flashed with the open
  [clawtouch-hid](https://github.com/tinqiao-oss/clawtouch-hid) firmware,
  connected over USB. An ESP32-S3 board works too, but always needs
  `--port`: only Raspberry Pi boards are detected automatically.
- **No hardware yet?** Run in `--mock` mode: every tool is registered and
  callable, calls succeed, nothing physically moves. Use this to verify the
  install end-to-end before any hardware is attached.
- No API key, no account, no cloud, no network access — the server speaks only
  stdio JSON-RPC to the client and USB serial to the board.

## Step 1 — Install

```bash
pip install clawtouch-mcp
```

Optional screenshot tool (`hid.screenshot`, off by default) needs extra deps:

```bash
pip install "clawtouch-mcp[screenshot]"
```

## Step 2 — Register the server with Cline

Add this entry to Cline's `cline_mcp_settings.json` (the `mcpServers` map).

**First-run verification with no hardware (recommended — confirms setup works
even before a device is attached):**

```json
{
  "mcpServers": {
    "clawtouch": {
      "command": "clawtouch-mcp",
      "args": ["--mock", "--log-level", "INFO"]
    }
  }
}
```

**With real hardware**, drop `--mock` and let it auto-detect the board + screen:

```json
{
  "mcpServers": {
    "clawtouch": {
      "command": "clawtouch-mcp",
      "args": []
    }
  }
}
```

On Windows, pass the COM port explicitly if auto-detect picks the wrong one, and
optionally clamp coordinates to one monitor:

```json
{
  "mcpServers": {
    "clawtouch": {
      "command": "clawtouch-mcp",
      "args": ["--port", "COM7", "--screen", "1920x1080"]
    }
  }
}
```

> If the `clawtouch-mcp` console script is not on PATH in your environment, use
> `"command": "python"` with `"args": ["-m", "clawtouch_mcp", "--mock", "--log-level", "INFO"]`
> instead — identical flags.

## Step 3 — Verify

After Cline reloads its MCP servers, the `clawtouch` server should connect and
expose **17 tools**: 14 always-on `hid.*` input tools + 3 read-only `device.*`
tools. Passing `--allow-screenshot` adds two more — `hid.screenshot` and
`screen.windows` — for 19. Call `device.info` to see the active connection — in
`--mock` it reports the mock backend. With `--log-level INFO` the server also logs
`14 HID tools + 3 device tools + 0 screen tools registered` to stderr at startup.

## Safety

This grants an agent real keyboard / mouse reach over the host — the same reach
as a person at the keyboard. Read
[Safety and acceptable use](docs/safety.md) before connecting an autonomous agent: prefer a
dedicated / wipeable machine and a least-privilege account, keep a human in the
loop for consequential actions, and keep `hid.release_all` (or simply unplugging
the device) reachable as a panic stop.
