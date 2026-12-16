// Persona's Google sign-in, as plain functions with everything from outside handed in
// (the environment, the database call, fetch), so that core_test.ts can run them.
//
// Three doors:
//   GET  /google/start?state=...     the app opens this in the system browser. The state
//                                    was made by app_google_begin for the signed-in user.
//                                    The browser is sent on to Google.
//   GET  /google/callback?...        Google sends the browser back here. The code is
//                                    traded for tokens, server to server, with the
//                                    proof key of this sign-in. The refresh token goes
//                                    into the Vault through google_signin_answer, and
//                                    the browser is sent back to the app with a link
//                                    code. Never a token.
//   POST /google  {op, ...}          the pipeline, with the ingest token. access_token
//                                    gives a short-lived access token for a user.
//                                    read_calendar reads the user's calendar here and
//                                    answers with counts (calendar.ts). read_mail
//                                    reads one page of the user's mail (mail.ts).
//                                    Every read answers in one shape: how much is
//                                    kept, of when, and the cursor for the next page.
//
// This code writes no token, code or state to a log, and no reply to the browser holds a
// token. A reply never repeats what Google said: it uses its own words. The platform
// keeps its own log of requests, with their addresses: for the callback that is the
// state and Google's code, which is used once and is traded by then.

import { CALENDAR_SCOPE, readCalendar } from './calendar.ts'
import { CURSOR, MAIL_SCOPE, readMailPage, skipList } from './mail.ts'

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
  // The time, when a test sets it. Otherwise the clock.
  now?: () => Date
}

const STATE = /^[0-9a-f]{64}$/
const CHALLENGE = /^[A-Za-z0-9_-]{43}$/
// The app's own address, as the database also checks it (google_is_app_address): the
// built app's, or Expo Go's on the machine it runs on. Never a web page, and never a
// host somebody else could be.
const RETURN_TO = /^(persona:\/\/google|exp:\/\/(127\.0\.0\.1|localhost):[0-9]{2,5}\/--\/google)$/
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' },
  })
}

// What the browser shows when there is no app to send it back to. Plain words: the
// platform serves a function's page as plain text.
const ENDED = 'This sign-in has ended. Go back to Persona and try again.'
const BROKEN = 'Google could not be connected just now. Go back to Persona and try again.'

