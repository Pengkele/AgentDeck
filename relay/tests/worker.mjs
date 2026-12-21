import { strict as assert } from 'node:assert'
import { test } from 'node:test'
import { createHash, randomUUID } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { DatabaseSync } from 'node:sqlite'
import worker from '../worker/index.js'

const schema = readFileSync(new URL('../drizzle/0000_relay.sql', import.meta.url), 'utf8')
const host = 'ab'.repeat(32)
const route = createHash('sha256').update(Buffer.from(host, 'hex')).digest('hex')
const id = '12345678-abcd-4321-8765-123456789abc'
const box = Buffer.alloc(51, 0xf8).toString('base64')
const answer = Buffer.alloc(53, 0xee).toString('base64')
const send = { route, id, box }
const poll = { route, host }
const reply = { ...poll, id, box: answer }
const result = { route, id }
const base = 'https://relay.test'
const MiB = 1024 * 1024

// The D1 surface used by the worker. Each batch executes synchronously in
// one transaction, just as it does on the SQLite primary.
function setup(t) {
  const db = new DatabaseSync(':memory:', { enableForeignKeyConstraints: true })
  t.after(() => db.close())
  for (const sql of schema.split(/^--> statement-breakpoint\r?$/m)) db.exec(sql)
  const DB = {
    prepare(sql) {
      const stmt = db.prepare(sql)
      return { bind: (...args) => () => ({ results: stmt.all(...args) }) }
    },
    async batch(statements) {
      db.exec('BEGIN')
      try {
        const rows = statements.map(run => run())
        db.exec('COMMIT')
        return rows
      } catch (error) {
        db.exec('ROLLBACK')
        throw error
      }
    },
  }
  async function post(path, body, type = 'application/json') {
    const request = new Request(base + '/v1/' + path, {
      method: 'POST', headers: { 'content-type': type },
      body: typeof body === 'string' ? body : JSON.stringify(body),
    })
    const response = await worker.fetch(request, { DB })
    assert.equal(response.headers.get('cache-control'), 'no-store')
    return { status: response.status, json: await response.json() }
  }
  return { db, post }
}

const ok = { status: 200, json: { ok: true } }
const idle = { status: 200, json: {} }

test('complete lifecycle and one-shot delivery', async t => {
  const { db, post } = setup(t)
  assert.deepEqual(await post('poll', poll), idle)
  assert.equal((await post('result', result)).status, 410)
  assert.deepEqual(await post('send', send), ok)
  assert.deepEqual(await post('result', result), idle)
  assert.equal((await post('send', send)).status, 409)
  assert.equal((await post('reply', reply)).status, 409)
  assert.deepEqual(await post('poll', poll), { status: 200, json: { id, box } })
  assert.deepEqual(await post('poll', poll), idle)
  assert.deepEqual(db.prepare('SELECT body FROM relay_chunks').all(), [])
  assert.deepEqual(await post('result', result), idle)
  assert.deepEqual(await post('reply', reply), ok)
  assert.equal((await post('reply', { ...reply, box })).status, 409)
  assert.deepEqual(await post('result', result), { status: 200, json: { box: answer } })
  assert.equal((await post('result', result)).status, 410)
  assert.deepEqual(db.prepare('SELECT * FROM relay_mail').all(), [])
  assert.deepEqual(db.prepare('SELECT * FROM relay_chunks').all(), [])
})

test('full 5 and 12 MiB payloads use bounded chunks in both directions', async t => {
  const { db, post } = setup(t)
  const large = '/'.repeat(5 * MiB - 4) + 'aB0='
  const response = 'C'.repeat(12 * MiB - 4) + 'eQ=='
  const sizes = () => db.prepare('SELECT length(body) AS n FROM relay_chunks').all().map(r => r.n)
  assert.deepEqual(await post('send', { ...send, box: large }), ok)
  assert.deepEqual(sizes(), Array(5).fill(MiB))
  assert.ok((await post('poll', poll)).json.box === large)
  assert.deepEqual(await post('reply', { ...reply, box: response }), ok)
  assert.deepEqual(sizes(), Array(12).fill(MiB))
  assert.ok((await post('result', result)).json.box === response)
  assert.deepEqual(sizes(), [])
})

