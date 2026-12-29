// Persona github endpoint: the one place GitHub's sign-in comes back to, and the one place
// a GitHub token is used.
//
// Platform JWT checking is off for this function: a browser that GitHub sends back carries
// no key. Each door does its own check (see core.ts): the browser's doors go by a state that
// app_github_begin made for a signed-in user, and the pipeline's door by the shared
// INGEST_TOKEN. The database secret key and the GitHub client secret never leave this
// function. core.ts holds the steps; this file hands it the real environment, database and
// fetch.

import { createClient } from 'npm:@supabase/supabase-js@2'

import { type Deps, handle } from './core.ts'

function databaseSecretKey(): string {
  const named = Deno.env.get('SUPABASE_SECRET_KEYS')
  if (named) {
    const keys = JSON.parse(named)
    if (typeof keys.default === 'string') return keys.default
  }
  throw new Error('no database secret key named default is available to this function')
}

Deno.serve((req: Request) => {
  const deps: Deps = {
    env: (name) => Deno.env.get(name),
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
