// Still code-run runner (#1380): thin glue around the pinned sandbox-runtime.
//
// The Still host process owns every decision. This file only starts the
// sandbox, asks the host about each outbound HTTP request and reports what
// ran. Protocol (one JSON object per line):
//   host -> runner, first line: {workdir, argv, allowedDomains, deniedResolvedAddresses, denyRead,
//                                allowRead, allowWrite, denyWrite, env, masked: [{name, value, injectHosts}],
//                                timeoutMs, outputBytes}
//     allowWrite (#1833): directories writable besides the workdir (an entrusted line's workspace).
//     pinned (#1833): [[path, dev, inode]] of each granted workspace directory, checked again before the start.
//     lockedRoots (#1833, macOS): writable directories whose own inode keeps its attributes, flags, mode and ACL.
//     deniedResolvedAddresses (#209): ranges an allowed name may not resolve to, besides
//     sandbox-runtime's own loopback, link-local, metadata and local-interface set.
//   runner -> host: {type: "request", id, method, host, port, path, query, bodyBytes, bodyDigest, bodyText, headers}
//     port (#209): the effective port (url.host omits a default one), so a declared port is checked exactly.
//     bodyText (#1456): a non-GET body as UTF-8 text with each masked value's sentinel replaced by
//     {{NAME}}, so the host can show the owner the exact request and bind an approval to it across runs;
//     null when the body is not text or longer than BODY_TEXT_BYTES.
//     headers (#1489): [[name, value]] with the same {{NAME}} replacement, bounded; the host reads them
//     only in a function library's parameter-flow check, where an argument may travel in a header.
//   host -> runner: {id, allow, reason, token}
//     token (#2034), only on an allowed sign-in: {answer} is returned to the code and nothing is sent;
//     {keep: true, fallback} sends it, reports the response, and returns fallback if the service refuses for now.
//   runner -> host: {type: "token", id, status, body, fallback} for a sign-in that was sent
//   runner -> host, last line: {type: "result", exit, signal, timedOut, stdout, stderr, truncated}
//                              or {type: "error", message}
import { SandboxManager } from '@anthropic-ai/sandbox-runtime'
import { AsyncLocalStorage } from 'node:async_hooks'
import { spawn } from 'node:child_process'
import { createHash } from 'node:crypto'
import { subscribe } from 'node:diagnostics_channel'
import { lstatSync, realpathSync } from 'node:fs'
import { createInterface } from 'node:readline'
import { brotliDecompressSync, gunzipSync, inflateSync } from 'node:zlib'

const send = message => process.stdout.write(JSON.stringify(message) + '\n')
const lines = createInterface({ input: process.stdin })
const pending = new Map()
let config = null
let nextId = 1
let child = null
// #1456: sentinel -> {{NAME}} of each masked value, filled once the sandbox registered them.
let sentinels = []
const BODY_TEXT_BYTES = 16 * 1024
const HEADER_COUNT = 64
const HEADER_CHARS = 2048

// sandbox-runtime's temporary folders (its certificate authority with its key, the trust bundle) go only in
// reset(); a run that ends any way must get there before this process does (#2138).
let resetting = null
const resetOnce = () => (resetting ??= SandboxManager.reset().catch(() => {}))

// The host stops a run with SIGTERM: take the sandboxed process group down, clean up, then leave.
process.on('SIGTERM', () => {
  if (child) { try { process.kill(-child.pid, 'SIGKILL') } catch {} }
  resetOnce().finally(() => process.exit(143))
})

// #2034: sandbox-runtime's filter can only allow or deny.  Node announces each request its proxy receives with the
// response that will answer it, in the async context the filter then runs in; with neither, sign-ins are just sent.
const answering = new AsyncLocalStorage()
subscribe('http.server.request.start', ({ response }) => { answering.enterWith(response) })
const TOKEN_BYTES = 64 * 1024
const DECODERS = { gzip: gunzipSync, 'x-gzip': gunzipSync, br: brotliDecompressSync, deflate: inflateSync }

function reply (response, body) {
  response.writeHead(200, { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(body) })
  response.end(body)
}

