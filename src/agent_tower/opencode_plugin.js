// agent-tower plugin for opencode (managed by `agent-tower install --opencode`; removed by `agent-tower uninstall
// --opencode`). Do not edit the installed copy: it is rewritten on every install.
//
// opencode has no command hooks. It runs plugins inside its own process, so this one turns opencode's plugin events
// into the hook payloads the Tower already reads from Claude Code (hook_event_name, session_id, tool_name, ...) and
// pipes each to `agent-tower hook --opencode`, one at a time and in order. The hook finds the opencode process (its
// parent) and the tmux pane from the environment, so the Tower can watch and reach the tab.
//
// Mapping (opencode -> Tower), checked on opencode 1.19.6; docs/opencode.md has the details and the gaps:
//   session.created            -> SessionStart, or SubagentStart for a child session (task tool)
//   chat.message (user)        -> UserPromptSubmit (first event of a resumed session also sends SessionStart)
//   tool.execute.before/after  -> PreToolUse / PostToolUse
//   tool part with error       -> PostToolUseFailure (a rejected or failed call never reaches tool.execute.after)
//   permission.asked           -> PermissionRequest; a subagent's also blocks the TUI, so the main session gets a
//                                 Notification (subagent_permission). permission_answered once none is open
//   question.asked             -> Notification (elicitation_dialog); question.replied/rejected -> question_answered
//   session.idle               -> Stop, or SubagentStop for a child session
//   session.error (aborted)    -> Interrupt
//   session.deleted            -> SessionEnd (reason deleted)
//   dispose (exit or unload)   -> SessionEnd (reason unloaded: the session stays open while its process runs)
// Context the hook prints (where the session runs, guides, memory: opencode_context.py) goes into that session's
// system prompt. Skills whose tools exist only in Claude's own apps are hidden, and navigating or closing a Chrome tab
// someone else opened is refused (`agent-tower hook --chrome-guard`), as in Claude Code.
// Renaming: the Tower cannot type /rename into opencode, so it leaves the wanted name on the tab's pane as the tmux
// option @opencode_title (agent_set_tab, or the tab renamed in the browser); the plugin looks every few seconds,
// titles the current session with it through opencode's API, and clears the option.
// Messages (the user's answers from the questions panel): likewise, as the option @opencode_message, a JSON object
// {id, session, text}. The plugin sends it to that session (none named: the current one) once it is idle, as the user's
// next message, and puts {id, state} in its place: "taken" before sending, then "sent" or "failed". What the user has
// half typed stays as it is. @opencode_takes_messages on the pane says that this plugin can do it.
// The page: started by `agent-tower opencode`, opencode also serves its web UI; opencode_web.js puts it under the
// Tower's /apps/<port>/ and the tab gets a "Show page" (docs/opencode.md).
// Claude Code's own hooks (~/.claude/settings.json) run on the same events, with a Claude-format transcript the plugin
// keeps per session: makeClaudeHooks below, docs/opencode.md "Claude Code's own hooks run in opencode too".

import { spawn, spawnSync } from "node:child_process"
import { appendFileSync, mkdirSync, readFileSync, readdirSync, statSync, unlinkSync } from "node:fs"
import { homedir } from "node:os"
import { basename, join } from "node:path"

const BIN = "__AGENT_TOWER_BIN__"
const HOOK_ARGS = ["hook", "--opencode"]
const GUARD_ARGS = ["hook", "--chrome-guard"]
const GUARDED = ["mcp__chrome-devtools__navigate_page", "mcp__chrome-devtools__close_page"]
// claude.ai skills synced into ~/.claude/skills that drive tools or connectors opencode does not have
const CLAUDE_ONLY_SKILLS = ["built-in-browser", "chrome-browser", "computer-use", "docs", "google-workspace",
  "import-memory", "morning"]
const TIMEOUT_MS = 5000
const DEFAULT_TITLE = /^New session - \d{4}-\d\d-\d\dT/
const TITLE_OPTION = "@opencode_title"
const SESSION_OPTION = "@opencode_session"   // the session a tab shows (opencode2.py sets it on the tab's pane)
const TITLE_POLL_MS = 2000
const MESSAGE_OPTION = "@opencode_message"
const TAKES_OPTION = "@opencode_takes_messages"
const WEB_OPTION = "@web"                 // the tab's page (browser/web-tabs.js)
// 1: the terminal shows first, the page is the tab menu's "Show page". "page": the page first. Set at all: the page is ours.
const WEB_BESIDE_OPTION = "@web_beside"

const TOOL_NAMES = {
  bash: "Bash", edit: "Edit", write: "Write", read: "Read", grep: "Grep", glob: "Glob", list: "LS",
  webfetch: "WebFetch", websearch: "WebSearch", todowrite: "TodoWrite", todoread: "TodoRead", task: "Task",
  skill: "Skill", question: "AskUserQuestion",
}
const INPUT_KEYS = { filePath: "file_path", filepath: "file_path", oldString: "old_string", newString: "new_string",
  replaceAll: "replace_all" }
// MCP tools are named <server>_<tool> in opencode; the Tower knows its own and the shared Chrome's by Claude's names.
const MCP_SERVERS = ["agent-tower", "chrome-devtools"]

function toolName(name) {
  if (!name) return name
  if (TOOL_NAMES[name]) return TOOL_NAMES[name]
  for (const server of MCP_SERVERS) {
    if (name.startsWith(server + "_")) return `mcp__${server}__${name.slice(server.length + 1)}`
  }
  return name
}

function toolInput(args) {
  if (!args || typeof args !== "object" || Array.isArray(args)) return args ?? {}
  const out = {}
  for (const [key, value] of Object.entries(args)) {
    if (key === "diff" || key === "filediff") continue   // permission metadata: big, and the Tower doesn't read it
    out[INPUT_KEYS[key] ?? key] = value
  }
  return out
}

function clip(text, n) {
  const s = typeof text === "string" ? text : text == null ? "" : JSON.stringify(text)
  return s.length > n ? s.slice(0, n) : s
}