function page(status: number, words: string): Response {
  return new Response(words, {
    status,
    headers: { 'Content-Type': 'text/plain; charset=utf-8', 'Cache-Control': 'no-store' },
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
  if (typeof returnTo !== 'string' || !RETURN_TO.test(returnTo)) return page(400, ENDED)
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
      email: typeof claims.email === 'string' && claims.email_verified === true ? claims.email : null,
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

type Waiting = { challenge: string; verifier: string; returnTo: string }

// The sign-in a state names, while it waits for Google's answer: where the browser goes
// back to, and the two halves of its proof key. The verifier never leaves the backend.
async function waitingFor(deps: Deps, state: string): Promise<Waiting | null> {
  if (!STATE.test(state)) return null
  const found = await deps.rpc('google_signin_peek', { p_state: state })
  if (found.error || !isObject(found.data)) return null
  const { challenge, verifier, return_to: returnTo } = found.data
  if (typeof challenge !== 'string' || !CHALLENGE.test(challenge)) return null
  if (typeof verifier !== 'string' || !STATE.test(verifier)) return null
  if (typeof returnTo !== 'string' || !RETURN_TO.test(returnTo)) return null
  return { challenge, verifier, returnTo }
}

async function start(url: URL, deps: Deps, config: Setup): Promise<Response> {
  const state = url.searchParams.get('state') ?? ''
  const waiting = await waitingFor(deps, state)
  if (!waiting) return page(400, ENDED)
  const query = new URLSearchParams({
    client_id: config.clientId,
    redirect_uri: config.redirectUri,
    response_type: 'code',
    scope: SCOPES.join(' '),
    // offline: a refresh token comes with the first trade. consent: it comes every time.
    access_type: 'offline',
    prompt: 'consent select_account',
    state,
    // The proof key (PKCE). Google trades the code only for the verifier that belongs to
    // this challenge, so a code from one sign-in is of no use in another.
    code_challenge: waiting.challenge,
    code_challenge_method: 'S256',
  })
  return redirect(`${AUTH_URL}?${query.toString()}`)
}

async function callback(url: URL, deps: Deps, config: Setup): Promise<Response> {
  const state = url.searchParams.get('state') ?? ''
  const waiting = await waitingFor(deps, state)
  if (!waiting) return page(400, ENDED)
  const code = url.searchParams.get('code') ?? ''

  // The sign-in is ended and the app is told how. Used when nothing is to be kept.
  const end = async (outcome: 'cancelled' | 'failed'): Promise<Response> => {
    await deps.rpc('google_signin_refused', { p_state: state })
    return backToApp(waiting.returnTo, outcome)
  }

  // The user said no at Google, or Google sent an error and no code.
  if (url.searchParams.has('error') || !code) return end('cancelled')

  const traded = await tokenRequest(deps, {
    code,
    client_id: config.clientId,
    client_secret: config.clientSecret,
    redirect_uri: config.redirectUri,
    grant_type: 'authorization_code',
    code_verifier: waiting.verifier,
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
    return end('failed')
  }
  return backToApp(waiting.returnTo, 'ok', kept.data.link_code)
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
  if (body.op !== 'access_token' && body.op !== 'read_calendar' && body.op !== 'read_mail') {
    return json(400, { error: 'op must be access_token, read_calendar or read_mail' })
  }
  const reads = body.op !== 'access_token'
  const user = body.user_id
  if (typeof user !== 'string' || !UUID.test(user)) return json(400, { error: 'user_id must be a UUID' })
  // The mail is read a page at a time: a later page names the read it belongs to and
  // the cursor the last reply gave. Both, or neither for the first page.
  const readId = body.read_id ?? null
  const next = body.next ?? null
  if (body.op === 'read_mail') {
    if (readId !== null && (typeof readId !== 'string' || !UUID.test(readId))) return json(400, { error: 'read_id must be a UUID' })
    if (next !== null && (typeof next !== 'string' || !CURSOR.test(next))) return json(400, { error: 'next must be a cursor a reply named' })
    if ((readId === null) !== (next === null)) return json(400, { error: 'read_id and next come together' })
  }

  const held = await deps.rpc('google_refresh_token', { p_user_id: user })
  if (held.error || !isObject(held.data) || typeof held.data.refresh_token !== 'string') {
    return json(409, { error: 'not_connected' })
  }
  const scopes: unknown[] = Array.isArray(held.data.scopes) ? held.data.scopes : []
  // Asked for before Google is: what the user did not agree to is not read.
  if (body.op === 'read_calendar' && !scopes.includes(CALENDAR_SCOPE)) {
    return json(409, { error: 'calendar_not_granted' })
  }
  if (body.op === 'read_mail' && !scopes.includes(MAIL_SCOPE)) {
    return json(409, { error: 'mail_not_granted' })
  }
  // Which connection the token is: a read is kept only for the one it was made with.
  const connection = held.data.token_secret
  if (reads && (typeof connection !== 'string' || !UUID.test(connection))) {
    return json(502, { error: body.op === 'read_mail' ? 'the mail was not kept' : 'the calendar was not kept' })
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

  if (body.op === 'read_calendar') {
    // The access token stays here. The pipeline is told how much was kept, and of when.
    const read = await readCalendar(deps, access, user, connection as string)
    if (!read.ok) {
      return json(502, { error: read.error === 'not_kept' ? 'the calendar was not kept' : 'Google did not give the calendar' })
    }
    // A calendar is read in one call: there is no next page.
    return json(200, { kept: read.events, from: read.from, to: read.to, cut_short: read.cutShort, next: null })
  }
  if (body.op === 'read_mail') {
    const page = await readMailPage(
      deps, access, user, connection as string,
      { readId: readId as string | null, next: next as string | null },
      skipList(deps.env('GMAIL_SKIP_DOMAINS')),
    )
    if (!page.ok) {
      if (page.error === 'bad_request') return json(400, { error: 'read_id and next come together' })
      // Another read of this user's mail began: this one has nothing more to do.
      if (page.error === 'replaced') return json(409, { error: 'read_replaced' })
      return json(502, { error: page.error === 'not_kept' ? 'the mail was not kept' : 'Google did not give the mail' })
    }
    return json(200, { read_id: page.readId, kept: page.kept, from: page.from, to: page.to, cut_short: page.cutShort, next: page.next })
  }
  return json(200, {
    access_token: access,
    expires_in: typeof fresh.body.expires_in === 'number' ? fresh.body.expires_in : null,
    scopes,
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

  // A person is looking at what start and callback answer with. The pipeline reads JSON.
  const config = setup(deps)
  if (!config) {
    return door === 'pipeline' ? json(503, { error: 'Google is not set up for this function' }) : page(503, BROKEN)
  }
  try {
    if (door === 'start') return await start(url, deps, config)
    if (door === 'callback') return await callback(url, deps, config)
    return await pipeline(req, deps, config)
  } catch {
    // The error itself may hold a token or a code: it is not passed on and not logged.
    return door === 'pipeline' ? json(500, { error: 'the google function failed' }) : page(500, BROKEN)
  }
}
