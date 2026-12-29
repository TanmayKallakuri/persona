// Persona's GitHub connection, as plain functions with everything from outside handed in
// (the environment, the database call, fetch), so that core_test.ts can run them.
//
// Three doors, as in the google function:
//   GET  /github/start?state=...     the app opens this in the system browser. The state was
//                                    made by app_github_begin for the signed-in user. The
//                                    browser is sent on to GitHub.
//   GET  /github/callback?...        GitHub sends the browser back here. The code is traded
//                                    for a token, server to server, with the proof key of
//                                    this sign-in. The token goes into the Vault through
//                                    github_signin_answer, and the browser goes back to
//                                    the app with a link code. Never a token.
//   POST /github  {op: "read", ...}  the pipeline, with the ingest token. Reads the user's
//                                    stars and own projects here and answers with counts.
//
// Persona asks for no scope: such a token reads what is public and changes nothing. A token
// that came with one all the same is given back. Reading sends GET requests only.
//
// This code writes no token, code or state to a log, and a reply never repeats what GitHub
// said: it uses its own words.

export const AUTH_URL = 'https://github.com/login/oauth/authorize'
export const TOKEN_URL = 'https://github.com/login/oauth/access_token'
export const API = 'https://api.github.com'
export const API_VERSION = '2026-03-10'
// One page of each list, the newest first: a dream takes a hundred stars and a hundred
// projects at most. What an earlier read kept stays.
export const PAGE = 100

export type RpcResult = { data: unknown; error: { message: string } | null }
export type Deps = {
  env: (name: string) => string | undefined
  rpc: (fn: string, args: Record<string, unknown>) => Promise<RpcResult>
  fetch: (input: string, init?: RequestInit) => Promise<Response>
}

const STATE = /^[0-9a-f]{64}$/
const CHALLENGE = /^[A-Za-z0-9_-]{43}$/
// The app's own address, as the database also checks it (github_is_app_address).
const RETURN_TO = /^(persona:\/\/github|exp:\/\/(127\.0\.0\.1|localhost):[0-9]{2,5}\/--\/github)$/
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
const MOMENT = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,9})?(Z|[+-]\d{2}:\d{2})$/

const ENDED = 'This sign-in has ended. Go back to Persona and try again.'
const BROKEN = 'GitHub could not be connected just now. Go back to Persona and try again.'

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' },
  })
}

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

type Setup = { clientId: string; clientSecret: string; redirectUri: string }

function setup(deps: Deps): Setup | null {
  const clientId = deps.env('GITHUB_CLIENT_ID') ?? ''
  const clientSecret = deps.env('GITHUB_CLIENT_SECRET') ?? ''
  const base = (deps.env('SUPABASE_URL') ?? '').replace(/\/+$/, '')
  if (!clientId || !clientSecret || !base.startsWith('https://')) return null
  // Has to be, letter for letter, the callback address of the GitHub OAuth app.
  return { clientId, clientSecret, redirectUri: `${base}/functions/v1/github/callback` }
}

// One GET to GitHub's API with the user's token. The status is 0 when no answer came.
async function get(deps: Deps, token: string, path: string, accept = 'application/vnd.github+json'): Promise<{ status: number; body: unknown }> {
  try {
    const response = await deps.fetch(`${API}${path}`, {
      method: 'GET',
      headers: {
        Accept: accept, Authorization: `Bearer ${token}`, 'X-GitHub-Api-Version': API_VERSION, 'User-Agent': 'persona-app',
      },
    })
    return { status: response.status, body: response.ok ? await response.json() : null }
  } catch {
    return { status: 0, body: null }
  }
}

// A token nobody will hold is ended at GitHub. Best effort: nothing waits on it.
async function revoke(deps: Deps, config: Setup, token: string): Promise<void> {
  try {
    await deps.fetch(`${API}/applications/${encodeURIComponent(config.clientId)}/token`, {
      method: 'DELETE',
      headers: {
        Accept: 'application/vnd.github+json', 'X-GitHub-Api-Version': API_VERSION, 'User-Agent': 'persona-app',
        Authorization: `Basic ${btoa(`${config.clientId}:${config.clientSecret}`)}`,
      },
      body: JSON.stringify({ access_token: token }),
    })
  } catch {
    // Nothing to do: the token stays valid at GitHub until the user removes Persona there.
  }
}

