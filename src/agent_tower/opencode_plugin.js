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

import { spawn, spawnSync } from "node:child_process"
import { homedir } from "node:os"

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

function createTower({ run = makeRunner(), guard = makeRunner(BIN, process.env, GUARD_ARGS), runSync, client,
  directory, env = process.env, tmux = runTmux, shown = {}, bin = BIN } = {}) {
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

  const rootOf = (sid) => {
    let id = sid
    for (let i = 0; i < 20 && parents.get(id); i++) id = parents.get(id)
    return id
  }

  function payload(event, sid, fields = {}) {
    const root = rootOf(sid)
    const p = { hook_event_name: event, session_id: root, ...fields }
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
    return done
  }

  function ensureStarted(sid, fields = {}) {
    const root = rootOf(sid)
    if (started.has(root)) return
    started.add(root)
    ended.delete(root)
    send("SessionStart", root, { source: "resume", ...fields }, "start")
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
        } else if (!started.has(info.id)) {
          current = info.id
          Object.assign(shown, { sid: current, directory: info.directory ?? directory })
          started.add(info.id)
          ended.delete(info.id)
          const model = info.model ? [info.model.providerID, info.model.id].filter(Boolean).join("/") : undefined
          await nameSession(info)
          send("SessionStart", info.id, { source: "startup", ...(model ? { model } : {}) }, "start")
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
        } else if (part.type === "tool" && part.state?.status === "error" && part.callID && !failed.has(part.callID)) {
          failed.add(part.callID)
          send("PostToolUseFailure", psid, {
            tool_name: toolName(part.tool), tool_input: toolInput(part.state.input), tool_use_id: part.callID,
            error: clip(part.state.error, 1000),
          })
        }
        return
      }
      case "permission.asked": {
        const meta = props.metadata ?? {}
        const input = toolInput(meta)
        if (!input.command && !input.file_path && props.patterns?.length) input.description = props.patterns.join(" ")
        send("PermissionRequest", sid, { tool_name: toolName(props.permission), tool_input: input })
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
        if (parents.get(sid)) send("SubagentStop", sid, { last_assistant_message: last })
        else if (started.has(sid)) {
          const running = background.get(sid)
          send("Stop", sid, { last_assistant_message: last, ...(running?.length ? { background_tasks: running } : {}) })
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
        }
        return
      }
    }
  }

  return {
    rootOf,
    context,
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
        current = sid
        Object.assign(shown, { sid, directory: dirs.get(sid) ?? directory })
        busy.add(sid)
        const { agent, model, variant } = output?.message ?? {}
        modes.set(sid, { ...(agent ? { agent } : {}), ...(model ? { model } : {}), ...(variant ? { variant } : {}) })
        ensureStarted(sid)
        const prompt = (output?.parts ?? []).filter((p) => p.type === "text" && !p.synthetic)
          .map((p) => p.text).join("\n")
        // Waited for, so this turn's reminder from the Tower is in the system prompt of its first model call.
        await send("UserPromptSubmit", sid, { prompt }, "turn")
      } catch {}
    },
    config: async (config) => { try { applyConfig(config) } catch {} },
    "tool.execute.before": async (input, output) => {
      let refused
      try {
        if (!input?.sessionID) return
        if (!parents.get(input.sessionID)) ensureStarted(input.sessionID)
        send("PreToolUse", input.sessionID, {
          tool_name: toolName(input.tool), tool_input: toolInput(output?.args), tool_use_id: input.callID,
        })
        if (GUARDED.includes(toolName(input.tool))) {
          await queue   // the guard reads the session's latest page list from the Tower
          const answer = JSON.parse((await guard(payload("PreToolUse", input.sessionID, {
            tool_name: toolName(input.tool), tool_input: toolInput(output?.args) }))) || "{}").hookSpecificOutput
          if (answer?.permissionDecision === "deny") refused = answer.permissionDecisionReason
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
    },
    "experimental.chat.system.transform": async (input, output) => {
      try {
        const ctx = input?.sessionID ? context.get(input.sessionID) : undefined
        if (!ctx || !Array.isArray(output?.system)) return
        for (const text of [ctx.start, ctx.turn]) if (text) output.system.push(text)
      } catch {}
    },
    // The plugin is unloaded: opencode exits, or (OpenCode 2) its server unloads an instance idle for about an hour
    // while the tab runs on. Which one, the plugin can't tell, so it says "unloaded" and the Tower keeps the session
    // (and its pane) until its process is gone (store.py). Synchronous, since the process may be gone after this.
    dispose: async () => {
      for (const id of started) {
        if (ended.has(id)) continue
        ended.add(id)
        try { (runSync ?? ((p) => defaultRunSync(bin, env, p)))(payload("SessionEnd", id, { reason: "unloaded" })) } catch {}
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
  const { context, rootOf, flush, takeTitle, takeMessage, resume, background, ...hooks } = createTower({ client: input?.client,
    directory: input?.directory, shown })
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
AgentTower.internals = { createTower, makeRunner, runTmux, toolName, toolInput, applyConfig, pagePath, startPage }
