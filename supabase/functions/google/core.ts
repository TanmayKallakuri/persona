// Persona's Google sign-in, as plain functions with everything from outside handed in
// (the environment, the database call, fetch), so that core_test.ts can run them.
//
// Three doors:
//   GET  /google/start?state=...     the app opens this in the system browser. The state
//                                    was made by app_google_begin for the signed-in user.
//                                    The browser is sent on to Google.
//   GET  /google/callback?...        Google sends the browser back here. The code is
//                                    traded for tokens, server to server. The refresh
//                                    token goes into the Vault through
//                                    google_signin_answer, and the browser is sent back
//                                    to the app with a link code. Never a token.
//   POST /google  {op, ...}          the pipeline, with the ingest token. access_token
//                                    gives a short-lived access token for a user.
//
// Nothing here writes a token, a code or a state to a log, and no reply to the browser
// holds a token. A reply never repeats what Google said: it uses its own words.

export const AUTH_URL = 'https://accounts.google.com/o/oauth2/v2/auth'
export const TOKEN_URL = 'https://oauth2.googleapis.com/token'
export const REVOKE_URL = 'https://oauth2.googleapis.com/revoke'

// What one consent asks for. All of it is read only.
export const SCOPES = [
  'openid',
  'email',
  'profile',
  'https://www.googleapis.com/auth/calendar.events.readonly',
  'https://www.googleapis.com/auth/gmail.readonly',
]

export type RpcResult = { data: unknown; error: { message: string } | null }
export type Deps = {
  env: (name: string) => string | undefined
  rpc: (fn: string, args: Record<string, unknown>) => Promise<RpcResult>
  fetch: (input: string, init?: RequestInit) => Promise<Response>
}

const STATE = /^[0-9a-f]{64}$/
// The app's own address, as the database also checks it: never a web page.
const RETURN_TO = /^(exp|persona):\/\/[^\s?#]{1,200}$/
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' },
  })
}

