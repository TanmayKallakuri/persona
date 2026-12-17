// Persona endpoint: the pipeline's only way to make, store and read a user's traits.
//
// Same caller and same token as ingest and dream: the pipeline (never the model) sends
// the shared INGEST_TOKEN in the x-ingest-token header. Platform JWT checking is off for
// this function because it does its own check below. The database secret key never
// leaves this function.
//
// The rules live in the database functions (chat_notes_to_events, trait_inputs_page,
// labels_store, persona_publish, persona_read_scoped). This file only checks the token
// and passes the call on. Traits change only through publish, which replaces them in one
// transaction.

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

  const sent = body
  if (typeof sent.user_id !== 'string' || sent.user_id === '') {
    return reply(400, { error: 'user_id is required' })
  }
  const value = (name: string): unknown => (sent[name] === undefined ? null : sent[name])
  const zone = typeof sent.tz === 'string' && sent.tz !== '' ? sent.tz : 'UTC'

  let fn: string
  let args: Record<string, unknown>
  switch (sent.op) {
    case 'notes':
      // The notes the chat kept become events. The reply holds counts only.
      fn = 'chat_notes_to_events'
      args = { p_user_id: sent.user_id }
      break
    case 'inputs':
      fn = 'trait_inputs_page'
      args = {
        p_user_id: sent.user_id,
        p_tz: zone,
        p_maker: value('maker'),
        p_version: value('version'),
        p_page: sent.page === undefined ? 0 : sent.page,
      }
      break
    case 'labels':
      fn = 'labels_store'
      args = {
        p_user_id: sent.user_id,
        p_maker: value('maker'),
        p_version: value('version'),
        p_labels: value('labels'),
      }
      break
    case 'publish':
      fn = 'persona_publish'
      args = {
        p_user_id: sent.user_id,
        p_tz: zone,
        p_maker: value('maker'),
        p_version: value('version'),
        p_traits: value('traits'),
      }
      break
    case 'read':
      fn = 'persona_read_scoped'
      args = { p_user_id: sent.user_id }
      break
    default:
      return reply(400, { error: 'op must be one of notes, inputs, labels, publish, read' })
  }

  const admin = createClient(Deno.env.get('SUPABASE_URL')!, databaseSecretKey(), {
    auth: { persistSession: false, autoRefreshToken: false },
  })

  // One database call, one transaction: if any part is refused, nothing is written.
  const { data, error } = await admin.rpc(fn, args)
  if (error) return reply(400, { error: error.message })
  if (data === null) return reply(404, { error: 'nothing was returned' })
  return reply(200, data)
})
