// Persona's Plaid door, as plain functions with everything from outside handed in, so
// that core_test.ts can run them.
//
// Three doors:
//   GET  /plaid/start?state=...  the app opens this in the system browser. The state was
//                                made by app_plaid_begin for the signed-in user. Plaid
//                                makes a page for this user (Hosted Link) and the browser
//                                is sent on to it. The user picks the bank and signs in
//                                there. Persona never sees a bank password.
//   POST /plaid/webhook          Plaid says that a page was finished. Nothing it says is
//                                taken on its word: for a link token this backend holds,
//                                Plaid is asked what happened, and a bank that was
//                                connected is traded for its access token, which goes
//                                into the Vault.
//   POST /plaid  {op: sync}      the pipeline, with the ingest token. The transactions
//                                since the last read are asked for and what was bought is
//                                written as events. The access token stays here, and the
//                                pipeline is told counts.
//
// A reply never repeats what Plaid said. When Plaid refuses a call, its own short error
// codes go to the function's log, and for the call that makes a page also its sentence,
// with anything shaped like a token or a key taken out. No token is ever logged.

export type RpcResult = { data: unknown; error: { message: string } | null }
export type Deps = {
  env: (name: string) => string | undefined
  rpc: (fn: string, args: Record<string, unknown>) => Promise<RpcResult>
  fetch: (input: string, init?: RequestInit) => Promise<Response>
  // One line for the function's log.
  log: (line: string) => void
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
const STATE = /^[0-9a-f]{64}$/
const LINK_TOKEN = /^link-[a-z]+-[0-9a-f-]{20,60}$/
const TRANSACTION = /^[A-Za-z0-9_-]{10,80}$/
const DAY = /^\d{4}-\d{2}-\d{2}$/
// Money that was moved or paid back, and nothing bought.
const NOT_BOUGHT = ['TRANSFER_OUT', 'LOAN_PAYMENTS']

type Setup = { host: string; clientId: string; secret: string; site: string; webhook: string }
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

// What the browser shows when a bank cannot be connected. Plain words: the platform
// serves a function's page as plain text.
const ENDED = 'This has ended. Go back to Persona and try again.'
const BROKEN = 'The bank could not be connected just now. Go back to Persona and try again.'

function page(status: number, words: string): Response {
  return new Response(words, {
    status,
    headers: { 'Content-Type': 'text/plain; charset=utf-8', 'Cache-Control': 'no-store' },
  })
}

function setup(deps: Deps): Setup | null {
  // A value pasted into the secrets page often ends in a space or a line break.
  const env = (deps.env('PLAID_ENV') ?? '').trim()
  const clientId = (deps.env('PLAID_CLIENT_ID') ?? '').trim()
  const secret = (deps.env('PLAID_SECRET') ?? '').trim()
  const base = (deps.env('SUPABASE_URL') ?? '').replace(/\/+$/, '')
  if (!HOSTS[env] || !clientId || !secret || !base.startsWith('https://')) return null
  return {
    host: HOSTS[env],
    clientId,
    secret,
    // Plaid's test bank gets a line of its own: made-up spending is never mixed with real.
    site: env === 'production' ? 'plaid' : 'plaid_sandbox',
    webhook: `${base}/functions/v1/plaid/webhook`,
  }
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
    const reply = isObject(body) ? body : {}
    if (!response.ok) deps.log(refusal(config, path, response.status, reply))
    return { ok: response.ok, body: reply }
  } catch {
    deps.log(`plaid ${path}: no reply`)
    return { ok: false, body: {} }
  }
}

// Why Plaid refused a call, for the log: its own short codes, which are fixed words of
// Plaid's. Its sentence is added only for the call that makes a page, where no token is
// in play, and even there anything shaped like a token, and the two keys, are taken out.
function refusal(config: Setup, path: string, status: number, reply: Record<string, unknown>): string {
  const code = (value: unknown) => (typeof value === 'string' && /^[A-Z0-9_]{1,60}$/.test(value) ? value : 'unknown')
  let line = `plaid ${path}: ${status} ${code(reply.error_type)} ${code(reply.error_code)}`
  if (path === '/link/token/create' && typeof reply.error_message === 'string') {
    const said = reply.error_message
      .split(config.secret).join('[key]')
      .split(config.clientId).join('[key]')
      .replace(/\b(?:access|public|link|processor)-[a-z]+-[A-Za-z0-9-]{8,}/gi, '[token]')
      .replace(/[^\x20-\x7e]/g, ' ')
      .slice(0, 300)
    line += ` ${said}`
  }
  return line
}

