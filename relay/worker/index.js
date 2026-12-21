// Private Sites dispatch enforces access before invoking this worker.
// Only the host can claim or reply. The relay never holds either endpoint's AES keys.
const MiB = 1024 * 1024
const limits = { '/v1/send': 5 * MiB, '/v1/reply': 12 * MiB }
const endpoints = new Map([
  ['/v1/send', ['route', 'id', 'box']],
  ['/v1/poll', ['route', 'host']],
  ['/v1/reply', ['route', 'host', 'id', 'box']],
  ['/v1/result', ['route', 'id']],
])
const hex64 = /^[a-f0-9]{64}$/
const uuid4 = /^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/
const headers = {
  'Cache-Control': 'no-store',
  'Content-Security-Policy': "default-src 'none'; frame-ancestors 'none'; base-uri 'none'",
  'X-Content-Type-Options': 'nosniff',
  'Referrer-Policy': 'no-referrer',
}

const json = (data, status = 200) => Response.json(data, { status, headers })
const failure = (status) => json({ error: status }, status)

class Invalid extends Error {
  constructor(status = 400) {
    super()
    this.status = status
  }
}

function checkBox(box, max) {
  if (box.length > max) throw new Invalid(413)
  // A combined AES-GCM box needs at least 12 nonce bytes and 16 tag bytes.
  // Validate canonical padded base64 without allocating a second large binary buffer.
  const pad = box.endsWith('==') ? 2 : box.endsWith('=') ? 1 : 0
  if (box.length < 40 || box.length % 4 || /[^a-zA-Z0-9+/]/.test(box.slice(0, box.length - pad))) {
    throw new Invalid()
  }
  if (pad === 2 && !'AQgw'.includes(box.at(-3))) throw new Invalid()
  if (pad === 1 && !'AEIMQUYcgkosw048'.includes(box.at(-2))) throw new Invalid()
}

async function readEnvelope(request, path) {
  if (!/^application\/json(?:\s*;\s*charset\s*=\s*"?utf-8"?)?$/i.test(request.headers.get('Content-Type') || '')) {
    throw new Invalid(415)
  }
  const expected = endpoints.get(path)
  // Swift's JSONEncoder may escape every forward slash in the base64 string.
  const max = (limits[path] || 0) * 2 + 1024
  if (Number(request.headers.get('Content-Length')) > max) throw new Invalid(413)
  if (!request.body) throw new Invalid()
  const reader = request.body.getReader()
  const decoder = new TextDecoder('utf-8', { fatal: true })
  let raw = ''
  let bytes = 0
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    bytes += value.byteLength
    if (bytes > max) {
      await reader.cancel()
      throw new Invalid(413)
    }
    raw += decoder.decode(value, { stream: true })
  }
  raw += decoder.decode()
  // All allowed values are colon-free strings. Reject duplicate keys before
  // JSON.parse can silently replace them, and bound the number of members.
  let offset = -1
  for (const field of expected) {
    offset = raw.indexOf(':', offset + 1)
    if (offset < 0) throw new Invalid()
  }
  if (raw.indexOf(':', offset + 1) >= 0) throw new Invalid()
  const data = JSON.parse(raw)
  if (!data || typeof data !== 'object' || Array.isArray(data) ||
      Object.keys(data).length !== expected.length ||
      expected.some(key => !Object.hasOwn(data, key) || typeof data[key] !== 'string')) {
    throw new Invalid()
  }
  if (!hex64.test(data.route) || ('id' in data && !uuid4.test(data.id))) throw new Invalid()
  if ('box' in data) checkBox(data.box, limits[path])
  if ('host' in data) {
    if (!hex64.test(data.host)) throw new Invalid()
    const decode = hex => Uint8Array.from(hex.match(/../g), pair => parseInt(pair, 16))
    const proof = new Uint8Array(await crypto.subtle.digest('SHA-256', decode(data.host)))
    const route = decode(data.route)
    let difference = 0
    for (let i = 0; i < 32; i++) difference |= proof[i] ^ route[i]
    if (difference !== 0) throw new Invalid(403)
  }
  return data
}

// D1 batches execute atomically. The bounded, indexed sweep also removes
// orphaned payloads via the foreign key. Every lookup checks the deadline
// independently so an expiry backlog never extends a lease.
function sweep(db, now) {
  return db.prepare('DELETE FROM relay_mail WHERE seq IN (SELECT seq FROM relay_mail WHERE expires <= ? ORDER BY expires LIMIT 16)').bind(now)
}

