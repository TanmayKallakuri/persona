// Persona's Plaid door, as plain functions with everything from outside handed in, so
// that core_test.ts can run them.
//
// One address, POST /plaid {op}:
//   begin   the app, as the signed-in user. Plaid makes a page for this user (Hosted
//           Link) and the app is told its address. The user picks the bank and signs in
//           there, on Plaid's page. Persona never sees a bank password.
//   finish  the app, as the same user, when the page is closed. Plaid is asked what
//           happened on the page. A bank that was connected is traded for its access
//           token, which goes into the Vault.
//   sync    the pipeline, with the ingest token. The transactions since the last read are
//           asked for and what was bought is written as events. The access token stays
//           here, and the pipeline is told counts.
//
// This code writes no token to a log, and a reply never repeats what Plaid said.

export type RpcResult = { data: unknown; error: { message: string } | null }
export type Deps = {
  env: (name: string) => string | undefined
  rpc: (fn: string, args: Record<string, unknown>) => Promise<RpcResult>
  fetch: (input: string, init?: RequestInit) => Promise<Response>
  // The user a session token of the app belongs to, or null.
  userOf: (token: string) => Promise<string | null>
}

export const HOSTS: Record<string, string> = {
  sandbox: 'https://sandbox.plaid.com',
  production: 'https://production.plaid.com',
}
export const DAYS = 365
export const PAGE = 500
// 5,000 transactions a bank in one read. More than that is left for the next read.
export const MAX_PAGES = 10

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
const TRANSACTION = /^[A-Za-z0-9_-]{10,80}$/
const DAY = /^\d{4}-\d{2}-\d{2}$/
// Money that was moved or paid back, and nothing bought.
const NOT_BOUGHT = ['TRANSFER_OUT', 'LOAN_PAYMENTS']

type Setup = { host: string; clientId: string; secret: string; site: string }
type Plaid = { ok: boolean; body: Record<string, unknown> }

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' },
  })
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function list(value: unknown): unknown[] {
  return Array.isArray(value) ? value : []
}

function setup(deps: Deps): Setup | null {
  const env = deps.env('PLAID_ENV') ?? ''
  const clientId = deps.env('PLAID_CLIENT_ID') ?? ''
  const secret = deps.env('PLAID_SECRET') ?? ''
  if (!HOSTS[env] || !clientId || !secret) return null
  // Plaid's test bank gets a line of its own: made-up spending is never mixed with real.
  return { host: HOSTS[env], clientId, secret, site: env === 'production' ? 'plaid' : 'plaid_sandbox' }
}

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

async function plaid(deps: Deps, config: Setup, path: string, fields: Record<string, unknown>): Promise<Plaid> {
  try {
    const response = await deps.fetch(config.host + path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ client_id: config.clientId, secret: config.secret, ...fields }),
    })
    let body: unknown = null
    try {
      body = await response.json()
    } catch {
      body = null
    }
    return { ok: response.ok, body: isObject(body) ? body : {} }
  } catch {
    return { ok: false, body: {} }
  }
}

async function begin(deps: Deps, config: Setup, user: string): Promise<Response> {
  const made = await plaid(deps, config, '/link/token/create', {
    client_name: 'Persona',
    language: 'en',
    country_codes: ['US'],
    user: { client_user_id: user },
    products: ['transactions'],
    transactions: { days_requested: DAYS },
    // With this, Plaid answers with the address of a page of its own.
    hosted_link: {},
  })
  const token = made.body.link_token
  const url = made.body.hosted_link_url
  if (!made.ok || typeof token !== 'string' || typeof url !== 'string') return json(502, { error: 'Plaid did not start' })
  let host = ''
  try {
    const parsed = new URL(url)
    host = parsed.protocol === 'https:' ? parsed.hostname : ''
  } catch {
    host = ''
  }
  // The app opens this address: it has to be Plaid's.
  if (host !== 'plaid.com' && !host.endsWith('.plaid.com')) return json(502, { error: 'Plaid did not start' })
  const kept = await deps.rpc('plaid_link_begin', { p_user_id: user, p_link_token: token })
  if (kept.error) return json(502, { error: 'Plaid did not start' })
  return json(200, { url })
}

