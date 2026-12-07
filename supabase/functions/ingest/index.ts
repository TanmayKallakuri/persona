// Persona ingest endpoint: the single write path for events.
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
  const legacy = Deno.env.get('SUPABASE_SERVICE_ROLE_KEY')
  if (legacy) return legacy
  throw new Error('no database secret key is available to this function')
}

Deno.serve(async (req: Request) => {
  if (req.method !== 'POST') return reply(405, { error: 'POST only' })

  const expected = Deno.env.get('INGEST_TOKEN')
  if (!expected) return reply(503, { error: 'INGEST_TOKEN is not set for this function' })

  const given = req.headers.get('x-ingest-token') ?? ''
  if (!(await sameToken(given, expected))) return reply(401, { error: 'invalid token' })

  let body: Record<string, unknown>
  try {
    body = await req.json()
  } catch {
    return reply(400, { error: 'body must be JSON' })
  }

  const { user_id, site, run_id = null, events } = body ?? {}
  if (typeof user_id !== 'string' || typeof site !== 'string' || !Array.isArray(events)) {
    return reply(400, { error: 'user_id, site and an events array are required' })
  }

  const admin = createClient(Deno.env.get('SUPABASE_URL')!, databaseSecretKey(), {
    auth: { persistSession: false, autoRefreshToken: false },
  })

  const { data, error } = await admin.rpc('ingest_events', {
    p_user_id: user_id,
    p_site: site,
    p_run_id: run_id,
    p_events: events,
  })
  if (error) return reply(400, { error: error.message })

  const row = Array.isArray(data) ? data[0] : data
  return reply(200, {
    received: row.received,
    inserted: row.inserted,
    duplicates: row.received - row.inserted,
  })
})
