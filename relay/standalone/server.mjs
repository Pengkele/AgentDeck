// Optional single-tenant deployment. Do not run this on the Windows host.
// TLS ends here. Only a separate, randomly generated relay token is accepted.
import { createHash, timingSafeEqual } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { createServer } from 'node:https'
import { isIP } from 'node:net'
import { Readable } from 'node:stream'
import worker from '../worker/index.js'
import { createQueue } from './queue.mjs'

const paths = new Set(['/v1/send', '/v1/result', '/v1/poll', '/v1/reply'])
const reply = (res, status) => {
  res.writeHead(status, {
    'content-type': 'application/json', 'cache-control': 'no-store',
    ...((res.req.headers['transfer-encoding'] || Number(res.req.headers['content-length'])) && !res.req.readableEnded
      ? { connection: 'close' } : {}),
    'x-content-type-options': 'nosniff',
  })
  res.end(JSON.stringify({ error: status }))
}

function authorized(headers, expected) {
  const values = headers.authorization
  if (values?.length !== 1 || headers['oai-sites-authorization'] || headers.cookie) return false
  const value = values[0]
  if (!/^Bearer [A-Za-z0-9_-]{43}$/.test(value)) return false
  const digest = createHash('sha256').update(value.slice(7), 'ascii').digest()
  return timingSafeEqual(digest, expected)
}

export function makeServer({ cert, key, accessHash }) {
  if (typeof accessHash !== 'string' || !/^[0-9a-f]{64}$/.test(accessHash) || !key || !cert) {
    throw new Error('A TLS identity and dedicated relay access digest are required')
  }
  const expected = Buffer.from(accessHash, 'hex')
  const server = createServer({
    cert, key, minVersion: 'TLSv1.2', handshakeTimeout: 8000,
    maxHeaderSize: 8192, headersTimeout: 10000, requestTimeout: 30000,
    connectionsCheckingInterval: 2000, keepAliveTimeout: 10000,
  })
  const DB = createQueue()
  server.once('close', () => DB.close())
  server.maxConnections = 64
  server.maxRequestsPerSocket = 128
  server.setTimeout(30000, socket => socket.destroy())
  server.on('checkContinue', (req, res) => {
    if (!authorized(req.headersDistinct, expected)) return reply(res, 401)
    res.writeContinue()
    server.emit('request', req, res)
  })
  let active = 0
  server.on('request', async (req, res) => {
    try {
      const fields = req.headersDistinct
      if (!authorized(fields, expected)) return reply(res, 401)
      const health = req.method === 'GET' && req.url === '/health'
      if (!health && (!paths.has(req.url) || req.method !== 'POST')) return reply(res, 404)
      if (fields['content-encoding'] || fields.upgrade) return reply(res, 415)
      if (health && (fields['transfer-encoding'] || Number(req.headers['content-length'] || 0))) {
        return reply(res, 400)
      }
      if (active >= 4) return reply(res, 429)
      // Bound uploads and responses, including peers that stop reading.
      active++
      res.once('close', () => { active-- })
      const options = { method: req.method, headers: {} }
      if (!health) {
        if (fields['content-type']?.length !== 1) return reply(res, 415)
        options.headers['content-type'] = req.headers['content-type']
        if (fields['content-length']) options.headers['content-length'] = req.headers['content-length']
        options.body = Readable.toWeb(req)
        options.duplex = 'half'
      }
      // Forward no credentials or routing headers to the Worker. It checks
      // the content type, byte count, envelope, route proof and queue state.
      const message = new Request('https://relay.invalid' + req.url, options)
      const response = await worker.fetch(message, { DB })
      if (response.status !== 200) return reply(res, response.status)
      const data = Buffer.from(await response.arrayBuffer())
      res.writeHead(200, { ...Object.fromEntries(response.headers), 'content-length': data.length })
      res.end(data)
    } catch {
      if (res.headersSent) res.destroy()
      else if (!res.destroyed) reply(res, 503)
    }
  })
  return server
}

if (import.meta.main) {
  try {
    const env = process.env
    const host = env.RELAY_BIND ?? '127.0.0.1'
    const port = Number(env.RELAY_PORT ?? 8443)
    if (!isIP(host) || !Number.isInteger(port) || port < 1 || port > 65535) throw new Error()
    const server = makeServer({
      key: readFileSync(env.RELAY_KEY_FILE),
      cert: readFileSync(env.RELAY_CERT_FILE),
      accessHash: readFileSync(env.RELAY_DIGEST_FILE, 'ascii').trim(),
    })
    server.once('error', () => {
      console.error('AgentX relay failed to listen.')
      process.exitCode = 1
    })
    server.listen(port, host, () => console.log('AgentX private HTTPS relay ready.'))
    for (const signal of ['SIGTERM', 'SIGINT']) process.once(signal, () => server.close())
  } catch {
    console.error('Check the relay TLS files, access digest and listen address.')
    process.exitCode = 1
  }
}