test('fixed interop fixture crosses the worker without revealing either payload', async t => {
  // Dummy endpoint keys for the shared Python / CryptoKit test vector only.
  const { db, post } = setup(t)
  const key = await crypto.subtle.importKey('raw', createHash('sha256').update('a'.repeat(43)).digest(),
    'HKDF', false, ['deriveBits'])
  const derive = async label => Buffer.from(await crypto.subtle.deriveBits({
    name: 'HKDF', hash: 'SHA-256', salt: Buffer.from('550e8400-e29b-41d4-a716-446655440000'),
    info: Buffer.from('AgentX/relay/v1/' + label),
  }, key, 256))
  const host = (await derive('host')).toString('hex')
  const route = createHash('sha256').update(Buffer.from(host, 'hex')).digest('hex')
  assert.equal(route, 'b12ea35911ef67b39f318d465c41301708d6576f53ef566cbfc3d9fe54d2c030')
  const seal = async label => {
    const aes = await crypto.subtle.importKey('raw', await derive(label), 'AES-GCM', false, ['encrypt'])
    const iv = Buffer.from(Array.from({ length: 12 }, (_, n) => n))
    const aad = Buffer.from('AgentX/relay/v1/' + label + '/' + route + '/' + id)
    const data = await crypto.subtle.encrypt({ name: 'AES-GCM', iv, additionalData: aad }, aes, Buffer.from('hello'))
    return Buffer.concat([iv, Buffer.from(data)]).toString('base64')
  }
  const request = await seal('request')
  const response = await seal('response')
  assert.equal(request, 'AAECAwQFBgcICQoLOV8rN3BX3DuTbh8qYFcGyslGzbSf')
  assert.equal(response, 'AAECAwQFBgcICQoLQh1V6ZyuTbaFpkfGU2f1Fuu5wzDb')
  assert.deepEqual(await post('send', { route, id, box: request }), ok)
  assert.deepEqual((await post('poll', { route, host })).json, { id, box: request })
  assert.deepEqual(await post('reply', { route, host, id, box: response }), ok)
  const stored = JSON.stringify(db.prepare('SELECT * FROM relay_mail JOIN relay_chunks USING(seq)').all())
  assert.ok(!stored.includes('hello') && !stored.includes(host))
  assert.deepEqual((await post('result', { route, id })).json, { box: response })
})

test('concurrent sends, polls, replies and result consumers each have one winner', async t => {
  const { post } = setup(t)
  const statuses = group => group.map(r => r.status).sort()
  const race = (name, first, other) => Promise.all([post(name, first), post(name, other)])
  const sends = await race('send', send, { ...send, box: answer })
  assert.deepEqual(statuses(sends), [200, 409])
  const polls = await race('poll', poll, poll)
  assert.equal(polls.filter(m => m.json.id === id).length, 1)
  assert.equal(polls.find(m => m.json.id).json.box, sends[0].status === 200 ? box : answer)
  const replies = await race('reply', reply, { ...reply, box })
  assert.deepEqual(statuses(replies), [200, 409])
  const results = await race('result', result, result)
  assert.deepEqual(statuses(results), [200, 410])
  assert.equal(results.find(r => r.status === 200).json.box, replies[0].status === 200 ? answer : box)
})

test('FIFO claims use request order even when enqueue timestamps coincide', async t => {
  t.mock.method(Date, 'now', () => 100000)
  const { post } = setup(t)
  const ids = Array.from({ length: 9 }, () => randomUUID())
  for (const id of ids) assert.deepEqual(await post('send', { ...send, id }), ok)
  for (const expected of ids) assert.equal((await post('poll', poll)).json.id, expected)
  assert.deepEqual(await post('poll', poll), idle)
})

test('same id on two routes stays independent, host proof required in both directions', async t => {
  const { post } = setup(t)
  const other = 'cd'.repeat(32)
  const second = createHash('sha256').update(Buffer.from(other, 'hex')).digest('hex')
  assert.deepEqual(await post('send', send), ok)
  assert.equal((await post('poll', { route, host: other })).status, 403)
  assert.deepEqual(await post('poll', { route: second, host: other }), idle)
  assert.equal((await post('result', { route: second, id })).status, 410)
  assert.deepEqual(await post('send', { route: second, id, box: answer }), ok)
  assert.equal((await post('poll', poll)).json.box, box)
  assert.equal((await post('reply', { ...reply, host: other })).status, 403)
  assert.deepEqual(await post('reply', reply), ok)
  assert.deepEqual(await post('result', { route: second, id }), idle)
  assert.equal((await post('poll', { route: second, host: other })).json.box, answer)
  assert.deepEqual(await post('result', result), { status: 200, json: { box: answer } })
})

