// Eval-only preload for the twin's sandbox runner (never used by the owner's Still).
// The broker's names resolve to a public placeholder (so no lookup or connection can reach the real broker), and
// every TLS or TCP connection to a broker name or that placeholder is sent to the local twin server instead.
const dns = require('node:dns')
const net = require('node:net')
const tls = require('node:tls')
const https = require('node:https')
const SUFFIX = process.env.TWIN_REDIRECT_SUFFIX
const PORT = Number(process.env.TWIN_REDIRECT_PORT)
const PLACEHOLDER = '8.8.4.4'
const ours = name => {
  const host = typeof name === 'string' ? name.toLowerCase().replace(/\.$/, '') : ''
  return SUFFIX && (host === SUFFIX || host.endsWith('.' + SUFFIX))
}
if (!SUFFIX || !Number.isInteger(PORT) || PORT < 1 || PORT > 65535) throw new Error('Twin broker redirect missing')
const httpsRequest = https.request
https.request = function (...args) {
  const options = args[0]
  if (options && typeof options === 'object' && !(options instanceof URL) &&
      (ours(options.hostname) || ours(options.host) || ours(options.servername))) {
    args[0] = { ...options, headers: { ...options.headers, 'X-Twin-Work': process.env.TWIN_WORK_ID || '' } }
  }
  return httpsRequest.apply(this, args)
}
const lookup = dns.lookup
dns.lookup = function (host, options, callback) {
  if (!ours(host)) return lookup.apply(this, arguments)
  if (typeof options === 'function') { callback = options; options = {} }
  if (options && options.all) return process.nextTick(callback, null, [{ address: PLACEHOLDER, family: 4 }])
  return process.nextTick(callback, null, PLACEHOLDER, 4)
}
const plookup = dns.promises.lookup
dns.promises.lookup = async function (host, options) {
  if (!ours(host)) return plookup.apply(this, arguments)
  return options && options.all ? [{ address: PLACEHOLDER, family: 4 }] : { address: PLACEHOLDER, family: 4 }
}
const redirect = options => {
  if (!options || typeof options !== 'object') return options
  if (ours(options.host) || ours(options.servername) || options.host === PLACEHOLDER) {
    return { ...options, host: '127.0.0.1', port: PORT, lookup: undefined }
  }
  return options
}
const tlsConnect = tls.connect
tls.connect = function (...args) {
  if (args[0] && typeof args[0] === 'object') args[0] = redirect(args[0])
  return tlsConnect.apply(this, args)
}
for (const name of ['connect', 'createConnection']) {
  const original = net[name]
  net[name] = function (...args) {
    if (args[0] && typeof args[0] === 'object') args[0] = redirect(args[0])
    else if (typeof args[0] === 'number' && args[1] === PLACEHOLDER) { args[0] = PORT; args[1] = '127.0.0.1' }
    return original.apply(this, args)
  }
}
require('node:module').syncBuiltinESMExports()