// runHook(payload) -> stdout. Replaceable in tests.
function makeRunner(bin = BIN, env = process.env, args = HOOK_ARGS) {
  return (payload) => new Promise((resolve) => {
    let out = ""
    let child
    try {
      child = spawn(bin, args, { env, stdio: ["pipe", "pipe", "ignore"] })
    } catch {
      return resolve("")
    }
    const timer = setTimeout(() => { try { child.kill() } catch {} }, TIMEOUT_MS)
    child.stdout.on("data", (chunk) => { out += chunk })
    child.on("error", () => { clearTimeout(timer); resolve("") })
    child.on("close", () => { clearTimeout(timer); resolve(out) })
    child.stdin.on("error", () => {})
    child.stdin.end(JSON.stringify(payload))
  })
}

// tmux(args) -> its stdout, "" on any failure. Replaceable in tests.
function runTmux(args) {
  return new Promise((resolve) => {
    let out = ""
    let child
    try {
      child = spawn("tmux", args, { stdio: ["ignore", "pipe", "ignore"] })
    } catch {
      return resolve("")
    }
    const timer = setTimeout(() => { try { child.kill() } catch {} }, 2000)
    child.stdout.on("data", (chunk) => { out += chunk })
    child.on("error", () => { clearTimeout(timer); resolve("") })
    child.on("close", (code) => { clearTimeout(timer); resolve(code === 0 ? out : "") })
  })
}

// Rules for this process, after the user's own config: what they set for a skill or folder stays.
function applyConfig(config, home = homedir()) {
  if (typeof config.permission === "string") config.permission = { "*": config.permission }
  const permission = config.permission ??= {}
  const rules = (name, added) => {
    const own = typeof permission[name] === "string" ? { "*": permission[name] } : permission[name] ?? {}
    permission[name] = { ...own, ...Object.fromEntries(Object.entries(added).filter(([key]) => !(key in own))) }
  }
  rules("skill", Object.fromEntries(CLAUDE_ONLY_SKILLS.map((name) => [name, "deny"])))
  // The memory notes the session is pointed to lie outside its folder: no prompt for each one.
  rules("external_directory", { [`${home}/.claude/projects/*/memory/*`]: "allow" })
}

// ---------- Claude Code's own hooks, for opencode sessions ----------
// The command hooks in ~/.claude/settings.json (and the session folder's .claude/settings.json and settings.local.json)
// run for opencode sessions too, with Claude's payload, matchers, timeouts and answers, except the Tower's own
// (`agent-tower hook …`), which this plugin already feeds. Tool names are Claude's (Bash, Edit, Agent, Skill,
// mcp__<server>__<tool>; the Tower's claude_artifacts tool as the claude-artifacts call it makes), so their matchers
// keep working. transcript_path names a Claude-format JSONL the plugin writes for the session (prompts, assistant text,
// tool_use and tool_result), so hooks that read the transcript work unchanged. Answers:
//   PreToolUse   exit 2 (stderr) or permissionDecision "deny" -> the call is refused, the reason is its error
//   Stop         exit 2 or decision "block" -> the reason goes back to the session as its next prompt, once per stop:
//                the stop after it carries stop_hook_active
//   additionalContext (and a UserPromptSubmit/SessionStart hook's plain stdout) -> the session's system prompt
//   UserPromptSubmit refusal -> the model is told not to act on the prompt (opencode can't take a prompt back)
// Not expressible in opencode: PreCompact/PostCompact, TaskCreated/TaskCompleted, a PermissionRequest decision,
// updatedInput, continue:false, systemMessage (kept in the transcript only). Off: AGENT_TOWER_OPENCODE_CLAUDE_HOOKS=0.
const CLAUDE_HOOKS_ENV = "AGENT_TOWER_OPENCODE_CLAUDE_HOOKS"
const HOOK_TIMEOUT_S = 60           // Claude Code's default
const HOOK_OUTPUT_MAX = 100000
const CLAUDE_TOOL_NAMES = { ...TOOL_NAMES, shell: "Bash", task: "Agent", subagent: "Agent" }
const STOPS = new Set(["Stop", "SubagentStop"])
const TRANSCRIPT_KEEP_DAYS = 30
const NO_OUTCOME = Object.freeze({ deny: [], block: [], refuse: [], context: [], messages: [] })

// JSON with comments and trailing commas (opencode.jsonc).
function parseJsonc(text) {
  let out = ""
  for (let i = 0; i < text.length; i++) {
    const c = text[i]
    if (c === '"') {
      let j = i + 1
      while (j < text.length && text[j] !== '"') j += text[j] === "\\" ? 2 : 1
      out += text.slice(i, j + 1)
      i = j
    } else if (c === "/" && text[i + 1] === "/") {
      while (i + 1 < text.length && text[i + 1] !== "\n") i++
    } else if (c === "/" && text[i + 1] === "*") {
      const end = text.indexOf("*/", i + 2)
      i = end < 0 ? text.length : end + 1
    } else if (c === "," && /^\s*[}\]]/.test(text.slice(i + 1, i + 200).replace(/\/\/[^\n]*|\/\*[\s\S]*?\*\//g, ""))) {
      continue
    } else out += c
  }
  return JSON.parse(out)
}

const fileCache = new Map()   // path -> {mtimeMs, value}: settings are read again only when they change
function readCached(path, parse) {
  let st
  try { st = statSync(path) } catch { fileCache.delete(path); return undefined }
  const hit = fileCache.get(path)
  if (hit && hit.mtimeMs === st.mtimeMs) return hit.value
  let value
  try { value = parse(readFileSync(path, "utf8")) } catch { value = undefined }
  fileCache.set(path, { mtimeMs: st.mtimeMs, value })
  return value
}

