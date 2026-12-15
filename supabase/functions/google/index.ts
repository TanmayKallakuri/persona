// Persona google endpoint: the one place Google's sign-in comes back to, and the one
// place the pipeline gets a Google access token from.
//
// Platform JWT checking is off for this function: a browser that Google sends back
// carries no key. Each door does its own check (see core.ts): the browser's doors go by
// a state that app_google_begin made for a signed-in user, and the pipeline's door by
// the shared INGEST_TOKEN. The database secret key and the Google client secret never
// leave this function.
//
// The rules live in the database functions (google_signin_peek, google_signin_answer,
// google_signin_refused, google_refresh_token, google_token_checked). core.ts holds the
// steps and this file only hands it the real environment, database and fetch.

import { createClient } from 'npm:@supabase/supabase-js@2'

import { type Deps, handle } from './core.ts'

function databaseSecretKey(): string {
  const named = Deno.env.get('SUPABASE_SECRET_KEYS')
  if (named) {
    const keys = JSON.parse(named)
    if (typeof keys.default === 'string') return keys.default
  }
  // No fallback to the legacy service_role key: Supabase ends the legacy keys with 2026.
  throw new Error('no database secret key named default is available to this function')
}

Deno.serve((req: Request) => {
  const deps: Deps = {
    env: (name) => Deno.env.get(name),
    // One database call, one transaction: if any part is refused, nothing is written.
    rpc: async (fn, args) => {
      const admin = createClient(Deno.env.get('SUPABASE_URL')!, databaseSecretKey(), {
        auth: { persistSession: false, autoRefreshToken: false },
      })
      const { data, error } = await admin.rpc(fn, args)
      return { data, error: error ? { message: error.message } : null }
    },
    fetch: (input, init) => fetch(input, init),
  }
  return handle(req, deps)
})