async function finish(deps: Deps, config: Setup, user: string): Promise<Response> {
  const held = await deps.rpc('plaid_link_held', { p_user_id: user })
  if (held.error || typeof held.data !== 'string' || !held.data) return json(409, { error: 'no_link' })
  const got = await plaid(deps, config, '/link/token/get', { link_token: held.data })
  if (!got.ok) return json(502, { error: 'Plaid did not answer' })
  const found: { token: string; institution: string | null }[] = []
  for (const session of list(got.body.link_sessions)) {
    const results = isObject(session) && isObject(session.results) ? session.results.item_add_results : null
    for (const result of list(results)) {
      if (!isObject(result) || typeof result.public_token !== 'string') continue
      const institution = isObject(result.institution) && typeof result.institution.name === 'string' ? result.institution.name : null
      found.push({ token: result.public_token, institution })
    }
  }
  // Nothing yet: the page was closed before a bank was connected. The link stays.
  let connected = 0
  for (const one of found.slice(0, 5)) {
    const traded = await plaid(deps, config, '/item/public_token/exchange', { public_token: one.token })
    const access = traded.body.access_token
    const item = traded.body.item_id
    if (!traded.ok || typeof access !== 'string' || typeof item !== 'string') continue
    const kept = await deps.rpc('plaid_item_keep', {
      p_user_id: user,
      p_item_id: item,
      p_access_token: access,
      p_institution: one.institution,
    })
    if (kept.error) {
      // A token nobody holds is taken back at Plaid.
      await plaid(deps, config, '/item/remove', { access_token: access })
      continue
    }
    connected++
  }
  return json(200, { connected })
}

function words(value: unknown): string | null {
  if (typeof value !== 'string') return null
  // deno-lint-ignore no-control-regex
  const clean = value.replace(/[\u0000-\u001f\u007f]/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 200)
  return clean || null
}

// One transaction as an event, or null when nothing was bought with it.
export function eventOf(tx: unknown): Record<string, unknown> | null {
  if (!isObject(tx) || tx.pending === true) return null
  const id = tx.transaction_id
  const amount = tx.amount
  const day = tx.date
  if (typeof id !== 'string' || !TRANSACTION.test(id)) return null
  // Plaid counts money out as more than zero. Money in (pay, a refund) is not kept.
  if (typeof amount !== 'number' || !Number.isFinite(amount) || amount <= 0) return null
  if (typeof day !== 'string' || !DAY.test(day) || Number.isNaN(Date.parse(`${day}T00:00:00Z`))) return null
  const category = isObject(tx.personal_finance_category) ? tx.personal_finance_category : {}
  const primary = typeof category.primary === 'string' ? category.primary.slice(0, 60) : null
  if (primary && NOT_BOUGHT.includes(primary)) return null
  // The time of the purchase where the bank gives one, else the day.
  const moment = [tx.authorized_datetime, tx.datetime].find((at) => typeof at === 'string' && !Number.isNaN(Date.parse(at)))
  const currency = typeof tx.iso_currency_code === 'string' && /^[A-Z]{3}$/.test(tx.iso_currency_code) ? tx.iso_currency_code : null
  return {
    collector: 'api',
    type: 'purchased',
    occurred_at: typeof moment === 'string' ? new Date(moment).toISOString() : `${day}T00:00:00Z`,
    item_ref: id,
    merchant: words(tx.merchant_name) ?? words(tx.name),
    category: primary,
    amount,
    currency,
    payload: {
      description: words(tx.name),
      detail: typeof category.detailed === 'string' ? category.detailed.slice(0, 80) : null,
      channel: typeof tx.payment_channel === 'string' ? tx.payment_channel.slice(0, 20) : null,
    },
    raw_ref: `plaid:${id}`,
  }
}

