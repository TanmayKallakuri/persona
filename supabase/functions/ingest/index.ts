// Persona ingest endpoint: the single write path for events, trace steps, danger rows
// and proposed site records.
//
// The caller (the orchestrator, never the model) sends the shared INGEST_TOKEN in the
// x-ingest-token header. Platform JWT checking is off for this function because it does
// its own check below. The database secret key never leaves this function.

import { createClient } from 'npm:@supabase/supabase-js@2'

function reply(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

// Compares hashes byte by byte so response timing does not reveal the token.
async function sameToken(given: string, expected: string): Promise<boolean> {
  const encoder = new TextEncoder()
  const [a, b] = await Promise.all([
    crypto.subtle.digest('SHA-256', encoder.encode(given)),
    crypto.subtle.digest('SHA-256', encoder.encode(expected)),
  ])
  const x = new Uint8Array(a)
  const y = new Uint8Array(b)
  let difference = 0
  for (let i = 0; i < x.length; i++) difference |= x[i] ^ y[i]
  return difference === 0
}

function databaseSecretKey(): string {
  const named = Deno.env.get('SUPABASE_SECRET_KEYS')
  if (named) {
    const keys = JSON.parse(named)
    if (typeof keys.default === 'string') return keys.default
  }
  // No fallback to the legacy service_role key: Supabase ends the legacy keys with 2026.
  throw new Error('no database secret key named default is available to this function')
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

Deno.serve(async (req: Request) => {
  if (req.method !== 'POST') return reply(405, { error: 'POST only' })

  const expected = Deno.env.get('INGEST_TOKEN')
  if (!expected) return reply(503, { error: 'INGEST_TOKEN is not set for this function' })

  const given = req.headers.get('x-ingest-token') ?? ''
  if (!(await sameToken(given, expected))) return reply(401, { error: 'invalid token' })

  let body: unknown
  try {
    body = await req.json()
  } catch {
    return reply(400, { error: 'body must be JSON' })
  }
  if (!isObject(body)) return reply(400, { error: 'body must be a JSON object' })

  const {
    user_id = null,
    site,
    run_id = null,
    events = null,
    trace_steps = null,
    danger = null,
    site_record = null,
  } = body

  if (typeof site !== 'string' || site === '') return reply(400, { error: 'site is required' })
  if (user_id !== null && typeof user_id !== 'string') {
    return reply(400, { error: 'user_id must be a string' })
  }
  if (run_id !== null && typeof run_id !== 'string') {
    return reply(400, { error: 'run_id must be a string' })
  }
  const lists: [string, unknown][] = [
    ['events', events],
    ['trace_steps', trace_steps],
    ['danger', danger],
  ]
  for (const [name, value] of lists) {
    if (value !== null && !Array.isArray(value)) {
      return reply(400, { error: `${name} must be an array` })
    }
  }
  if (site_record !== null && !isObject(site_record)) {
    return reply(400, { error: 'site_record must be an object' })
  }
  if (events === null && trace_steps === null && danger === null && site_record === null) {
    return reply(400, { error: 'send at least one of events, trace_steps, danger or site_record' })
  }
  if (events !== null && user_id === null) {
    return reply(400, { error: 'user_id is required with events' })
  }

  const admin = createClient(Deno.env.get('SUPABASE_URL')!, databaseSecretKey(), {
    auth: { persistSession: false, autoRefreshToken: false },
  })

  // One database call, one transaction: if any part is refused, nothing is written.
  const { data, error } = await admin.rpc('ingest_batch', {
    p_user_id: user_id,
    p_site: site,
    p_run_id: run_id,
    p_events: events,
    p_trace_steps: trace_steps,
    p_danger: danger,
    p_site_record: site_record,
  })
  if (error) return reply(400, { error: error.message })

  // Event counts stay at the top level, in the order callers already expect.
  const { received, inserted, duplicates, ...rest } = (data ?? {}) as Record<string, unknown>
  return reply(200, events === null ? rest : { received, inserted, duplicates, ...rest })
})