// Watch one sign-in's response on its way to the code: report it, or replace a refusal with the held token.
function watchToken (response, id, fallback) {
  const { writeHead, write, end } = response
  const restore = () => Object.assign(response, { writeHead, write, end })
  const chunks = []
  let size = 0
  let status = 0
  let encoding = ''
  const take = chunk => {
    if (chunk === undefined || chunk === null || typeof chunk === 'function') return
    size += chunk.length
    if (size <= TOKEN_BYTES) chunks.push(Buffer.from(chunk))
  }
  response.writeHead = (code, ...rest) => {
    status = code
    if (fallback && (code === 403 || code === 429 || code >= 500)) {
      restore()
      reply(response, fallback)
      send({ type: 'token', id, status, fallback: true })
      // What the service said is dropped: the code has its answer.
      response.write = () => true
      response.end = () => response
      return response
    }
    const headers = rest.find(item => item && typeof item === 'object') || {}
    encoding = String(headers['content-encoding'] || '').toLowerCase()
    return writeHead.call(response, code, ...rest)
  }
  response.write = (chunk, ...rest) => { take(chunk); return write.call(response, chunk, ...rest) }
  response.end = (chunk, ...rest) => {
    take(chunk)
    let body = null
    try {
      if (size <= TOKEN_BYTES) {
        const decode = DECODERS[encoding]
        const raw = Buffer.concat(chunks)
        body = (decode ? decode(raw, { maxOutputLength: TOKEN_BYTES }) : raw).toString('utf8')
      }
    } catch {}
    send({ type: 'token', id, status, body })
    return end.call(response, chunk, ...rest)
  }
}

