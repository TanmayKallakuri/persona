// Persona plaid endpoint: where a bank is connected through Plaid and where its
// transactions are read.
//
// Platform JWT checking is off for this function, as for google: a browser the app opens
// and Plaid's own call carry no key. Each door does its own check (core.ts): the browser's
// goes by a state that app_plaid_begin made for a signed-in user, and on its way back by
// a key made for that try. Plaid's own call goes by Plaid's signature, and nothing is
// done on its word even then. The pipeline's goes by the shared INGEST_TOKEN.
// The database secret key and the Plaid secret never leave this function.

import { createClient } from 'npm:@supabase/supabase-js@2'

import { type Deps, handle, type PlaidKey } from './core.ts'

// The keys Plaid signs its calls with. Public keys, held while this instance lives.
const keys = new Map<string, PlaidKey>()

function databaseSecretKey(): string {
  const named = Deno.env.get('SUPABASE_SECRET_KEYS')
  if (named) {
    const keys = JSON.parse(named)
    if (typeof keys.default === 'string') return keys.default
  }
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
    fetch: (input, init) => fetch(input, init),
    log: (line) => console.error(line),
    now: () => Date.now(),
    keys,
  }
  return handle(req, deps)
})
