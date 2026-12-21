/**
 * The tools that send input straight to the server — typing, keys,
 * scrolling — as plain functions, so they are tested without a host
 * (index.js imports the host's `@deepseek-ai/dsh-tools`; this does not).
 *
 * Each one reports only input that happened. A dry run and a server with
 * no device (`--mock`) both answer "would …" with the reason, and whether
 * the server is a mock is settled BEFORE anything is sent: a question that
 * failed after the keys went out would report a failure for input that
 * happened, and invite the agent to send it twice.
 */
import {
  describeResult, LocateError, SIMULATED_NOTE, DRY_RUN_NOTE, stopIfCancelled,
} from './locator.js'
import { codePoints, untypableChars, untypableMessage } from './typing.js'

/**
 * Call a raw clawtouch-mcp tool and require it to say it SUCCEEDED.
 *
 * Every action tool answers `{ ok: true, ... }`. Treating "no error" as
 * success meant an unreadable reply — non-JSON text, an empty body, a
 * result whose `ok` never arrived — still produced "typed 12 characters".
 * Physical input either happened or it did not, and the agent has no other
 * way to find out.
 */
export async function mcpCall(locator, tool, args, signal) {
  const res = await locator.mcp.callTool(tool, args, { signal })
  if (res.isError) throw new Error(`${tool} failed: ${replyText(res)}`)
  if (!res.json || res.json.ok !== true) {
    throw new Error(`${tool} did not confirm it ran: ${replyText(res) || 'empty reply'}`)
  }
  return res.json
}

/** At most 300 characters of a reply, and its `warning` in full: the server
 *  puts it last, and it is the part that says to look before going on (a
 *  paste that may or may not have happened). */
function replyText(res) {
  const text = (res.text ?? '').slice(0, 300)
  const warning = res.json?.warning
  return typeof warning === 'string' && !text.includes(warning)
    ? `${text} … warning: ${warning}`
    : text
}

/** "clicked" only when something really was clicked — a dry run that says
 *  it clicked is a lie the agent then reasons from. */
export function clickVerb(result) {
  return result && result.clicked ? 'clicked' : 'would click'
}

/** Run what follows a target click so that ANY failure in it — a cancel
 *  before the send, a cancel inside it (the server restarting), the send
 *  itself — still carries the record of the click that already happened.
 *  Otherwise "cancelled before typing" would read as no input at all. */
async function afterClick(prefix, fn) {
  try {
    return await fn()
  } catch (err) {
    if (prefix.length) throw new LocateError(`${prefix.join('; ')}; then ${err.message}`)
    throw err
  }
}

/** Click `target` first when one was given; the summary line it produced.
 *  `exec` is the tool call's execution context: its signal cancels, and its
 *  agent says which conversation model the eye borrows. */
async function clickFirst(locator, args, exec) {
  if (!args.target) return []
  const clicked = await locator.click({
    target: args.target, window: args.window, signal: exec?.signal, exec,
  })
  return [describeResult(clicked, clickVerb(clicked))]
}

/** Whether the clawtouch-mcp in use can paste: its hid.type takes method
 *  "paste". An older one ignores an argument it does not know and would
 *  type the text key by key instead. */
async function serverCanPaste(mcp) {
  if (typeof mcp.start === 'function') await mcp.start()
  const tool = (mcp.tools ?? []).find((t) => t.name === 'hid.type')
  const methods = tool?.inputSchema?.properties?.method?.enum
  return Array.isArray(methods) && methods.includes('paste')
}

const PASTE_OLD_SERVER = 'nothing was typed or clicked: this clawtouch-mcp '
  + 'cannot paste. Update it from the plugin settings page, or type plain ASCII.'
const PASTE_NOT_WINDOWS = 'nothing was typed or clicked: pasting is only '
  + 'supported on Windows so far. Type plain ASCII instead.'

/** computer_type. `platform` is the computer the server (and this plugin,
 *  which starts it) runs on; a parameter only so tests can set it. */