function redirect(to: string): Response {
  return new Response(null, { status: 302, headers: { Location: to, 'Cache-Control': 'no-store' } })
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

// Back to the app. The address has no query of its own: that is checked here again.
function backToApp(returnTo: unknown, outcome: 'ok' | 'cancelled' | 'failed', code?: string): Response {
  if (typeof returnTo !== 'string' || !RETURN_TO.test(returnTo)) {
    return json(400, { error: 'this sign-in has no address to go back to' })
  }
  const query = new URLSearchParams({ google: outcome })
  if (code) query.set('code', code)
  return redirect(`${returnTo}?${query.toString()}`)
}

type Setup = { clientId: string; clientSecret: string; redirectUri: string }

function setup(deps: Deps): Setup | null {
  const clientId = deps.env('GOOGLE_CLIENT_ID') ?? ''
  const clientSecret = deps.env('GOOGLE_CLIENT_SECRET') ?? ''
  const base = (deps.env('SUPABASE_URL') ?? '').replace(/\/+$/, '')
  if (!clientId || !clientSecret || !base.startsWith('https://')) return null
  // Has to be, letter for letter, the address registered with the Google client.
  return { clientId, clientSecret, redirectUri: `${base}/functions/v1/google/callback` }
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

// What Google says about the account, from the ID token that came with the tokens. It
// came straight from Google's token address over TLS, so its signature is not checked.
function accountOf(idToken: unknown): { sub: string | null; email: string | null; name: string | null } {
  const nothing = { sub: null, email: null, name: null }
  if (typeof idToken !== 'string') return nothing
  const parts = idToken.split('.')
  if (parts.length !== 3) return nothing
  try {
    const padded = parts[1].replace(/-/g, '+').replace(/_/g, '/').padEnd(Math.ceil(parts[1].length / 4) * 4, '=')
    const bytes = Uint8Array.from(atob(padded), (letter) => letter.charCodeAt(0))
    const claims: unknown = JSON.parse(new TextDecoder().decode(bytes))
    if (!isObject(claims)) return nothing
    return {
      sub: typeof claims.sub === 'string' ? claims.sub : null,
      // An address Google has not confirmed is not shown as the account's.
      email: typeof claims.email === 'string' && claims.email_verified !== false ? claims.email : null,
      name: typeof claims.name === 'string' ? claims.name : null,
    }
  } catch {
    return nothing
  }
}

async function tokenRequest(deps: Deps, fields: Record<string, string>): Promise<{ ok: boolean; status: number; body: Record<string, unknown> }> {
  try {
    const response = await deps.fetch(TOKEN_URL, {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams(fields).toString(),
    })
    let body: unknown = null
    try {
      body = await response.json()
    } catch {
      body = null
    }
    return { ok: response.ok, status: response.status, body: isObject(body) ? body : {} }
  } catch {
    return { ok: false, status: 0, body: {} }
  }
}

// A token nobody will hold is taken back at Google. Best effort: nothing waits on it.
async function revoke(deps: Deps, token: string): Promise<void> {
  try {
    await deps.fetch(REVOKE_URL, {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams({ token }).toString(),
    })
  } catch {
    // Nothing to do: the token stays valid at Google until the user removes Persona there.
  }
}

async function start(url: URL, deps: Deps, config: Setup): Promise<Response> {
  const state = url.searchParams.get('state') ?? ''
  if (!STATE.test(state)) return json(400, { error: 'this sign-in is not waiting' })
  const waiting = await deps.rpc('google_signin_peek', { p_state: state })
  if (waiting.error) return json(400, { error: 'this sign-in is not waiting' })
  const query = new URLSearchParams({
    client_id: config.clientId,
    redirect_uri: config.redirectUri,
    response_type: 'code',
    scope: SCOPES.join(' '),
    // offline: a refresh token comes with the first trade. consent: it comes every time.
    access_type: 'offline',
    prompt: 'consent select_account',
    state,
  })
  return redirect(`${AUTH_URL}?${query.toString()}`)
}

async function callback(url: URL, deps: Deps, config: Setup): Promise<Response> {
  const state = url.searchParams.get('state') ?? ''
  if (!STATE.test(state)) return json(400, { error: 'this sign-in is not waiting' })
  const code = url.searchParams.get('code') ?? ''

  // The sign-in is ended and the app is told how. Used when nothing is to be kept.
  const end = async (outcome: 'cancelled' | 'failed'): Promise<Response> => {
    const over = await deps.rpc('google_signin_refused', { p_state: state })
    if (over.error || !isObject(over.data)) return json(400, { error: 'this sign-in is not waiting' })
    return backToApp(over.data.return_to, outcome)
  }

  // The user said no at Google, or Google sent an error and no code.
  if (url.searchParams.has('error') || !code) return end('cancelled')

  const traded = await tokenRequest(deps, {
    code,
    client_id: config.clientId,
    client_secret: config.clientSecret,
    redirect_uri: config.redirectUri,
    grant_type: 'authorization_code',
  })
  if (!traded.ok) return end('failed')
  const refresh = traded.body.refresh_token
  const access = traded.body.access_token
  const account = accountOf(traded.body.id_token)
  const scopes = typeof traded.body.scope === 'string' ? traded.body.scope.split(' ').filter(Boolean) : []
  if (typeof refresh !== 'string' || !refresh || !account.sub || scopes.length === 0) {
    // What came cannot be kept. Whatever token there is, is taken back.
    const held = typeof refresh === 'string' && refresh ? refresh : typeof access === 'string' ? access : ''
    if (held) await revoke(deps, held)
    return end('failed')
  }

  const kept = await deps.rpc('google_signin_answer', {
    p_state: state,
    p_sub: account.sub,
    p_email: account.email,
    p_name: account.name,
    p_scopes: scopes,
    p_refresh_token: refresh,
  })
  if (kept.error || !isObject(kept.data) || typeof kept.data.link_code !== 'string') {
    await revoke(deps, refresh)
    return json(400, { error: 'this sign-in is not waiting' })
  }
  return backToApp(kept.data.return_to, 'ok', kept.data.link_code)
}

async function pipeline(req: Request, deps: Deps, config: Setup): Promise<Response> {
  const expected = deps.env('INGEST_TOKEN')
  if (!expected) return json(503, { error: 'INGEST_TOKEN is not set for this function' })
  const given = req.headers.get('x-ingest-token') ?? ''
  if (!(await sameToken(given, expected))) return json(401, { error: 'invalid token' })

  let body: unknown
  try {
    body = await req.json()
  } catch {
    return json(400, { error: 'body must be JSON' })
  }
  if (!isObject(body)) return json(400, { error: 'body must be a JSON object' })
  if (body.op !== 'access_token') return json(400, { error: 'op must be access_token' })
  const user = body.user_id
  if (typeof user !== 'string' || !UUID.test(user)) return json(400, { error: 'user_id must be a UUID' })

  const held = await deps.rpc('google_refresh_token', { p_user_id: user })
  if (held.error || !isObject(held.data) || typeof held.data.refresh_token !== 'string') {
    return json(409, { error: 'not_connected' })
  }
  const fresh = await tokenRequest(deps, {
    client_id: config.clientId,
    client_secret: config.clientSecret,
    grant_type: 'refresh_token',
    refresh_token: held.data.refresh_token,
  })
  if (!fresh.ok) {
    // invalid_grant: the user took Persona's access away, or the token ran out. Any
    // other failure says nothing about the token.
    if (fresh.body.error === 'invalid_grant') {
      await deps.rpc('google_token_checked', { p_user_id: user, p_valid: false })
      return json(409, { error: 'needs_sign_in' })
    }
    return json(502, { error: 'Google did not give a token' })
  }
  const access = fresh.body.access_token
  if (typeof access !== 'string' || !access) return json(502, { error: 'Google did not give a token' })
  await deps.rpc('google_token_checked', { p_user_id: user, p_valid: true })
  return json(200, {
    access_token: access,
    expires_in: typeof fresh.body.expires_in === 'number' ? fresh.body.expires_in : null,
    scopes: Array.isArray(held.data.scopes) ? held.data.scopes : [],
  })
}

export async function handle(req: Request, deps: Deps): Promise<Response> {
  const url = new URL(req.url)
  const path = url.pathname.replace(/\/+$/, '')
  const door =
    req.method === 'GET' && path.endsWith('/google/start') ? 'start'
    : req.method === 'GET' && path.endsWith('/google/callback') ? 'callback'
    : req.method === 'POST' && path.endsWith('/google') ? 'pipeline'
    : null
  if (!door) return json(404, { error: 'not found' })

  const config = setup(deps)
  if (!config) return json(503, { error: 'Google is not set up for this function' })
  try {
    if (door === 'start') return await start(url, deps, config)
    if (door === 'callback') return await callback(url, deps, config)
    return await pipeline(req, deps, config)
  } catch {
    // The error itself may hold a token or a code: it is not passed on and not logged.
    return json(500, { error: 'the google function failed' })
  }
}