// The MCP servers opencode knows, longest name first: `<server>_<tool>` -> mcp__<server>__<tool>.
function mcpServers(env = process.env, home = homedir()) {
  const names = new Set(MCP_SERVERS)
  const dirs = [env.OPENCODE_CONFIG_DIR, join(env.XDG_CONFIG_HOME || join(home, ".config"), "opencode")]
  for (const dir of dirs.filter(Boolean)) {
    for (const file of ["opencode.json", "opencode.jsonc", "config.json"]) {
      const mcp = readCached(join(dir, file), parseJsonc)?.mcp
      if (!mcp || typeof mcp !== "object") continue
      const servers = mcp.servers && typeof mcp.servers === "object" ? mcp.servers : mcp   // OpenCode 2 : 1.x
      for (const name of Object.keys(servers)) names.add(name)
    }
  }
  return [...names].sort((a, b) => b.length - a.length)
}

// A tool call as Claude Code would name it: {name, input}.
function claudeCall(tool, args, servers = MCP_SERVERS) {
  let input = toolInput(args)
  if (tool === "agent-tower_claude_artifacts" && input && typeof input.tool === "string") {
    const inner = input.arguments && typeof input.arguments === "object" ? input.arguments : {}
    return { name: `mcp__claude-artifacts__${input.tool}`, input: inner }
  }
  let name = CLAUDE_TOOL_NAMES[tool]
  if (!name) {
    const server = tool ? servers.find((s) => tool.startsWith(s + "_")) : undefined
    name = server ? `mcp__${server}__${tool.slice(server.length + 1)}` : tool
  }
  if (input && typeof input === "object") {
    if (name === "Skill" && input.skill == null) input = { ...input, skill: input.id ?? input.name }
    if (name === "Agent" && input.subagent_type == null && input.agent) input = { ...input, subagent_type: input.agent }
  }
  return { name, input }
}

// Claude's matcher: none, "" or "*" match all; names joined by | match exactly; anything else is a regex.
function hookMatches(matcher, value) {
  if (matcher == null || matcher === "" || matcher === "*" || value == null) return true
  if (/^[\w|-]+$/.test(matcher)) return matcher.split("|").includes(value)
  try { return new RegExp(matcher).test(value) } catch { return false }
}

const isTowerCommand = (command) => basename(String(command).trim().split(/\s+/)[0] || "") === "agent-tower"

// What the hooks said, by Claude's rules (exit 2 = stderr is the answer; exit 0 = stdout, JSON or text).
function hookOutcome(event, results) {
  const o = { deny: [], block: [], refuse: [], context: [], messages: [] }
  for (const r of results) {
    if (!r) continue
    if (r.code === 2) {
      const why = (r.stderr || "").trim() || "refused by a hook"
      if (event === "PreToolUse") o.deny.push(why)
      else if (STOPS.has(event)) o.block.push(why)
      else if (event === "UserPromptSubmit") o.refuse.push(why)
      else if (event === "PostToolUse") o.context.push(why)
      continue
    }
    if (r.code !== 0) continue
    const text = (r.stdout || "").trim()
    let j
    try { j = text ? JSON.parse(text) : undefined } catch {}
    if (!j || typeof j !== "object" || Array.isArray(j)) {
      if (text && (event === "UserPromptSubmit" || event === "SessionStart")) o.context.push(text)
      continue
    }
    const h = j.hookSpecificOutput ?? {}
    if (h.additionalContext) o.context.push(String(h.additionalContext))
    if (event === "PreToolUse") {
      if (h.permissionDecision === "deny") o.deny.push(String(h.permissionDecisionReason || j.reason || "refused by a hook"))
      else if (j.decision === "block") o.deny.push(String(j.reason || "refused by a hook"))
    } else if (j.decision === "block") {
      if (STOPS.has(event) && j.reason) o.block.push(String(j.reason))
      else if (event === "UserPromptSubmit") o.refuse.push(String(j.reason || "refused by a hook"))
      else if (event === "PostToolUse" && j.reason) o.context.push(String(j.reason))
    }
    if (j.systemMessage) o.messages.push(String(j.systemMessage))
  }
  return o
}

// list(event, cwd) -> the hooks to run; run(hook, payload) -> {code, stdout, stderr}; runSync for a closing process.
function makeClaudeHooks({ env = process.env, home = homedir() } = {}) {
  if (env[CLAUDE_HOOKS_ENV] === "0") return null
  const files = (cwd) => [...new Set([join(home, ".claude", "settings.json"),
    ...(cwd ? [join(cwd, ".claude", "settings.json"), join(cwd, ".claude", "settings.local.json")] : [])])]
  const childEnv = (payload) => ({ ...env, CLAUDE_PROJECT_DIR: payload.cwd || home, AGENT_TOWER_AGENT: "opencode" })
  const where = (payload) => { try { return payload.cwd && statSync(payload.cwd).isDirectory() ? payload.cwd : home } catch { return home } }
  return {
    transcripts: join(env.XDG_STATE_HOME || join(home, ".local", "state"), "agent-tower", "opencode-transcripts"),
    servers: () => mcpServers(env, home),
    list(event, cwd) {
      const out = []
      const seen = new Set()
      for (const file of files(cwd)) {
        const settings = readCached(file, JSON.parse)
        if (!settings || typeof settings !== "object") continue
        if (settings.disableAllHooks === true) return []
        for (const group of Array.isArray(settings.hooks?.[event]) ? settings.hooks[event] : []) {
          for (const h of Array.isArray(group?.hooks) ? group.hooks : []) {
            if (h?.type !== "command" || !h.command || isTowerCommand(h.command)) continue
            const key = `${group.matcher ?? ""}\0${h.command}`
            if (seen.has(key)) continue
            seen.add(key)
            out.push({ command: h.command, matcher: group.matcher, async: h.async === true,
              timeout: Number(h.timeout) > 0 ? Number(h.timeout) : HOOK_TIMEOUT_S })
          }
        }
      }
      return out
    },
    run: (hook, payload) => new Promise((resolve) => {
      let child
      const out = { code: null, stdout: "", stderr: "" }
      try {
        child = spawn("sh", ["-c", hook.command], { cwd: where(payload), env: childEnv(payload), stdio: ["pipe", "pipe", "pipe"] })
      } catch {
        return resolve(out)
      }
      const timer = setTimeout(() => { try { child.kill() } catch {} }, hook.timeout * 1000)
      child.stdout.on("data", (c) => { if (out.stdout.length < HOOK_OUTPUT_MAX) out.stdout += c })
      child.stderr.on("data", (c) => { if (out.stderr.length < HOOK_OUTPUT_MAX) out.stderr += c })
      child.on("error", () => { clearTimeout(timer); resolve(out) })
      child.on("close", (code, signal) => { clearTimeout(timer); out.code = signal ? null : code; resolve(out) })
      child.stdin.on("error", () => {})
      child.stdin.end(JSON.stringify(payload))
    }),
    runSync(hook, payload) {
      try {
        spawnSync("sh", ["-c", hook.command], { cwd: where(payload), env: childEnv(payload), input: JSON.stringify(payload),
          stdio: ["pipe", "ignore", "ignore"], timeout: Math.min(hook.timeout, 5) * 1000 })
      } catch {}
    },
  }
}