export async function typeText({ locator, config }, args, exec, platform = process.platform) {
  const method = args.method ?? 'keys'
  if (method !== 'keys' && method !== 'paste') {
    throw new LocateError('nothing was typed or clicked: method must be '
      + `"keys" or "paste", got ${JSON.stringify(method)}`)
  }
  // Before the target click as well as before the typing: text that cannot
  // be typed, or a paste that cannot happen, makes the whole call pointless,
  // and a field clicked for nothing is still a change on screen.
  if (method === 'keys') {
    const untypable = untypableChars(args.text)
    if (untypable.length) throw new LocateError(untypableMessage(untypable, platform))
  } else {
    if (platform !== 'win32') throw new LocateError(PASTE_NOT_WINDOWS)
    if (!config.dryRun && !(await serverCanPaste(locator.mcp))) {
      throw new LocateError(PASTE_OLD_SERVER)
    }
  }
  const prefix = await clickFirst(locator, args, exec)
  const length = codePoints(args.text)
  const verb = method === 'paste' ? 'paste' : 'type'
  if (config.dryRun) {
    return { summary: [...prefix, `would ${verb} ${length} characters — ${DRY_RUN_NOTE}`].join('; ') }
  }
  const res = await afterClick(prefix, async () => {
    const simulated = await locator.simulated()
    stopIfCancelled(exec?.signal, 'typing')
    const callArgs = method === 'paste' ? { text: args.text, method } : { text: args.text }
    return { ...(await mcpCall(locator, 'hid.type', callArgs, exec?.signal)), simulated }
  })
  const simulated = res.simulated
  const sent = Number.isInteger(res.chars) ? res.chars : length
  // The server drops control characters on purpose (a stray newline must not
  // submit a chat draft). Say so, or "typed 11 characters" for a 12-character
  // request leaves the agent guessing which one went missing.
  const dropped = length - sent
  const note = dropped > 0
    ? ` (${dropped} control character${dropped === 1 ? '' : 's'} such as a `
      + 'newline or tab left out — send Enter or Tab with computer_key)'
    : ''
  // The board confirms that it pressed Ctrl+V, not that the field took the
  // text; text of control characters only is not pasted at all.
  const pasted = sent > 0 ? `pressed Ctrl+V to paste ${sent} characters` : 'pasted nothing'
  let line = simulated
    ? `would ${verb} ${sent} characters${note} — ${SIMULATED_NOTE}`
    : `${method === 'paste' ? pasted : `typed ${sent} characters`}${note}`
  if (method === 'paste' && !simulated && sent > 0) {
    // Only what the server reports: another program may have changed the
    // clipboard since the write ("unknown", with a warning that says so).
    if (res.clipboard === 'replaced') line += '; the clipboard now holds this text'
    if (!res.warning) line += '. Check the field on a screenshot before pressing Enter'
  }
  if (res.warning) line += `; ${res.warning}`
  return { summary: [...prefix, line].join('; ') }
}

/** computer_key. */
export async function pressKey({ locator, config }, args, exec) {
  const mods = Array.isArray(args.modifiers) ? args.modifiers : []
  const combo = [...mods, args.key].join('+')
  if (config.dryRun) return { summary: `would press ${combo} — ${DRY_RUN_NOTE}` }
  const simulated = await locator.simulated()
  stopIfCancelled(exec?.signal, `pressing ${combo}`)
  await mcpCall(locator, 'hid.key', { key: args.key, modifiers: mods }, exec?.signal)
  return {
    summary: simulated ? `would press ${combo} — ${SIMULATED_NOTE}` : `pressed ${combo}`,
  }
}

/** computer_scroll. */
export async function scrollWheel({ locator, config }, args, exec) {
  const prefix = await clickFirst(locator, args, exec)
  if (config.dryRun) {
    return { summary: [...prefix, `would scroll ${args.amount} — ${DRY_RUN_NOTE}`].join('; ') }
  }
  const simulated = await afterClick(prefix, async () => {
    const sim = await locator.simulated()
    stopIfCancelled(exec?.signal, 'scrolling')
    // The wire argument is `delta`, not `amount`. Naming it `amount` at the
    // agent-facing edge is fine; passing that name through was not — the
    // server rejected every call with a KeyError.
    await mcpCall(locator, 'hid.scroll', { delta: args.amount }, exec?.signal)
    return sim
  })
  const line = simulated
    ? `would scroll ${args.amount} — ${SIMULATED_NOTE}`
    : `scrolled ${args.amount}`
  return { summary: [...prefix, line].join('; ') }
}