test('leases expire at 45, 240 and 60 seconds with cascading payload deletion', async t => {
  let clock = 1700000000000
  t.mock.method(Date, 'now', () => clock)
  const { post, db } = setup(t)
  const count = () => db.prepare('SELECT count(*) AS n FROM relay_chunks').get().n
  await post('send', send)
  clock += 44_999
  assert.deepEqual(await post('result', result), idle)
  clock++
  assert.deepEqual(await post('poll', poll), idle)
  assert.equal((await post('result', result)).status, 410)
  assert.equal(count(), 0)
  const waiting = { ...send, id: randomUUID() }
  await post('send', waiting)
  await post('poll', poll)
  clock += 239_999
  assert.deepEqual(await post('result', { route, id: waiting.id }), idle)
  clock++
  assert.equal((await post('reply', { ...reply, id: waiting.id })).status, 410)
  const final = { ...send, id: randomUUID() }
  await post('send', final)
  await post('poll', poll)
  assert.deepEqual(await post('reply', { ...reply, id: final.id }), ok)
  assert.equal(count(), 1)
  clock += 60_000
  assert.equal((await post('result', { route, id: final.id })).status, 410)
  assert.equal(count(), 0)
})

test('indexed cleanup is bounded and deadlines apply even beyond its first page', async t => {
  let clock = 1700000000000
  t.mock.method(Date, 'now', () => clock)
  const { post, db } = setup(t)
  const ids = Array.from({ length: 35 }, () => randomUUID())
  for (const id of ids) await post('send', { ...send, id })
  clock += 45_000
  assert.equal((await post('result', { route, id: ids.at(-1) })).status, 410)
  assert.equal(db.prepare('SELECT count(*) n FROM relay_chunks').get().n, 19)
  assert.deepEqual(await post('poll', poll), idle)
  assert.deepEqual(await post('poll', poll), idle)
  assert.deepEqual(db.prepare('SELECT * FROM relay_chunks').all(), [])
})

test('strict envelope rejects bad names, duplicates, malformed base64, bad IDs and oversize payloads', async t => {
  const { post, db } = setup(t)
  for (const input of [
    '', 'null', '{}', '[1]', '{', '{"id":"a",' + JSON.stringify(send).slice(1),
    { ...send, token: 'never-store-this' }, { ...send, box: null },
    { ...send, route: route.toUpperCase() }, { ...send, id: id.toUpperCase() },
    { ...send, id: id.replace('-4321-', '-5321-') }, { ...send, id: id.replace('-8765-', '-7765-') },
    { ...send, box: 'a'.repeat(36) }, { ...send, box: box + '=' }, { ...send, box: box + 'a=b=' },
    { ...send, box: box + 'ab==' }, { ...send, box: '----' + box }, { ...send, box: box + 'aab=' },
  ]) assert.equal((await post('send', input)).status, 400)
  assert.equal((await post('poll', { route, host: host.toUpperCase() })).status, 400)
  assert.equal((await post('send', send, 'text/plain')).status, 415)
  assert.equal((await post('result', ' '.repeat(1025))).status, 413)
  assert.equal((await post('send', { ...send, box: 'A'.repeat(5 * MiB + 4) })).status, 413)
  assert.equal((await post('reply', { ...reply, box: 'A'.repeat(12 * MiB + 4) })).status, 413)
  assert.deepEqual(db.prepare('SELECT * FROM relay_mail').all(), [])
  const slashes = { ...send, box: '/'.repeat(40) }
  const encoded = JSON.stringify(slashes).replaceAll('/', '\\/')
  assert.deepEqual(await post('send', encoded, 'application/json; charset=utf-8'), ok)
  assert.equal((await post('poll', poll)).json.box, slashes.box)
})

test('D1 failure rolls back all chunks and returns a generic response', async t => {
  const { db, post } = setup(t)
  db.exec("CREATE TRIGGER test_failure BEFORE INSERT ON relay_chunks WHEN NEW.part=1 BEGIN SELECT RAISE(ABORT,'PRIVATE'); END;")
  const response = await post('send', { ...send, box: 'X'.repeat(MiB + 8) })
  assert.deepEqual(response, { status: 503, json: { error: 503 } })
  assert.deepEqual(db.prepare('SELECT * FROM relay_mail').all(), [])
  assert.deepEqual(db.prepare('SELECT * FROM relay_chunks').all(), [])
  assert.deepEqual(await post('send', send), ok)
})

test('status endpoints do not touch storage or expose a mailbox listing', async () => {
  const get = path => worker.fetch(new Request(base + path), {})
  assert.deepEqual(await (await get('/health')).json(), { service: 'AgentX', version: 1 })
  assert.match(await (await get('/')).text(), /私人中继在线/)
  assert.equal((await get('/v1/result')).status, 405)
  assert.equal((await get('/v1/debug')).status, 404)
  assert.equal((await get('/health?token=demo')).status, 400)
})