async function start(url: URL, deps: Deps, config: Setup): Promise<Response> {
  const state = url.searchParams.get('state') ?? ''
  if (!STATE.test(state)) return page(400, ENDED)
  const who = await deps.rpc('plaid_link_peek', { p_state: state })
  if (who.error || typeof who.data !== 'string' || !UUID.test(who.data)) return page(400, ENDED)
  const made = await plaid(deps, config, '/link/token/create', {
    client_name: 'Persona',
    language: 'en',
    country_codes: ['US'],
    user: { client_user_id: who.data },
    products: ['transactions'],
    transactions: { days_requested: DAYS },
    webhook: config.webhook,
    // With this, Plaid answers with the address of a page of its own.
    hosted_link: {},
  })
  const token = made.body.link_token
  const to = made.body.hosted_link_url
  if (!made.ok) return page(502, BROKEN)
  if (typeof token !== 'string' || !LINK_TOKEN.test(token) || typeof to !== 'string') {
    const held = typeof token !== 'string' ? 'no link token' : LINK_TOKEN.test(token) ? 'a link token' : 'a link token of another shape'
    deps.log(`plaid start: the reply holds ${held} and ${typeof to === 'string' ? 'a page address' : 'no page address'}`)
    return page(502, BROKEN)
  }
  let host = ''
  try {
    const parsed = new URL(to)
    host = parsed.protocol === 'https:' ? parsed.hostname : ''
  } catch {
    host = ''
  }
  // The browser is sent on to this address: it has to be Plaid's.
  if (host !== 'plaid.com' && !host.endsWith('.plaid.com')) {
    deps.log('plaid start: the page address is not one of Plaid\'s')
    return page(502, BROKEN)
  }
  const kept = await deps.rpc('plaid_link_begin', { p_user_id: who.data, p_link_token: token })
  if (kept.error) {
    deps.log('plaid start: the page was not kept')
    return page(502, BROKEN)
  }
  return new Response(null, { status: 302, headers: { Location: to, 'Cache-Control': 'no-store' } })
}

// What happened on a user's Plaid page, asked of Plaid itself. A bank that was connected
// is traded for its access token, and the token goes into the Vault. Gives the number of
// banks kept.
async function complete(deps: Deps, config: Setup, user: string, linkToken: string): Promise<number> {
  const got = await plaid(deps, config, '/link/token/get', { link_token: linkToken })
  if (!got.ok) return 0
  const found: { token: string; institution: string | null }[] = []
  for (const session of list(got.body.link_sessions)) {
    const results = isObject(session) && isObject(session.results) ? session.results.item_add_results : null
    for (const result of list(results)) {
      if (!isObject(result) || typeof result.public_token !== 'string') continue
      const institution = isObject(result.institution) && typeof result.institution.name === 'string' ? result.institution.name : null
      found.push({ token: result.public_token, institution })
    }
  }
  // None: the page was closed before a bank was connected. The try stays as it is.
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
  return connected
}

// Plaid's call when a page was finished. It is a nudge and no more: the body is believed
// only as far as naming a link token this backend already holds. Plaid is always told 200.
async function webhook(req: Request, deps: Deps, config: Setup): Promise<Response> {
  let body: unknown = null
  try {
    body = await req.json()
  } catch {
    body = null
  }
  if (isObject(body) && body.webhook_type === 'LINK' && body.webhook_code === 'SESSION_FINISHED') {
    const token = body.link_token
    if (typeof token === 'string' && LINK_TOKEN.test(token)) {
      const who = await deps.rpc('plaid_link_user', { p_link_token: token })
      if (!who.error && typeof who.data === 'string' && UUID.test(who.data)) await complete(deps, config, who.data, token)
    }
  }
  return json(200, {})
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
  // A page the user finished whose nudge from Plaid never came is taken up here.
  const waiting = await deps.rpc('plaid_link_held', { p_user_id: user })
  if (!waiting.error && typeof waiting.data === 'string' && LINK_TOKEN.test(waiting.data)) {
    await complete(deps, config, user, waiting.data)
  }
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
  const url = new URL(req.url)
  const path = url.pathname.replace(/\/+$/, '')
  const door =
    req.method === 'GET' && path.endsWith('/plaid/start') ? 'start'
    : req.method === 'POST' && path.endsWith('/plaid/webhook') ? 'webhook'
    : req.method === 'POST' && path.endsWith('/plaid') ? 'pipeline'
    : null
  if (!door) return json(404, { error: 'not found' })
  const config = setup(deps)
  if (!config) return door === 'start' ? page(503, BROKEN) : json(503, { error: 'Plaid is not set up for this function' })
  try {
    if (door === 'start') return await start(url, deps, config)
    if (door === 'webhook') return await webhook(req, deps, config)

    const expected = deps.env('INGEST_TOKEN')
    if (!expected) return json(503, { error: 'INGEST_TOKEN is not set for this function' })
    if (!(await sameToken(req.headers.get('x-ingest-token') ?? '', expected))) return json(401, { error: 'invalid token' })
    let body: unknown
    try {
      body = await req.json()
    } catch {
      return json(400, { error: 'body must be JSON' })
    }
    if (!isObject(body)) return json(400, { error: 'body must be a JSON object' })
    if (body.op !== 'sync') return json(400, { error: 'op must be sync' })
    const user = body.user_id
    if (typeof user !== 'string' || !UUID.test(user)) return json(400, { error: 'user_id must be a UUID' })
    return await sync(deps, config, user)
  } catch {
    // The error itself may hold a token: it is not passed on and not logged.
    return door === 'start' ? page(500, BROKEN) : json(door === 'webhook' ? 200 : 500, door === 'webhook' ? {} : { error: 'the plaid function failed' })
  }
}