// Transcripts of sessions nobody touched for a month go.
function pruneTranscripts(dir, days = TRANSCRIPT_KEEP_DAYS) {
  try {
    const cutoff = Date.now() - days * 86400000
    for (const name of readdirSync(dir)) {
      const path = join(dir, name)
      if (name.endsWith(".jsonl") && statSync(path).mtimeMs < cutoff) unlinkSync(path)
    }
  } catch {}
}

// Tool calls already handled in this process: opencode can run two instances of this plugin for one folder (1.x), and
// OpenCode 2 hands every instance every tool call, so a hook must not run twice for one call.
const handledCalls = new Set()
function firstTime(key) {
  if (handledCalls.has(key)) return false
  handledCalls.add(key)
  if (handledCalls.size > 5000) handledCalls.delete(handledCalls.values().next().value)
  return true
}

function createTower({ run = makeRunner(), guard = makeRunner(BIN, process.env, GUARD_ARGS), runSync, client,
  directory, env = process.env, tmux = runTmux, shown = {}, bin = BIN, claude = null,
  closing = () => true } = {}) {
  const parents = new Map()     // session id -> parent session id (subagents)
  const titles = new Map()      // session id -> title
  const dirs = new Map()        // session id -> directory
  const started = new Set()     // root sessions the Tower has a SessionStart for
  const ended = new Set()
  const roles = new Map()       // message id -> role
  const lastText = new Map()    // session id -> latest assistant text
  const failed = new Set()      // tool call ids already reported as failures
  const context = new Map()     // session id -> {start, turn}: text for the system prompt
  let queue = Promise.resolve()
  let wantedTitle = env.AGENT_TOWER_TITLE || ""   // the tab's name, for the first session this opencode starts
  let current = ""              // the root session this TUI shows, the one a rename from the Tower is for
  let renaming = false
  let handing = false
  const busy = new Set()        // root sessions in a turn
  const asking = new Map()      // root session id -> its open permission requests, subagents' too
  const background = new Map()  // session id -> what still runs as it goes idle (opencode2_plugin.js)
  const modes = new Map()       // session id -> {agent, model} of the user's latest message, kept for handed ones
  // Claude's hooks (makeClaudeHooks)
  const calls = new Map()       // tool call id -> {name, input} as Claude names it
  const answered = new Set()    // tool call ids with a tool_result in the transcript
  const childCall = new Map()   // subagent session id -> the call that started it (its task-notification)
  const sentBack = new Set()    // root sessions a Stop hook sent back, until the next real prompt (stop_hook_active)
  const continuing = new Map()  // session id -> the prompt a Stop hook sent: no user prompt
  const pendingText = new Map() // session id -> {id, text}: the assistant's text not yet in the transcript
  let servers

  const rootOf = (sid) => {
    let id = sid
    for (let i = 0; i < 20 && parents.get(id); i++) id = parents.get(id)
    return id
  }
  // Is `sid` a subagent (at any depth) of `ancestor`?
  const within = (sid, ancestor) => {
    let id = sid
    for (let i = 0; i < 20 && parents.get(id); i++) {
      id = parents.get(id)
      if (id === ancestor) return true
    }
    return false
  }

  // Sessions another tab shows (its pane's @opencode_session, set by opencode2.py): a session can run on this server
  // without being this tab's, when this tab's agent prompts it (tools.opencode.session.prompt) or an automation of it
  // fires here. Its events then say so (opencode_elsewhere), and the Tower keeps its own pid and pane for it. A
  // session can be shown by several panes: it is this tab's whenever this pane is one of them. (The hook reads the
  // same claims live and decides by them; this flag counts only where tmux can't be asked, and keeps the plugin's
  // own view, `current` and the SessionEnd at unload, right.)
  let claims = new Map()        // session id -> the set of panes that show it
  async function refreshClaims() {
    try {
      const out = await tmux(["list-panes", "-a", "-F", `#{pane_id}\t#{${SESSION_OPTION}}`])
      const next = new Map()
      for (const line of out.split("\n")) {
        const [pane, sid] = line.split("\t")
        if (!pane || !/^ses_/.test(sid ?? "")) continue
        const id = sid.trim()
        if (!next.has(id)) next.set(id, new Set())
        next.get(id).add(pane)
      }
      if (out) claims = next
    } catch {}
  }
  const elsewhere = (sid) => {
    const panes = claims.get(rootOf(sid))
    return Boolean(panes?.size && env.TMUX_PANE && !panes.has(env.TMUX_PANE))
  }

  function payload(event, sid, fields = {}) {
    const root = rootOf(sid)
    const p = { hook_event_name: event, session_id: root, ...fields }
    if (elsewhere(sid)) p.opencode_elsewhere = true
    const cwd = dirs.get(sid) ?? dirs.get(root) ?? directory
    if (cwd) p.cwd = cwd
    const title = titles.get(root)
    if (title && !DEFAULT_TITLE.test(title)) p.session_title = title
    if (root !== sid) p.agent_id = sid
    return p
  }

  function keepContext(sid, slot, stdout) {
    try {
      const text = JSON.parse(stdout)?.hookSpecificOutput?.additionalContext
      if (text) context.set(sid, { ...context.get(sid), [slot]: text })
    } catch {}
  }

  // Send in order; resolve with the hook's stdout.
  function send(event, sid, fields, slot) {
    const p = payload(event, sid, fields)
    const done = queue.then(() => run(p)).catch(() => "")
    queue = done.then(() => {}, () => {})
    if (slot) done.then((out) => keepContext(sid, slot, out))
    if (event === "Notification") hooksLater(event, sid, fields, fields.notification_type)
    return done
  }

  function ensureStarted(sid, fields = {}) {
    const root = rootOf(sid)
    if (started.has(root)) return
    started.add(root)
    ended.delete(root)
    send("SessionStart", root, { source: "resume", ...fields }, "start")
    hooksLater("SessionStart", root, { source: "resume" }, "resume", "hooks_start")
  }

  // ----- Claude's hooks (makeClaudeHooks) -----
  const transcriptPath = (sid) => join(claude.transcripts, `${String(sid).replace(/[^A-Za-z0-9_.-]/g, "_")}.jsonl`)

  // One Claude-format line in the root session's transcript (a subagent's own calls stay out, as in Claude's).
  function record(sid, entry) {
    if (!claude || !sid || parents.get(sid)) return
    try {
      mkdirSync(claude.transcripts, { recursive: true })
      appendFileSync(transcriptPath(sid), JSON.stringify({ ...entry, sessionId: sid, cwd: dirs.get(sid) ?? directory,
        timestamp: new Date().toISOString(), entrypoint: "cli" }) + "\n")
    } catch {}
  }

  function flushText(sid) {
    const pending = pendingText.get(sid)
    if (!pending) return
    pendingText.delete(sid)
    record(sid, { type: "assistant", message: { role: "assistant", content: [{ type: "text", text: pending.text }] } })
  }

  function noteText(sid, id, text) {
    if (!claude || parents.get(sid)) return
    const pending = pendingText.get(sid)
    if (pending && pending.id !== id) flushText(sid)
    pendingText.set(sid, { id, text })
  }

  function recordUse(sid, callID, c) {
    calls.set(callID, c)
    flushText(sid)
    record(sid, { type: "assistant", message: { role: "assistant", content: [{ type: "tool_use", id: callID, name: c.name,
      input: c.input ?? {} }] } })
  }

  function recordResult(sid, callID, content, isError = false) {
    if (!callID || answered.has(callID)) return
    answered.add(callID)
    record(sid, { type: "user", message: { role: "user", content: [{ type: "tool_result", tool_use_id: callID,
      content: clip(content, 4000), ...(isError ? { is_error: true } : {}) }] } })
  }

  function setContext(sid, slot, texts) {
    const text = texts.join("\n\n")
    const ctx = { ...context.get(sid) }
    if (text) ctx[slot] = text
    else delete ctx[slot]
    context.set(sid, ctx)
  }

  // Run the hooks for one event; resolves with what they said (hookOutcome). `match`: the value their matcher sees.
  async function runHooks(event, sid, fields = {}, match) {
    if (!claude || !sid) return NO_OUTCOME
    try {
      const p = { ...payload(event, sid, fields), transcript_path: transcriptPath(rootOf(sid)), permission_mode: "default" }
      const hooks = claude.list(event, p.cwd).filter((h) => hookMatches(h.matcher, match))
      if (!hooks.length) return NO_OUTCOME
      const waits = []
      for (const h of hooks) {
        const done = Promise.resolve(claude.run(h, p)).catch(() => null)
        if (!h.async) waits.push(done)
      }
      return hookOutcome(event, await Promise.all(waits))
    } catch {
      return NO_OUTCOME
    }
  }

  // Not waited for; context (if any) goes into `slot`.
  function hooksLater(event, sid, fields, match, slot) {
    if (!claude) return
    runHooks(event, sid, fields, match).then((o) => { if (slot && o.context.length) setContext(sid, slot, o.context) }, () => {})
  }

  // The session went idle: Stop (or SubagentStop) hooks; a block sends the reason back as the next prompt, once.
  async function stopHooks(event, sid, fields) {
    const root = !parents.get(sid)
    const again = sentBack.has(sid)
    const o = await runHooks(event, sid, { ...fields, stop_hook_active: again })
    for (const m of o.messages) record(sid, { type: "system", subtype: "hook_message", content: m })
    if (!o.block.length || again || !client?.session?.promptAsync) return
    const text = `Stop hook feedback:\n${o.block.join("\n\n")}`
    sentBack.add(sid)
    if (root) continuing.set(sid, text)
    try {
      await client.session.promptAsync({ path: { id: sid }, body: { ...modes.get(rootOf(sid)), parts: [{ type: "text", text }] } })
    } catch {}
  }

  function remember(info) {
    if (!info?.id) return
    if (info.parentID) parents.set(info.id, info.parentID)
    if (info.title) titles.set(info.id, info.title)
    if (info.directory) dirs.set(info.id, info.directory)
  }

  // The name the Tower left on this pane (TITLE_OPTION), if any: title the current session with it.
  async function takeTitle() {
    const pane = env.TMUX_PANE
    if (renaming || !pane || !current) return
    renaming = true
    try {
      const title = (await tmux(["show-options", "-pqv", "-t", pane, TITLE_OPTION])).trim()
      if (!title) return
      await tmux(["set-option", "-pu", "-t", pane, TITLE_OPTION])
      titles.set(current, title)
      await client?.session?.update?.({ path: { id: current }, body: { title } })
    } catch {
    } finally {
      renaming = false
    }
  }

  // The message the Tower left on this pane (MESSAGE_OPTION), if any: send it to its session once that is idle.
  async function takeMessage() {
    const pane = env.TMUX_PANE
    if (handing || !pane) return
    handing = true
    try {
      const left = JSON.parse((await tmux(["show-options", "-pqv", "-t", pane, MESSAGE_OPTION])).trim() || "{}")
      const sid = left.session || current
      if (!left.text || !sid || !started.has(sid) || busy.has(sid)) return
      const mark = (state) => tmux(["set-option", "-p", "-t", pane, MESSAGE_OPTION, JSON.stringify({ id: left.id, state })])
      await mark("taken")
      let ok = false
      try {
        const answer = await client.session.promptAsync({ path: { id: sid },
          body: { ...modes.get(sid), parts: [{ type: "text", text: left.text }] } })
        ok = !answer?.error
      } catch {}
      await mark(ok ? "sent" : "failed")
    } catch {
    } finally {
      handing = false
    }
  }

  // A session this opencode was started on, known before its first prompt (opencode2_plugin.js).
  function resume(info) {
    remember(info)
    current = info.id
    Object.assign(shown, { sid: current, directory: info.directory ?? directory })
    const model = info.model ? [info.model.providerID, info.model.id].filter(Boolean).join("/") : undefined
    ensureStarted(info.id, model ? { model } : {})
  }

  async function nameSession(info) {
    if (!wantedTitle || info.parentID) return
    const title = wantedTitle
    wantedTitle = ""
    titles.set(info.id, title)
    try {
      await client?.session?.update?.({ path: { id: info.id }, body: { title } })
    } catch {}
  }

  async function onEvent(event) {
    const props = event?.properties ?? {}
    const sid = props.sessionID ?? props.info?.sessionID
    switch (event?.type) {
      case "session.created": {
        const info = props.info ?? {}
        remember(info)
        if (info.parentID) {
          send("SubagentStart", info.id, { agent_type: info.agent ?? "subagent" }, "start")
          hooksLater("SubagentStart", info.id, { agent_type: info.agent ?? "subagent" }, info.agent ?? "subagent")
        } else if (!started.has(info.id)) {
          current = info.id
          Object.assign(shown, { sid: current, directory: info.directory ?? directory })
          started.add(info.id)
          ended.delete(info.id)
          const model = info.model ? [info.model.providerID, info.model.id].filter(Boolean).join("/") : undefined
          await nameSession(info)
          send("SessionStart", info.id, { source: "startup", ...(model ? { model } : {}) }, "start")
          hooksLater("SessionStart", info.id, { source: "startup", ...(model ? { model } : {}) }, "startup", "hooks_start")
        }
        return
      }
      case "session.updated":
        remember(props.info)
        return
      case "message.updated":
        if (props.info?.id) roles.set(props.info.id, props.info.role)
        return
      case "message.part.updated": {
        const part = props.part ?? {}
        const psid = part.sessionID ?? sid
        if (part.type === "text" && roles.get(part.messageID) === "assistant" && part.text) {
          lastText.set(psid, part.text)
          noteText(psid, part.id ?? part.messageID, part.text)
        } else if (part.type === "tool" && part.state?.status === "error" && part.callID && !failed.has(part.callID)) {
          failed.add(part.callID)
          send("PostToolUseFailure", psid, {
            tool_name: toolName(part.tool), tool_input: toolInput(part.state.input), tool_use_id: part.callID,
            error: clip(part.state.error, 1000),
          })
          if (claude && firstTime(`fail:${part.callID}`)) {
            let c = calls.get(part.callID)
            if (!c) {   // refused before it ran (a permission prompt answered no)
              c = claudeCall(part.tool, part.state.input, servers ??= claude.servers())
              recordUse(psid, part.callID, c)
            }
            recordResult(psid, part.callID, part.state.error, true)
            calls.delete(part.callID)
            hooksLater("PostToolUseFailure", psid, { tool_name: c.name, tool_input: c.input, tool_use_id: part.callID,
              error: clip(part.state.error, 1000) }, c.name)
          }
        }
        return
      }
      case "permission.asked": {
        const meta = props.metadata ?? {}
        const input = toolInput(meta)
        if (!input.command && !input.file_path && props.patterns?.length) input.description = props.patterns.join(" ")
        send("PermissionRequest", sid, { tool_name: toolName(props.permission), tool_input: input })
        if (claude) {
          const c = claudeCall(props.permission, meta, servers ??= claude.servers())
          hooksLater("PermissionRequest", sid, { tool_name: c.name, tool_input: input }, c.name)
        }
        if (sid) asking.set(rootOf(sid), (asking.get(rootOf(sid)) ?? new Set()).add(props.id))
        if (sid && parents.get(sid)) {
          // The subagent's events belong to the subagent, but its prompt blocks the whole TUI: tell the session.
          const what = input.command ?? input.file_path ?? input.description ?? props.permission ?? "a tool"
          send("Notification", rootOf(sid), { notification_type: "subagent_permission",
                                              message: clip(`${toolName(props.permission)}: ${what}`, 500) })
        }
        return
      }
      case "permission.replied":
        // Answered: the tab stops waiting now, not when the command it allowed is done. Another one may still be open.
        if (sid) {
          const left = asking.get(rootOf(sid))
          left?.delete(props.requestID)
          if (!left?.size) send("Notification", rootOf(sid), { notification_type: "permission_answered", message: props.reply ?? "" })
        }
        return
      case "question.asked": {
        const q = props.questions?.[0] ?? {}
        send("Notification", sid, { notification_type: "elicitation_dialog",
                                    message: clip(q.question ?? q.header ?? "a question", 500) })
        return
      }
      case "question.replied":
      case "question.rejected":
        // Answered (or dismissed) in the TUI or the page: the tab stops waiting now, not at the next prompt.
        if (sid) send("Notification", rootOf(sid), { notification_type: "question_answered",
                                                     message: event.type === "question.rejected" ? "rejected" : "replied" })
        return
      case "session.idle": {
        if (!sid) return
        busy.delete(sid)
        if (!parents.get(sid)) asking.delete(sid)
        const last = clip(lastText.get(sid), 1500)
        if (parents.get(sid)) {
          // A subagent that ends its turn while its shell runs on is not done: the shell wakes it (store.py keeps it)
          const running = background.get(sid)
          send("SubagentStop", sid, { last_assistant_message: last, ...(running?.length ? { background_tasks: running } : {}) })
          if (claude) {
            const call = childCall.get(sid)   // the subagent handed back: its call no longer runs in the background
            if (call) record(rootOf(sid), { type: "system", subtype: "task-notification",
              content: `<task-notification><task-id>${call}</task-id><status>completed</status></task-notification>` })
            stopHooks("SubagentStop", sid, { last_assistant_message: last }).catch(() => {})
          }
        } else if (started.has(sid)) {
          const running = background.get(sid)
          send("Stop", sid, { last_assistant_message: last, ...(running?.length ? { background_tasks: running } : {}) })
          if (claude) {
            flushText(sid)
            stopHooks("Stop", sid, { last_assistant_message: last }).catch(() => {})
          }
        }
        return
      }
      case "session.error":
        busy.delete(sid)
        if (sid && !parents.get(sid)) asking.delete(sid)
        if (sid && !parents.get(sid) && props.error?.name === "MessageAbortedError") send("Interrupt", sid, {})
        return
      case "session.deleted": {
        const id = props.info?.id ?? sid
        if (id && !parents.get(id) && started.has(id) && !ended.has(id)) {
          ended.add(id)
          started.delete(id)
          send("SessionEnd", id, { reason: "deleted" })
          hooksLater("SessionEnd", id, { reason: "other" })
        }
        return
      }
    }
  }

  return {
    rootOf,
    within,
    context,
    refreshClaims,
    takeTitle,
    takeMessage,
    resume,
    background,
    flush: () => queue,
    event: async ({ event }) => { try { await onEvent(event) } catch {} },
    "chat.message": async (input, output) => {
      try {
        const sid = input?.sessionID
        if (!sid || parents.get(sid) || output?.message?.role === "assistant") return
        if (!elsewhere(sid)) {   // another tab's session, prompted from here, does not become this tab's
          current = sid
          Object.assign(shown, { sid, directory: dirs.get(sid) ?? directory })
        }
        busy.add(sid)
        const { agent, model, variant } = output?.message ?? {}
        modes.set(sid, { ...(agent ? { agent } : {}), ...(model ? { model } : {}), ...(variant ? { variant } : {}) })
        ensureStarted(sid)
        const prompt = (output?.parts ?? []).filter((p) => p.type === "text" && !p.synthetic)
          .map((p) => p.text).join("\n")
        // Waited for, so this turn's reminder from the Tower is in the system prompt of its first model call.
        const tower = send("UserPromptSubmit", sid, { prompt }, "turn")
        if (claude && continuing.get(sid) === prompt) {
          // A Stop hook's feedback, sent by stopHooks: Claude shows it to the model without a UserPromptSubmit.
          continuing.delete(sid)
          flushText(sid)
          record(sid, { type: "user", isMeta: true, message: { role: "user", content: prompt } })
        } else if (claude) {
          sentBack.delete(sid)
          continuing.delete(sid)
          flushText(sid)
          record(sid, { type: "user", message: { role: "user", content: prompt } })
          const o = await runHooks("UserPromptSubmit", sid, { prompt })
          const said = [...o.context, ...o.refuse.map((why) => "A UserPromptSubmit hook refused the user's latest prompt: "
            + `${why}\nDo not act on that prompt; tell the user it was refused and why.`)]
          setContext(sid, "hooks_turn", said)
          setContext(sid, "hooks_tool", [])
        }
        await tower
      } catch {}
    },
    config: async (config) => { try { applyConfig(config) } catch {} },
    "tool.execute.before": async (input, output) => {
      let refused
      try {
        if (!input?.sessionID) return
        if (!parents.get(input.sessionID)) ensureStarted(input.sessionID)
        const pre = send("PreToolUse", input.sessionID, {
          tool_name: toolName(input.tool), tool_input: toolInput(output?.args), tool_use_id: input.callID,
        })
        // The Tower's MCP server finds its caller by this PreToolUse (store.find_running_call): it must be in first.
        if (toolName(input.tool)?.startsWith("mcp__agent-tower__")) await pre
        if (GUARDED.includes(toolName(input.tool))) {
          await queue   // the guard reads the session's latest page list from the Tower
          const answer = JSON.parse((await guard(payload("PreToolUse", input.sessionID, {
            tool_name: toolName(input.tool), tool_input: toolInput(output?.args) }))) || "{}").hookSpecificOutput
          if (answer?.permissionDecision === "deny") refused = answer.permissionDecisionReason
        }
      } catch {}
      try {
        const sid = input?.sessionID
        if (!refused && claude && sid && input.callID && firstTime(`pre:${input.callID}`)) {
          const c = claudeCall(input.tool, output?.args, servers ??= claude.servers())
          recordUse(sid, input.callID, c)
          const o = await runHooks("PreToolUse", sid, { tool_name: c.name, tool_input: c.input, tool_use_id: input.callID }, c.name)
          if (o.context.length) setContext(sid, "hooks_tool", o.context)
          if (o.deny.length) {
            refused = o.deny.join("\n")
            recordResult(sid, input.callID, refused, true)
            calls.delete(input.callID)
          }
        }
      } catch {}
      if (refused) throw new Error(refused)   // opencode hands this to the model as the call's error
    },
    "tool.execute.after": async (input, output) => {
      try {
        if (!input?.sessionID) return
        send("PostToolUse", input.sessionID, {
          tool_name: toolName(input.tool), tool_input: toolInput(input.args), tool_use_id: input.callID,
          // Chrome's answers end with the page list the guard needs
          tool_response: clip(output?.output, toolName(input.tool).startsWith("mcp__chrome-devtools__") ? 20000 : 2000),
        })
      } catch {}
      try {
        const sid = input?.sessionID
        if (!claude || !sid || !input.callID || !firstTime(`post:${input.callID}`)) return
        const c = calls.get(input.callID) ?? claudeCall(input.tool, input.args, servers ??= claude.servers())
        calls.delete(input.callID)
        const text = typeof output?.output === "string" ? output.output : clip(output?.output, HOOK_OUTPUT_MAX)
        if (c.name === "Agent") {   // which subagent session the call started (or sent a follow-up to)
          const child = c.input?.sessionID ?? /sessionID:\s*(ses_\w+)/.exec(text)?.[1] ?? /\b(ses_[A-Za-z0-9]+)/.exec(text)?.[1]
          if (child) childCall.set(child, input.callID)
        }
        recordResult(sid, input.callID, text)
        const o = await runHooks("PostToolUse", sid, { tool_name: c.name, tool_input: c.input, tool_use_id: input.callID,
          tool_response: clip(text, 20000) }, c.name)
        if (o.context.length) setContext(sid, "hooks_tool", o.context)
      } catch {}
    },
    "experimental.chat.system.transform": async (input, output) => {
      try {
        const ctx = input?.sessionID ? context.get(input.sessionID) : undefined
        if (!ctx || !Array.isArray(output?.system)) return
        for (const text of [ctx.start, ctx.turn, ctx.hooks_start, ctx.hooks_turn, ctx.hooks_tool]) if (text) output.system.push(text)
      } catch {}
    },
    // The plugin is unloaded: opencode exits, or (OpenCode 2) its server unloads an instance idle for about an hour
    // while the tab runs on. Which one, the plugin can't tell, so it says "unloaded" and the Tower keeps the session
    // (and its pane) until its process is gone (store.py). Synchronous, since the process may be gone after this.
    dispose: async () => {
      for (const id of started) {
        if (ended.has(id) || elsewhere(id)) continue   // another tab's session ends with that tab
        ended.add(id)
        try { (runSync ?? ((p) => defaultRunSync(bin, env, p)))(payload("SessionEnd", id, { reason: "unloaded" })) } catch {}
        // Claude's SessionEnd hooks mean "the tab was closed": not for an OpenCode 2 instance unloaded while idle.
        if (!claude || !closing()) continue
        try {
          const p = { ...payload("SessionEnd", id, { reason: "prompt_input_exit" }), transcript_path: transcriptPath(id),
            permission_mode: "default" }
          for (const h of claude.list("SessionEnd", p.cwd)) claude.runSync(h, p)
        } catch {}
      }
    },
  }
}

