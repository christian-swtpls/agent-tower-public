#!/usr/bin/env node
// The Tower's remote MCP (src/agent_tower/mcp_remote.py) for a client that starts only local servers, as Claude
// Desktop does with an MCP Bundle (Tower control → MCP → "Add to Claude Desktop"). No dependencies: every JSON-RPC line
// on stdin is POSTed to TOWER_URL with the token, and the answer goes to stdout as one line. The server is stateless
// and answers with JSON, so there is no session to keep. Requests run side by side (wait_for_reply can take minutes);
// JSON-RPC ids pair the answers with them.
'use strict'
const readline = require('readline')

const url = process.env.TOWER_URL
const token = process.env.TOWER_TOKEN
const TIMEOUT_MS = 930000   // above the longest wait the tower allows (mcp_remote.WAIT_LIMIT_RANGE, 900 s)

const out = message => process.stdout.write(JSON.stringify(message) + '\n')
const fail = (id, text) => id !== undefined && id !== null && out({ jsonrpc: '2.0', id, error: { code: -32000, message: text } })

// An answer as JSON, or the data lines of an event stream (a server that answers that way after all).
function answers(type, body) {
  if (!body.trim()) return []
  if (type.includes('text/event-stream')) {
    return body.split(/\r?\n\r?\n/).map(event => event.split(/\r?\n/).filter(l => l.startsWith('data:'))
      .map(l => l.slice(5).trim()).join('\n')).filter(Boolean).map(data => JSON.parse(data))
  }
  const parsed = JSON.parse(body)
  return Array.isArray(parsed) ? parsed : [parsed]
}

async function forward(line) {
  let request
  try {
    request = JSON.parse(line)
  } catch {
    return
  }
  const id = Array.isArray(request) ? undefined : request.id
  try {
    const response = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json, text/event-stream',
        Authorization: `Bearer ${token}`, 'X-Tower-Client': process.env.TOWER_CLIENT || 'Claude Desktop' },
      body: line,
      signal: AbortSignal.timeout(TIMEOUT_MS),
    })
    const body = await response.text()
    if (!response.ok) {
      let why = body
      try { why = JSON.parse(body).error || body } catch {}
      return fail(id, `The tower answered ${response.status}: ${String(why).slice(0, 300)}`)
    }
    for (const message of answers(response.headers.get('content-type') || '', body)) out(message)
  } catch (error) {
    fail(id, `The tower can't be reached at ${url}: ${error.message || error}. Is this computer on its network?`)
  }
}

if (!url || !token) {
  process.stderr.write('mcp_bridge.js: TOWER_URL and TOWER_TOKEN are required\n')
  process.exit(2)
}
readline.createInterface({ input: process.stdin }).on('line', line => { if (line.trim()) forward(line) })
