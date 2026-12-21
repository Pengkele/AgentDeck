// Single-process adapter for the same authenticated-envelope worker as Sites.
// The relay can lose pending messages on restart. Only the Windows endpoint
// keeps a persistent record of consumed request IDs.
import { readFileSync } from 'node:fs'
import { DatabaseSync } from 'node:sqlite'

const schema = readFileSync(new URL('../drizzle/0000_relay.sql', import.meta.url), 'utf8')

export function createQueue() {
  const db = new DatabaseSync(':memory:', { enableForeignKeyConstraints: true })
  db.exec('PRAGMA page_size=4096; PRAGMA max_page_count=16384; PRAGMA temp_store=MEMORY')
  for (const sql of schema.split(/^--> statement-breakpoint\r?$/m)) db.exec(sql)
  const sweep = db.prepare('DELETE FROM relay_mail WHERE expires <= ?')
  const timer = setInterval(() => {
    try { sweep.run(Date.now()) } catch { /* requests also sweep and enforce expiry */ }
  }, 5000)
  timer.unref()
  return {
    prepare(sql) {
      const statement = db.prepare(sql)
      return { bind: (...args) => () => ({ results: statement.all(...args) }) }
    },
    // No await inside a transaction. Poll, consume and reply stay atomic.
    batch(statements) {
      db.exec('BEGIN')
      try {
        const rows = statements.map(run => run())
        db.exec('COMMIT')
        return rows
      } catch (error) {
        if (db.isTransaction) db.exec('ROLLBACK')
        throw error
      }
    },
    close() {
      clearInterval(timer)
      db.close()
    },
  }
}
