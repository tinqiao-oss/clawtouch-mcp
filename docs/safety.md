**English** | [简体中文](safety.zh-CN.md)

# Safety and acceptable use

## Runtime safety limits

* Coordinates **clamped** to `--screen WxH` so an agent can't move the mouse
  to bogus pixel positions.
* Typed text **capped at 4096 chars** per call.
* `hid.type` is for **ASCII / US-keyboard-layout text**. Control
  characters (newline / tab / etc.) are **stripped** by default so an
  agent's multi-line draft isn't accidentally submitted — send Enter with
  `hid.key("enter")` and Tab with `hid.key("tab")`. Text containing anything
  outside ASCII (CJK, emoji, curly quotes) is **refused before any of it is
  typed** — the firmware would otherwise stop at the first such character with
  the text half entered; paste that text instead (next point).
* `hid.type` with `method="paste"` (Windows only for now) puts the text on the
  **clipboard, replacing what was there** (it is not put back), and the board
  presses Ctrl+V. It drops the same control characters, and the Unicode line
  and paragraph separators. Before touching the clipboard it **refuses** when
  no board answers, when the screen is locked, and when this server does not
  share a clipboard with the desktop the board types into (started over SSH,
  as a service, or in a Remote Desktop or another user's session): Ctrl+V
  would then paste whatever was copied last. Ctrl+V goes out only while the
  clipboard still holds exactly the text, but another program can change it in
  the moment before the target reads it; when the server notices, the result
  carries a `warning`. Check a screenshot before pressing Enter. The text is
  kept out of Windows clipboard history and cloud sync (when that cannot be
  arranged, the text is not written) and out of the server's log; it is not
  available inside `hid.batch`.
* All operations **rate-limited** to `--ops-per-sec` (default 20). This
  counts *tool calls*, not individual HID reports — one call such as
  `hid.drag` or a long `hid.type` emits many reports, so the effective
  HID-report rate is higher. It is a flood / typo guard, not a security
  throttle.
* `hid.screenshot` is **disabled unless** you pass `--allow-screenshot`.
* `hid.release_all` exposed for use as a panic-stop tool from the agent.

## What an agent connected to this can do

> Read this before connecting an autonomous agent. The runtime limits
> above are flood / typo guards, **not** a security boundary against a
> misbehaving agent.

`clawtouch-mcp` turns your agent's tool calls into **real USB HID input** — the
same property that makes the legitimate use cases work (kiosks, accessibility,
compatibility testing, test rigs) carries a symmetric risk:

**An autonomous agent connected here has, in practice, the same reach over the
host as a person sitting at the keyboard.** It can open any application, run
commands in a terminal, install or remove software, and read, move, or delete
files. Because the input arrives as ordinary HID, a confirmation prompt is not
by itself a reliable barrier — treat any consent dialog as something the agent
may act on. `clawtouch-mcp` does **not** inspect intent or content; it
faithfully forwards each call to the hardware.

This can happen **without you intending it**, because the *agent* decides what
to do. The usual triggers:

- **Prompt injection.** Untrusted text the agent reads off the screen, a web
  page, or an image can carry instructions that override yours.
- **Model error.** The model misunderstands the task and acts on the wrong
  window, file, or button.
- **Over-broad autonomy.** The more open-ended the task and the fewer the
  checkpoints, the larger the blast radius.

This is an **unintended failure mode**, not a supported use — deliberately
using HID input to defeat a system's security controls is out of scope under
**Acceptable use** below. It is also distinct from software bugs in
[`SECURITY.md`](../SECURITY.md): none of those cover an agent acting against your
own intent. The MIT "AS IS / no warranty" clause is a liability disclaimer, not
an informed-risk notice; responsibility for running an autonomous agent safely
sits with you as the deployer. This notice is provided for information only —
it does not modify, narrow, or expand the MIT License, create any warranty or
duty of care, or shift liability to Tinqiao; the MIT no-warranty / no-liability
terms continue to govern in full.

## Operator mitigations

Treat an agent driving HID input like giving a capable but not-fully-trusted
operator real hands on the machine. Recommended:

- **Use a dedicated, wipeable machine (or a VM / container)** — not your primary
  computer. Local mode puts agent and target on one PC: convenient, but the
  largest blast radius; prefer a separate machine where you can.
- **Run under a least-privilege OS account**, never as administrator / root —
  the agent inherits whatever that account can do.
- **Keep secrets and logged-in accounts off the target** — no saved passwords,
  no authenticated sessions, no credentials in the prompt.
- **Keep a human in the loop** for consequential or irreversible actions
  (installing/deleting software, sending messages, financial transactions,
  agreeing to terms); don't leave the agent unattended on open-ended tasks.
- **Isolate the network** (e.g. a domain allowlist) to limit exposure to
  malicious or injection-bearing content.
- **Treat everything read from screen or web as untrusted input** and keep it
  away from sensitive data and actions.
- **Keep a panic stop reachable.** `hid.release_all` releases every held key and
  button from the agent side; physically unplugging the HID device's USB cable
  is the most reliable stop and removes the agent's input path entirely.

If you deploy this on behalf of others (accessibility, managed RPA), inform
those end users of these risks and obtain their consent.

## Acceptable use

This server is built for legitimate uses — accessibility, RPA, test
automation, kiosks where no input driver may be installed. This project
does **not** support, document, or assist
with use cases that:

- Bypass, evade, or interfere with any target platform's anti-fraud,
  anti-abuse, rate-limiting, or risk-control measures.
- Operate accounts the user does not lawfully own or have explicit
  authorization to operate.
- Are prohibited by the target application's Terms of Service in
  the user's jurisdiction.
- Violate applicable law — including, but not limited to, PRC
  *Anti-Unfair Competition Law* Art. 13 (the Internet sector
  specific provision; promulgated 2025-06-27, effective
  2025-10-15) covering improper means — including circumventing
  technical management measures — to acquire or use another
  operator's data; *Personal Information Protection Law*;
  *Cybersecurity Law*; and equivalent laws in other jurisdictions.

These statements describe the scope of our maintainer support and
documentation — they are **not** additional restrictions on the
MIT License, which continues to govern all use, modification, and
redistribution of the source code. Users are independently
responsible for evaluating their specific use case against
applicable laws and the target platform's ToS.

## Content generation — out of scope

`clawtouch-mcp` exposes hardware HID actions (mouse / keyboard / scroll
/ key combos / screenshot) as MCP tools. It does **not** generate,
synthesize, recommend, or otherwise produce text, image, audio, or
video content. The calling LLM agent is the content-generating party
and is solely responsible for any generated content and for
compliance with any content-labeling or content-moderation
obligations applicable in its jurisdiction (e.g. PRC *AI Generated
Content Labeling Measure* effective 2025-09-01).
