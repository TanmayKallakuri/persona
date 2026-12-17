// Persona chat endpoint: the one place the app talks to a model.
//
// Platform JWT checking is off for this function, as for the others. The function does
// its own check: the caller's token is asked of Supabase Auth, and only a signed-in user
// goes on (see core.ts). The database secret key and the shared INGEST_TOKEN never leave
// this function.
//
// core.ts holds the steps and this file only hands it the real environment, database,
// Auth and fetch.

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

function admin() {
  return createClient(Deno.env.get('SUPABASE_URL')!, databaseSecretKey(), {
    auth: { persistSession: false, autoRefreshToken: false },
  })
}

Deno.serve((req: Request) => {
  const deps: Deps = {
    env: (name) => Deno.env.get(name),
    rpc: async (fn, args) => {
      const { data, error } = await admin().rpc(fn, args)
      return { data, error: error ? { message: error.message } : null }
    },
    userOf: async (token) => {
      const { data, error } = await admin().auth.getUser(token)
      return error || !data.user ? null : data.user.id
    },
    fetch: (input, init) => fetch(input, init),
    log: (line) => console.log(line),
  }
  return handle(req, deps)
})