// ---------------------------------------------------------------------------------------
// Signing in.

type Waiting = { challenge: string; verifier: string; returnTo: string }

// The sign-in a state names, while it waits for GitHub's answer. The verifier never leaves
// the backend but for GitHub's token address.
async function waitingFor(deps: Deps, state: string): Promise<Waiting | null> {
  if (!STATE.test(state)) return null
  const found = await deps.rpc('github_signin_peek', { p_state: state })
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
  // No scope is named: that is the read-only one (what is public).
  const query = new URLSearchParams({
    client_id: config.clientId,
    redirect_uri: config.redirectUri,
    state,
    code_challenge: waiting.challenge,
    code_challenge_method: 'S256',
    prompt: 'select_account',
  })
  return redirect(`${AUTH_URL}?${query.toString()}`)
}

async function callback(url: URL, deps: Deps, config: Setup): Promise<Response> {
  const state = url.searchParams.get('state') ?? ''
  const waiting = await waitingFor(deps, state)
  if (!waiting) return page(400, ENDED)

  // The sign-in is over with nothing kept, and the app is told how.
  const end = async (outcome: 'cancelled' | 'failed', token?: unknown): Promise<Response> => {
    if (typeof token === 'string' && token) await revoke(deps, config, token)
    await deps.rpc('github_signin_refused', { p_state: state })
    return redirect(`${waiting.returnTo}?github=${outcome}`)
  }

  if (url.searchParams.get('error') === 'access_denied') return end('cancelled')
  const code = url.searchParams.get('code') ?? ''
  if (!code) return end('failed')

  let traded: unknown = null
  try {
    const response = await deps.fetch(TOKEN_URL, {
      method: 'POST',
      headers: { Accept: 'application/json', 'Content-Type': 'application/x-www-form-urlencoded', 'User-Agent': 'persona-app' },
      body: new URLSearchParams({
        client_id: config.clientId, client_secret: config.clientSecret, code,
        redirect_uri: config.redirectUri, code_verifier: waiting.verifier,
      }).toString(),
    })
    traded = await response.json() // GitHub answers a refused code with 200 and an error
  } catch {
    traded = null
  }
  const token = isObject(traded) ? traded.access_token : null
  if (typeof token !== 'string' || !token) return end('failed')
  // A token that can do more than read what is public is not one Persona keeps.
  const scope = isObject(traded) ? traded.scope : null
  if (typeof scope === 'string' && scope.trim() !== '') return end('failed', token)

  const me = await get(deps, token, '/user')
  if (!isObject(me.body)) return end('failed', token)
  const kept = await deps.rpc('github_signin_answer', {
    p_state: state, p_id: me.body.id, p_login: me.body.login, p_token: token,
  })
  if (kept.error || !isObject(kept.data) || typeof kept.data.link_code !== 'string') return end('failed', token)
  return redirect(`${waiting.returnTo}?${new URLSearchParams({ github: 'ok', code: kept.data.link_code }).toString()}`)
}

// ---------------------------------------------------------------------------------------
// Reading.

export type Item = { ref: string; name: string; at: string }

// A line of a stranger's text as it is kept: no control character, no link, no address.
function plain(value: unknown, longest: number): string {
  if (typeof value !== 'string') return ''
  const words = Array.from(value.slice(0, 1000)).map((letter) => (/[\p{C}\s]/u.test(letter) ? ' ' : letter)).join('')
    .split(' ').filter((word) => word && !/:\/\/|^www\.|@.+\./i.test(word)).join(' ')
  return Array.from(words).slice(0, longest).join('').trim()
}

// One project as one line: what the person did with it, its name, its language and topics,
// and what it says of itself. Never its owner: that is another person's name. Null: it is
// not one to keep. What is not public is never kept, whatever GitHub sends.
export function toItem(repo: unknown, at: unknown, did: 'starred' | 'made'): Item | null {
  if (!isObject(repo) || repo.private !== false || !Number.isSafeInteger(repo.id)) return null
  if (typeof at !== 'string' || !MOMENT.test(at) || !Number.isFinite(Date.parse(at))) return null
  if (did === 'made' && repo.fork !== false) return null // a copy of somebody else's
  const title = plain(repo.name, 60)
  if (!title) return null
  const topics = Array.isArray(repo.topics) ? repo.topics.slice(0, 4).map((topic) => plain(topic, 30)) : []
  const about = [plain(repo.language, 30), ...topics].filter(Boolean).join(', ')
  const says = plain(repo.description, 200)
  return {
    ref: `${did === 'made' ? 'repo' : 'star'}:${repo.id}`,
    name: `${did} ${title}${about ? ` (${about})` : ''}${says ? `: ${says}` : ''}`,
    at,
  }
}