function defaultRunSync(bin, env, p) {
  spawnSync(bin, HOOK_ARGS, { env, input: JSON.stringify(p), stdio: ["pipe", "ignore", "ignore"], timeout: 3000 })
}

// The web UI's address for a session, or for a new one in the folder: /<folder in base64url>/session/<id>.
function pagePath(directory, sid) {
  return `/${Buffer.from(directory || "/").toString("base64url")}/session${sid ? `/${sid}` : ""}`
}

// opencode's web page beside its TUI. `agent-tower opencode` names the module in AGENT_TOWER_OPENCODE_WEB; it is taken
// out of the environment, so an opencode that this one's shell tool starts does not claim the tab.
async function startPage({ serverUrl, shown, env = process.env, tmux = runTmux }) {
  const module = env.AGENT_TOWER_OPENCODE_WEB
  shown.sid ||= env.AGENT_TOWER_OPENCODE_SESSION ?? ""   // resumed: known here before its first prompt
  delete env.AGENT_TOWER_OPENCODE_WEB
  delete env.AGENT_TOWER_OPENCODE_SESSION
  const first = env.AGENT_TOWER_OPENCODE_VIEW === "web" ? "page" : "1"   // the new-tab form's Web | Terminal
  delete env.AGENT_TOWER_OPENCODE_VIEW
  const pane = env.TMUX_PANE
  if (!module || !pane || !env.OPENCODE_SERVER_PASSWORD || !serverUrl) return null
  try {
    const [web, beside] = (await tmux(["display", "-p", "-t", pane, `#{${WEB_OPTION}}\t#{${WEB_BESIDE_OPTION}}`]))
      .replace(/\n$/, "").split("\t")
    if (web && !beside) return null   // the tab shows another program's page
    const { startWeb } = await import(module)
    const page = await startWeb({ target: String(serverUrl), username: env.OPENCODE_SERVER_USERNAME || undefined,
      password: env.OPENCODE_SERVER_PASSWORD, start: () => pagePath(shown.directory, shown.sid) })
    const mark = () => tmux(["set-option", "-w", "-t", pane, WEB_BESIDE_OPTION, first, ";",
      "set-option", "-w", "-t", pane, WEB_OPTION, page.path])
    await mark()
    return { ...page, mark }
  } catch {
    return null   // the terminal works without it
  }
}

