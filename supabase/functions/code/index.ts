// Persona code endpoint: where a user's phone forwards the text of a message that holds
// a sign-in code. The welcome asks for the code through the dream function.
//
// Platform JWT checking is off for this function: a phone's automation carries no key.
// The check is the user's own forwarding token, looked up by its hash in the database
// (core.ts, signin_code_put). The database secret key never leaves this function.

import { createClient } from 'npm:@supabase/supabase-js@2'

import { handle } from './core.ts'

function databaseSecretKey(): string {
  const named = Deno.env.get('SUPABASE_SECRET_KEYS')
  if (named) {
    const keys = JSON.parse(named)
    if (typeof keys.default === 'string') return keys.default
  }
  throw new Error('no database secret key named default is available to this function')
}

Deno.serve((req: Request) =>
  handle(
    req,
    async (token, text) => {
      const admin = createClient(Deno.env.get('SUPABASE_URL')!, databaseSecretKey(), {
        auth: { persistSession: false, autoRefreshToken: false },
      })
      const { error } = await admin.rpc('signin_code_put', { p_token: token, p_text: text })
      if (error) throw new Error('refused') // the database's own words are not kept
    },
    (line) => console.error(line),
  )
)