async function store(db, now, { route, id, box }, reply) {
  // An operation ID ties each INSERT ... SELECT to exactly this successful
  // transition. Even an identical concurrent retry cannot append or replace chunks.
  const write = crypto.randomUUID()
  const transition = reply
    ? db.prepare('UPDATE relay_mail SET state=2, expires=?, box_size=?, write_id=? WHERE route=? AND request_id=? AND state=1 AND expires>?')
      .bind(now + 60_000, box.length, write, route, id, now)
    : db.prepare('INSERT INTO relay_mail(route, request_id, state, expires, box_size, write_id) VALUES(?,?,0,?,?,?) ON CONFLICT(route,request_id) DO NOTHING')
      .bind(route, id, now + 45_000, box.length, write)
  const chunks = db.prepare('INSERT INTO relay_chunks(seq,part,body) SELECT seq,?,? FROM relay_mail WHERE route=? AND request_id=? AND write_id=?')
  const batch = [sweep(db, now), transition]
  for (let start = 0; start < box.length; start += MiB) {
    batch.push(chunks.bind(start / MiB, box.slice(start, start + MiB), route, id, write))
  }
  batch.push(db.prepare('SELECT write_id FROM relay_mail WHERE route=? AND request_id=? AND expires>?').bind(route, id, now))
  const row = (await db.batch(batch)).at(-1).results[0]
  if (!row) return failure(410)
  return row.write_id === write ? json({ ok: true }) : failure(409)
}

function assemble(rows) {
  if (rows.some((row, i) => row.part !== i || typeof row.body !== 'string')) throw new Error()
  const box = rows.map(row => row.body).join('')
  if (rows[0].box_size !== box.length) throw new Error()
  return box
}

async function poll(db, now, { route }) {
  // The same indexed FIFO head is used throughout the transaction. The final
  // statement changes its state; no second poll can see the claimed request.
  const head = '(SELECT seq FROM relay_mail WHERE route=? AND state=0 AND expires>? ORDER BY seq LIMIT 1)'
  const [, message] = await db.batch([
    sweep(db, now),
    db.prepare('SELECT request_id, box_size, part, body FROM relay_mail JOIN relay_chunks USING(seq) WHERE seq=' + head + ' ORDER BY part').bind(route, now),
    db.prepare('DELETE FROM relay_chunks WHERE seq=' + head).bind(route, now),
    db.prepare('UPDATE relay_mail SET state=1, expires=?, box_size=0, write_id=NULL WHERE seq=' + head)
      .bind(now + 240_000, route, now),
  ])
  const rows = message.results
  return rows.length ? json({ id: rows[0].request_id, box: assemble(rows) }) : json({})
}

async function result(db, now, { route, id }) {
  const [, message] = await db.batch([
    sweep(db, now),
    db.prepare('SELECT state, box_size, part, body FROM relay_mail m LEFT JOIN relay_chunks c ON c.seq=m.seq AND m.state=2 WHERE m.route=? AND m.request_id=? AND m.expires>? ORDER BY c.part').bind(route, id, now),
    db.prepare('DELETE FROM relay_mail WHERE route=? AND request_id=? AND state=2 AND expires>?').bind(route, id, now),
  ])
  const rows = message.results
  if (!rows.length) return failure(410)
  return rows[0].state === 2 ? json({ box: assemble(rows) }) : json({})
}

export default {
  async fetch(request, env) {
    const { pathname, search } = new URL(request.url)
    if (search) return failure(400)
    if (request.method === 'GET' && pathname === '/health') return json({ service: 'AgentX', version: 1 })
    if (request.method === 'GET' && pathname === '/') {
      return new Response('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>AgentX</title><h1>AgentX</h1><p>私人中继在线</p></html>', {
        headers: { ...headers, 'Content-Type': 'text/html; charset=utf-8' },
      })
    }
    if (!endpoints.has(pathname)) return failure(404)
    if (request.method !== 'POST') return failure(405)
    let data
    try {
      data = await readEnvelope(request, pathname)
    } catch (error) {
      return failure(error instanceof Invalid ? error.status : 400)
    }
    try {
      const now = Date.now()
      if (pathname === '/v1/poll') return await poll(env.DB, now, data)
      if (pathname === '/v1/result') return await result(env.DB, now, data)
      return await store(env.DB, now, data, pathname === '/v1/reply')
    } catch {
      // Never expose provider diagnostics, ciphertext, route IDs or host keys.
      return failure(503)
    }
  },
}