// opencode makes an instance of its plugins per folder it serves, sometimes two for one, all in one process: they share
// the page, and which session the tab is on (the last one a prompt went to).
const shown = { sid: "", directory: "" }
let instances = 0
let page = null

// opencode calls every exported function as a plugin, so this is the only export; tests reach the rest through it.
export const AgentTower = async (input) => {
  const claude = makeClaudeHooks()
  if (claude && !instances) pruneTranscripts(claude.transcripts)
  const { context, rootOf, within, refreshClaims, flush, takeTitle, takeMessage, resume, background, ...hooks } = createTower({ client: input?.client,
    directory: input?.directory, shown, claude })
  shown.directory ||= input?.directory ?? ""
  if (!page) page = startPage({ serverUrl: input?.serverUrl, shown })
  else if (!instances) page.then((p) => p?.mark())   // all were disposed (a config reload), and one is back
  instances++
  const { dispose } = hooks
  hooks.dispose = async () => {
    await dispose()
    if (--instances || !(await page)) return
    const pane = process.env.TMUX_PANE
    spawnSync("tmux", ["set-option", "-wqu", "-t", pane, WEB_OPTION, ";", "set-option", "-wqu", "-t", pane,
      WEB_BESIDE_OPTION], { stdio: "ignore", timeout: 2000 })
  }
  if (process.env.TMUX_PANE) {
    // A message left for an opencode that ran here before is not for this one.
    runTmux(["set-option", "-pqu", "-t", process.env.TMUX_PANE, MESSAGE_OPTION, ";",
      "set-option", "-p", "-t", process.env.TMUX_PANE, TAKES_OPTION, "1"])
    setInterval(() => { takeTitle(); takeMessage() }, TITLE_POLL_MS).unref?.()
  }
  return hooks
}
AgentTower.internals = { createTower, makeRunner, runTmux, toolName, toolInput, applyConfig, pagePath, startPage,
  makeClaudeHooks, claudeCall, hookMatches, hookOutcome, parseJsonc, mcpServers, pruneTranscripts }