async function read(deps: Deps, user: string): Promise<Response> {
  const held = await deps.rpc('github_token', { p_user_id: user })
  if (held.error || !isObject(held.data) || typeof held.data.token !== 'string') return json(409, { error: 'not_connected' })
  const { token, token_secret: connection } = held.data
  const [stars, repos] = await Promise.all([
    // With this media type each entry is the project and when it was starred.
    get(deps, token as string, `/user/starred?sort=created&direction=desc&per_page=${PAGE}`, 'application/vnd.github.star+json'),
    get(deps, token as string, `/user/repos?visibility=public&affiliation=owner&sort=created&direction=desc&per_page=${PAGE}`),
  ])
  if (stars.status === 401 || repos.status === 401) {
    await deps.rpc('github_token_refused', { p_user_id: user, p_token_secret: connection })
    return json(409, { error: 'needs_sign_in' })
  }
  if (!Array.isArray(stars.body) || !Array.isArray(repos.body)) return json(502, { error: 'GitHub did not answer' })

  const starred = stars.body.map((entry) => (isObject(entry) ? toItem(entry.repo, entry.starred_at, 'starred') : null))
  const made = repos.body.map((repo) => (isObject(repo) ? toItem(repo, repo.created_at, 'made') : null))
  // A full page may be cut off. How far back it reached is then the last entry's moment.
  // When that moment cannot be read, nothing says how far, and nothing may be taken away.
  const reached = (list: unknown[], key: string): string | null => {
    if (list.length < PAGE) return null
    const last = list[list.length - 1]
    const at = isObject(last) ? last[key] : null
    return typeof at === 'string' && MOMENT.test(at) ? at : 'infinity'
  }
  const items = new Map([...starred, ...made].filter((item) => item !== null).map((item) => [item.ref, item]))
  const kept = await deps.rpc('github_items_keep', {
    p_user_id: user,
    p_token_secret: connection,
    p_items: [...items.values()],
    p_stars_from: reached(stars.body, 'starred_at'),
    p_repos_from: reached(repos.body, 'created_at'),
  })
  if (kept.error || !isObject(kept.data) || typeof kept.data.new !== 'number') return json(502, { error: 'the read was not kept' })
  return json(200, {
    starred: starred.filter(Boolean).length, made: made.filter(Boolean).length, new: kept.data.new,
  })
}

async function pipeline(req: Request, deps: Deps): Promise<Response> {
  const expected = deps.env('INGEST_TOKEN')
  if (!expected) return json(503, { error: 'INGEST_TOKEN is not set for this function' })
  if (!(await sameToken(req.headers.get('x-ingest-token') ?? '', expected))) return json(401, { error: 'invalid token' })
  let body: unknown
  try {
    body = await req.json()
  } catch {
    return json(400, { error: 'body must be JSON' })
  }
  if (!isObject(body) || body.op !== 'read') return json(400, { error: 'op must be read' })
  if (typeof body.user_id !== 'string' || !UUID.test(body.user_id)) return json(400, { error: 'user_id must be a UUID' })
  return await read(deps, body.user_id)
}

export async function handle(req: Request, deps: Deps): Promise<Response> {
  const url = new URL(req.url)
  const path = url.pathname.replace(/\/+$/, '')
  const door =
    req.method === 'GET' && path.endsWith('/github/start') ? 'start'
    : req.method === 'GET' && path.endsWith('/github/callback') ? 'callback'
    : req.method === 'POST' && path.endsWith('/github') ? 'pipeline'
    : null
  if (!door) return json(404, { error: 'not found' })
  try {
    if (door === 'pipeline') return await pipeline(req, deps)
    const config = setup(deps)
    if (!config) return page(503, BROKEN)
    return door === 'start' ? await start(url, deps, config) : await callback(url, deps, config)
  } catch {
    // The error itself may hold a token or a code: it is not passed on and not logged.
    return door === 'pipeline' ? json(500, { error: 'the github function failed' }) : page(500, BROKEN)
  }
}