async function sync(deps: Deps, config: Setup, user: string): Promise<Response> {
  const held = await deps.rpc('plaid_items_held', { p_user_id: user })
  if (held.error || !Array.isArray(held.data)) return json(502, { error: 'the banks were not read' })
  if (held.data.length === 0) return json(409, { error: 'not_connected' })
  const told = { banks: 0, seen: 0, kept: 0, new: 0, cut_short: false }
  for (const row of held.data) {
    if (!isObject(row) || typeof row.item_id !== 'string' || typeof row.access_token !== 'string') continue
    // All pages of a bank are read before anything is kept, and the cursor is kept last.
    // A read that breaks off changes nothing and the next one starts where this one did,
    // which is what Plaid asks for when its data changes between two pages.
    let cursor = typeof row.cursor === 'string' ? row.cursor : ''
    const events: Record<string, unknown>[] = []
    let seen = 0
    for (let page = 0; ; page++) {
      if (page === MAX_PAGES) {
        told.cut_short = true
        break
      }
      const got = await plaid(deps, config, '/transactions/sync', {
        access_token: row.access_token,
        count: PAGE,
        ...(cursor ? { cursor } : {}),
      })
      if (!got.ok || typeof got.body.next_cursor !== 'string') {
        return json(502, { error: 'Plaid did not give the transactions', ...told })
      }
      const added = list(got.body.added)
      seen += added.length
      for (const tx of added) {
        const event = eventOf(tx)
        if (event) events.push(event)
      }
      cursor = got.body.next_cursor
      if (got.body.has_more !== true) break
    }
    for (let from = 0; from < events.length; from += PAGE) {
      const stored = await deps.rpc('ingest_events', {
        p_user_id: user,
        p_site: config.site,
        p_run_id: null,
        p_events: events.slice(from, from + PAGE),
      })
      const counts = list(stored.data)[0]
      if (stored.error || !isObject(counts) || typeof counts.inserted !== 'number') {
        return json(502, { error: 'the transactions were not kept', ...told })
      }
      told.new += counts.inserted
    }
    const marked = await deps.rpc('plaid_synced', { p_user_id: user, p_item_id: row.item_id, p_cursor: cursor })
    if (marked.error) return json(502, { error: 'the transactions were not kept', ...told })
    told.banks++
    told.seen += seen
    told.kept += events.length
  }
  return json(200, told)
}

export async function handle(req: Request, deps: Deps): Promise<Response> {
  const path = new URL(req.url).pathname.replace(/\/+$/, '')
  if (req.method !== 'POST' || !path.endsWith('/plaid')) return json(404, { error: 'not found' })
  const config = setup(deps)
  if (!config) return json(503, { error: 'Plaid is not set up for this function' })
  try {
    let body: unknown
    try {
      body = await req.json()
    } catch {
      return json(400, { error: 'body must be JSON' })
    }
    if (!isObject(body)) return json(400, { error: 'body must be a JSON object' })

    if (body.op === 'sync') {
      const expected = deps.env('INGEST_TOKEN')
      if (!expected) return json(503, { error: 'INGEST_TOKEN is not set for this function' })
      if (!(await sameToken(req.headers.get('x-ingest-token') ?? '', expected))) return json(401, { error: 'invalid token' })
      const user = body.user_id
      if (typeof user !== 'string' || !UUID.test(user)) return json(400, { error: 'user_id must be a UUID' })
      return await sync(deps, config, user)
    }
    if (body.op === 'begin' || body.op === 'finish') {
      // The app's doors: the user is whoever the session token belongs to, never a name
      // the caller gives.
      const bearer = (req.headers.get('authorization') ?? '').match(/^Bearer ([A-Za-z0-9._-]{20,4000})$/)
      const user = bearer ? await deps.userOf(bearer[1]) : null
      if (!user || !UUID.test(user)) return json(401, { error: 'sign in first' })
      return body.op === 'begin' ? await begin(deps, config, user) : await finish(deps, config, user)
    }
    return json(400, { error: 'op must be begin, finish or sync' })
  } catch {
    // The error itself may hold a token: it is not passed on and not logged.
    return json(500, { error: 'the plaid function failed' })
  }
}