const quote = value => "'" + String(value).replace(/'/g, "'\\''") + "'"

function ask (summary) {
  const id = nextId++
  return new Promise(resolve => {
    pending.set(id, decision => resolve({ ...decision, id }))
    send({ type: 'request', id, ...summary })
  })
}

async function filterRequest (request) {
  const response = answering.getStore()
  const url = new URL(request.url)
  let body = new Uint8Array()
  if (!['GET', 'HEAD'].includes(request.method)) {
    body = new Uint8Array(await request.clone().arrayBuffer())
  }
  // Masked values are still sentinels here: substitution happens after this filter.
  const marker = /\{\{[A-Za-z0-9_]+\}\}/
  let literalMarkers = false
  let bodyText = null
  if (body.byteLength && body.byteLength <= BODY_TEXT_BYTES) {
    try {
      bodyText = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(body)
      literalMarkers = marker.test(bodyText)
      for (const [sentinel, name] of sentinels) bodyText = bodyText.split(sentinel).join(`{{${name}}}`)
      // A sentinel that appears only after decoding was never substituted.
      if (sentinels.length && bodyText.includes('\\')) {
        try {
          JSON.parse(bodyText, (key, value) => {
            literalMarkers ||= sentinels.some(([sentinel]) =>
              key.includes(sentinel) || (typeof value === 'string' && value.includes(sentinel)))
            return value
          })
        } catch { /* The host handles bodies that are not JSON. */ }
      }
    } catch { bodyText = null }
  }
  let headers = []
  let headersComplete = false
  try {
    const entries = Array.from(request.headers.entries())
    headersComplete = entries.length < HEADER_COUNT && entries.every(([, value]) => value.length < HEADER_CHARS)
    literalMarkers ||= entries.some(([, value]) => marker.test(value))
    headers = entries.slice(0, HEADER_COUNT).map(([name, value]) => {
      let text = String(value).slice(0, HEADER_CHARS)
      for (const [sentinel, label] of sentinels) text = text.split(sentinel).join(`{{${label}}}`)
      return [name, text]
    })
  } catch { headers = [] }
  const decision = await ask({
    method: request.method,
    host: url.host,
    port: Number(url.port) || (url.protocol === 'http:' ? 80 : 443),
    protocol: url.protocol,
    path: url.pathname || '/',
    query: url.search.replace(/^\?/, ''),
    bodyBytes: body.byteLength,
    bodyDigest: body.byteLength ? createHash('sha256').update(body).digest('hex') : '',
    bodyText: body.byteLength ? bodyText : '',
    headers,
    headersComplete,
    literalMarkers
  })
  const token = decision.allow && decision.token
  if (token && token.answer) {
    if (!response) return { action: 'deny', reason: 'the token could not be returned' }
    reply(response, token.answer)
    return new Promise(() => {}) // answered here: the proxy has nothing to forward or refuse
  }
  if (token && response) watchToken(response, decision.id, token.fallback)
  return decision.allow ? { action: 'allow' } : { action: 'deny', reason: String(decision.reason || 'denied by Still') }
}

// #1833 (review r7 on #1848): sandbox-runtime grants a write root as `(subpath root)`, which covers the root's own
// inode, and its config has no deny for only that inode (every deny is a subpath).  So code could put extended
// attributes (bytes beside the workspace's measured size), flags, a mode, an ACL or Finder info (setattrlist, review r8) on the root itself.  This adds,
// last in the profile (the last matching rule wins), a literal deny of exactly those operations on each root; writes
// beneath it are unchanged.  The profile is the one quoted argument after `sandbox-exec -p`, quoted by the library's
// own quote() (single quotes, a quote inside as '"'"'); anything else found there refuses the run.
const LOCK_MARKER = " /usr/bin/sandbox-exec -p '"
const QUOTED_QUOTE = `'"'"'`

function lockRoots (wrapped, roots) {
  if (!roots || roots.length === 0) return wrapped
  const refused = () => new Error('the sandbox profile could not be found to lock the workspace')
  const start = wrapped.indexOf(LOCK_MARKER)
  if (start < 0) throw refused()
  let end = start + LOCK_MARKER.length
  for (;;) {
    end = wrapped.indexOf("'", end)
    if (end < 0) throw refused()
    if (!wrapped.startsWith(QUOTED_QUOTE, end)) break
    end += QUOTED_QUOTE.length
  }
  if (wrapped[end + 1] !== ' ') throw refused()
  const filters = roots.map(root => `  (literal ${JSON.stringify(String(root))})`).join('\n')
  const rule = '\n; Still: the write roots themselves keep their attributes, flags, mode and ACL\n' +
    `(deny file-write-xattr file-write-flags file-write-mode file-write-acl file-write-finderinfo\n${filters})\n`
  return wrapped.slice(0, end) + rule.replace(/'/g, QUOTED_QUOTE) + wrapped.slice(end)
}

async function run () {
  for (const item of config.masked || []) process.env[item.name] = item.value
  await SandboxManager.initialize({
    network: {
      allowedDomains: config.allowedDomains,
      deniedDomains: [],
      deniedResolvedAddresses: config.deniedResolvedAddresses || [],
      tlsTerminate: {},
      filterRequest
    },
    filesystem: {
      // Explicit paths from the host: '~' would follow this process's HOME, which is the run directory.
      denyRead: config.denyRead,
      allowRead: [config.workdir, ...(config.allowRead || [])],
      allowWrite: [config.workdir, ...(config.allowWrite || [])],
      denyWrite: config.denyWrite || []
    },
    credentials: {
      envVars: (config.masked || []).map(item => ({ name: item.name, mode: 'mask', injectHosts: item.injectHosts }))
    }
  })
  // register() is idempotent on the name: it returns the sentinel already minted for that value.
  const registry = SandboxManager.getSentinelRegistry()
  sentinels = (config.masked || []).map(item => [registry.register(item.name, item.value, item.injectHosts), item.name])
  const command = `cd ${quote(config.workdir)} && ${config.argv.map(quote).join(' ')}`
  const wrapped = lockRoots(await SandboxManager.wrapWithSandbox(command), config.lockedRoots)
  // Masked values reach the child only as the sentinels srt puts on the command line.
  const env = { ...config.env }
  // #1833 (review fix 1 on #1848): sandbox-runtime resolved each granted path to its real path above.  Each is still
  // the very directory the host made (device and inode), with no link on the way, or nothing starts.
  for (const [path, dev, ino] of config.pinned || []) {
    let info = null
    try { info = lstatSync(path, { bigint: true }) } catch {}
    if (!info || !info.isDirectory() || String(info.dev) !== dev || String(info.ino) !== ino || realpathSync(path) !== path) {
      throw new Error('a workspace directory changed before the run started')
    }
  }
  child = spawn(wrapped, { shell: '/bin/sh', env, detached: true, stdio: ['ignore', 'pipe', 'pipe'] })
  const limit = config.outputBytes
  const out = { stdout: Buffer.alloc(0), stderr: Buffer.alloc(0) }
  const truncated = new Set()
  for (const stream of ['stdout', 'stderr']) {
    child[stream].on('data', chunk => {
      if (out[stream].length + chunk.length > limit) truncated.add(stream)
      if (out[stream].length < limit) out[stream] = Buffer.concat([out[stream], chunk]).subarray(0, limit)
    })
  }
  let timedOut = false
  const timer = setTimeout(() => {
    timedOut = true
    try { process.kill(-child.pid, 'SIGKILL') } catch {}
  }, config.timeoutMs)
  const [exit, signal] = await new Promise(resolve => child.on('close', (code, sig) => resolve([code, sig])))
  clearTimeout(timer)
  const stderr = SandboxManager.annotateStderrWithSandboxFailures(command, out.stderr.toString('utf8'))
  // Cleaned up before the result: the host stops this process once it has the result.
  await resetOnce()
  send({ type: 'result', exit, signal, timedOut, stdout: out.stdout.toString('utf8'), stderr, truncated: [...truncated] })
}

lines.on('line', line => {
  const message = JSON.parse(line)
  if (config === null) {
    config = message
    run().catch(async error => {
      await resetOnce()
      send({ type: 'error', message: String(error && error.message || error).slice(0, 500) })
      process.exitCode = 3
    }).finally(() => {
      // Let buffered pipe writes drain instead of process.exit() (pipes are asynchronous on macOS).
      lines.close()
      process.stdin.destroy()
    })
    return
  }
  const resolve = pending.get(message.id)
  if (resolve) {
    pending.delete(message.id)
    resolve(message)
  }
})
