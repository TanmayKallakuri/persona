// Persona's Plaid door, as plain functions with everything from outside handed in, so
// that core_test.ts can run them.
//
// Four doors:
//   GET  /plaid/start?state=...  the app opens this in the system browser. The state was
//                                made by app_plaid_begin for the signed-in user. Plaid
//                                makes a page for this user (Hosted Link) and the browser
//                                is sent on to it. The user picks the bank and signs in
//                                there. Persona never sees a bank password.
//   GET  /plaid/done?key=...     Plaid sends the browser back here when its page ends.
//                                The key was made at the start for this try and is taken
//                                once. Plaid is asked what happened on the page, and a
//                                bank that was connected is traded for its access token,
//                                which goes into the Vault and waits there. The browser
//                                is sent back to the app with a link code. Never a token.
//                                The bank is attached only when the app, signed in as the
//                                user who began, hands the code back (app_plaid_finish).
//   POST /plaid/webhook          Plaid says that something happened. The call is checked
//                                against Plaid's signature before anything of it is read:
//                                one that fails is refused. And nothing is done on the
//                                word of one that passes: Plaid is asked, at the next read.
//   POST /plaid  {op: sync}      the pipeline, with the ingest token. What Plaid says was
//                                added, changed and removed since the last read is asked
//                                for, and what was bought is kept as events. The access
//                                token stays here, and the pipeline is told counts.
//   POST /plaid  {op: forget}    the pipeline, with the ingest token. Plaid is told to
//                                remove each Item the database queued because its bank is
//                                gone from Persona. Then its token is deleted. Counts.
//
// A reply never repeats what Plaid said. When Plaid refuses a call, its own short error
// codes go to the function's log and its sentence never does: the sentence can repeat
// what was sent, the done address with its key among it. No token, key or link code is
// ever logged here. The platform keeps its own log of requests, with their addresses:
// for the done door that is the key, which is taken by then.

export type RpcResult = { data: unknown; error: { message: string } | null }
export type Deps = {
  env: (name: string) => string | undefined
  rpc: (fn: string, args: Record<string, unknown>) => Promise<RpcResult>
  fetch: (input: string, init?: RequestInit) => Promise<Response>
  // One line for the function's log.
  log: (line: string) => void
  // The time, in milliseconds.
  now: () => number
  // The keys Plaid signs its calls with, by key id, as Plaid gave them. Kept for as long
  // as the function's instance lives, so that Plaid is asked for a key once.
  keys: Map<string, PlaidKey>
  // The pause between two looks at Plaid, when a test sets it. Otherwise the clock.
  wait?: (ms: number) => Promise<void>
}

// A public key: it is no secret.
export type PlaidKey = { x: string; y: string; expired_at: number | null }

export const HOSTS: Record<string, string> = {
  sandbox: 'https://sandbox.plaid.com',
  production: 'https://production.plaid.com',
}
export const DAYS = 365
export const PAGE = 500
// 5,000 transactions a bank in one read. More than that is left for the next read.
export const MAX_PAGES = 10
// Plaid's own call is believed for five minutes after Plaid signed it.
export const WEBHOOK_SECONDS = 5 * 60
// Plaid signs with one key at a time, and two while it changes it.
export const MAX_KEYS = 10
// Plaid may know of the bank a moment after its page sent the browser on: at the done
// door it is asked up to this often, this far apart.
export const LOOKS = 5
export const WAIT_MS = 1000

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
const STATE = /^[0-9a-f]{64}$/
const LINK_TOKEN = /^link-[a-z]+-[0-9a-f-]{20,60}$/
// The app's own address, as the database also checks it (plaid_is_app_address): the
// built app's, or Expo Go's on the machine it runs on. Never a web page.
const RETURN_TO = /^(persona:\/\/bank|exp:\/\/(127\.0\.0\.1|localhost):[0-9]{2,5}\/--\/bank)$/
const TRANSACTION = /^[A-Za-z0-9_-]{10,80}$/
const DAY = /^\d{4}-\d{2}-\d{2}$/
// Money that was moved or paid back, and nothing bought.
const NOT_BOUGHT = ['TRANSFER_OUT', 'LOAN_PAYMENTS']

type Setup = { env: string; host: string; clientId: string; secret: string; site: string; webhook: string; done: string }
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

// Back to the app. The address has no query of its own: that is checked here again.
function backToApp(returnTo: string, outcome: 'ok' | 'cancelled' | 'failed', code?: string): Response {
  if (!RETURN_TO.test(returnTo)) return page(400, ENDED)
  const query = new URLSearchParams({ bank: outcome })
  if (code) query.set('code', code)
  return new Response(null, { status: 302, headers: { Location: `${returnTo}?${query.toString()}`, 'Cache-Control': 'no-store' } })
}

function setup(deps: Deps): Setup | null {
  // A value pasted into the secrets page often ends in a space or a line break.
  const env = (deps.env('PLAID_ENV') ?? '').trim()
  const clientId = (deps.env('PLAID_CLIENT_ID') ?? '').trim()
  const secret = (deps.env('PLAID_SECRET') ?? '').trim()
  const base = (deps.env('SUPABASE_URL') ?? '').replace(/\/+$/, '')
  if (!Object.hasOwn(HOSTS, env) || !clientId || !secret || !base.startsWith('https://')) return null
  return {
    env,
    host: HOSTS[env],
    clientId,
    secret,
    // Plaid's test bank gets a line of its own: made-up spending is never mixed with real.
    site: env === 'production' ? 'plaid' : 'plaid_sandbox',
    webhook: `${base}/functions/v1/plaid/webhook`,
    done: `${base}/functions/v1/plaid/done`,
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
  let answer: { ok: boolean; status: number; body: Record<string, unknown> } | null = null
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
    answer = { ok: response.ok, status: response.status, body: isObject(body) ? body : {} }
  } catch {
    answer = null
  }
  if (!answer) {
    deps.log(`plaid ${path}: no reply`)
    return { ok: false, body: {} }
  }
  if (!answer.ok) deps.log(refusal(config, path, answer.status, answer.body))
  return { ok: answer.ok, body: answer.body }
}

// Why Plaid refused a call, for the log: its own short codes, which are fixed words of
// Plaid's, and never its sentence.
function refusal(config: Setup, path: string, status: number, reply: Record<string, unknown>): string {
  const keys = [config.secret.toLowerCase(), config.clientId.toLowerCase()]
  // A code is one of Plaid's words in capitals. A key that happens to look like one is not.
  const code = (value: unknown) =>
    typeof value === 'string' && /^[A-Z][A-Z0-9_]{1,59}$/.test(value) && !keys.includes(value.toLowerCase()) ? value : 'unknown'
  return `plaid ${path}: ${status} ${code(reply.error_type)} ${code(reply.error_code)}`
}

async function start(url: URL, deps: Deps, config: Setup): Promise<Response> {
  const state = url.searchParams.get('state') ?? ''
  if (!STATE.test(state)) return page(400, ENDED)
  const who = await deps.rpc('plaid_link_peek', { p_state: state })
  if (who.error || typeof who.data !== 'string' || !UUID.test(who.data)) return page(400, ENDED)
  // The key of the address Plaid sends the browser to when its page ends. It is made
  // here, the database keeps its hash, and the one who began is never told it.
  const key = Array.from(crypto.getRandomValues(new Uint8Array(32)), (byte) => byte.toString(16).padStart(2, '0')).join('')
  const made = await plaid(deps, config, '/link/token/create', {
    client_name: 'Persona',
    language: 'en',
    country_codes: ['US'],
    user: { client_user_id: who.data },
    products: ['transactions'],
    transactions: { days_requested: DAYS },
    webhook: config.webhook,
    // With this, Plaid answers with the address of a page of its own, and sends the
    // browser to ours when that page ends.
    hosted_link: { completion_redirect_uri: `${config.done}?key=${key}` },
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
  // The browser is sent on to this address: it has to be Plaid's, and written in letters
  // an address can be sent on in.
  if ((host !== 'plaid.com' && !host.endsWith('.plaid.com')) || !/^[\x21-\x7e]+$/.test(to)) {
    deps.log('plaid start: the page address is not one of Plaid\'s')
    return page(502, BROKEN)
  }
  const kept = await deps.rpc('plaid_link_begin', { p_user_id: who.data, p_link_token: token, p_key: key })
  if (kept.error) {
    deps.log('plaid start: the page was not kept')
    return page(502, BROKEN)
  }
  // Another request for this start address was first: its page is the one that is held,
  // and what happened on this one could never be kept. The browser is not sent there.
  if (kept.data === false) return page(400, ENDED)
  return new Response(null, { status: 302, headers: { Location: to, 'Cache-Control': 'no-store' } })
}

// The bank that was connected on a Plaid page, asked of Plaid itself. While Plaid names
// none it is asked again, a few times. Null: none, the page was left before a bank was
// connected.
async function bankOf(deps: Deps, config: Setup, linkToken: string): Promise<{ token: string; institution: string | null } | 'failed' | null> {
  const wait = deps.wait ?? ((ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms)))
  for (let look = 1; ; look++) {
    const got = await plaid(deps, config, '/link/token/get', { link_token: linkToken })
    if (!got.ok) return 'failed'
    for (const session of list(got.body.link_sessions)) {
      const results = isObject(session) && isObject(session.results) ? session.results.item_add_results : null
      for (const result of list(results)) {
        if (!isObject(result) || typeof result.public_token !== 'string') continue
        const institution = isObject(result.institution) && typeof result.institution.name === 'string' ? result.institution.name : null
        // One bank a try: the first Plaid names.
        return { token: result.public_token, institution }
      }
    }
    if (look === LOOKS) return null
    await wait(WAIT_MS)
  }
}

// Plaid's page ended and sent the browser here. The key is taken once, so whoever comes
// with it again finds nothing: one arrival, and a bank connected on the page after its
// last look at Plaid is never kept. A bank that was connected is traded for its access token,
// which goes into the Vault and waits for the app: the browser goes back to the app with
// a link code, and nothing is attached here.
async function done(url: URL, deps: Deps, config: Setup): Promise<Response> {
  const key = url.searchParams.get('key') ?? ''
  if (!STATE.test(key)) return page(400, ENDED)
  const back = await deps.rpc('plaid_link_back', { p_key: key })
  if (back.error || !isObject(back.data)) return page(400, ENDED)
  const { link_token: linkToken, return_to: returnTo } = back.data
  if (typeof linkToken !== 'string' || !LINK_TOKEN.test(linkToken)) return page(400, ENDED)
  if (typeof returnTo !== 'string' || !RETURN_TO.test(returnTo)) return page(400, ENDED)

  // The try is ended and the app is told how. Used when nothing is to be kept.
  const end = async (outcome: 'cancelled' | 'failed'): Promise<Response> => {
    await deps.rpc('plaid_link_refused', { p_key: key })
    return backToApp(returnTo, outcome)
  }

  const bank = await bankOf(deps, config, linkToken)
  if (bank === 'failed') return end('failed')
  if (!bank) return end('cancelled')
  const traded = await plaid(deps, config, '/item/public_token/exchange', { public_token: bank.token })
  const access = traded.body.access_token
  const item = traded.body.item_id
  if (!traded.ok || typeof access !== 'string' || typeof item !== 'string') return end('failed')
  const kept = await deps.rpc('plaid_link_answer', {
    p_key: key,
    p_item_id: item,
    p_access_token: access,
    p_institution: bank.institution,
  })
  if (kept.error || !isObject(kept.data) || typeof kept.data.link_code !== 'string') {
    // A token nobody holds is taken back at Plaid.
    await plaid(deps, config, '/item/remove', { access_token: access })
    deps.log('plaid: a bank was not kept')
    return end('failed')
  }
  return backToApp(returnTo, 'ok', kept.data.link_code)
}

function fromBase64Url(text: string): ArrayBuffer | null {
  if (!/^[A-Za-z0-9_-]+$/.test(text)) return null
  try {
    const plain = atob(text.replace(/-/g, '+').replace(/_/g, '/'))
    const bytes = new Uint8Array(plain.length)
    for (let i = 0; i < plain.length; i++) bytes[i] = plain.charCodeAt(i)
    return bytes.buffer
  } catch {
    return null
  }
}

function jsonOf(part: string): Record<string, unknown> | null {
  const bytes = fromBase64Url(part)
  if (!bytes) return null
  try {
    const value: unknown = JSON.parse(new TextDecoder().decode(bytes))
    return isObject(value) ? value : null
  } catch {
    return null
  }
}

// Whether a call to the webhook door is Plaid's own, as Plaid's page on verifying a
// webhook says to check it (plaid.com/docs/api/webhooks/webhook-verification). The
// header Plaid-Verification holds a signed token (a JWT). It has to be signed with
// ES256, by the key Plaid itself names for the token's key id, no more than five minutes
// ago, and it has to hold the SHA-256 of this very body. Plaid is asked for a key once:
// it is kept by its id while the instance lives. And Plaid is asked for nothing when the
// token is not a well-formed ES256 token.
async function fromPlaid(deps: Deps, config: Setup, token: string, body: ArrayBuffer): Promise<boolean> {
  const parts = token.split('.')
  if (parts.length !== 3) return false
  const header = jsonOf(parts[0])
  const claims = jsonOf(parts[1])
  const signature = fromBase64Url(parts[2])
  // An ES256 signature is 64 bytes.
  if (!header || !claims || !signature || signature.byteLength !== 64) return false
  // Only this way of signing. A token that names another one, or none, is not looked at.
  if (header.alg !== 'ES256') return false
  const kid = header.kid
  if (typeof kid !== 'string' || !/^[A-Za-z0-9_-]{1,100}$/.test(kid)) return false
  // What costs nothing is looked at first: when it was signed, and for which body. Signed
  // no more than five minutes ago, and not at a time that is still to come (a minute is
  // allowed for two clocks that differ).
  const now = deps.now() / 1000
  const at = claims.iat
  if (typeof at !== 'number' || !Number.isFinite(at) || now - at > WEBHOOK_SECONDS || at - now > 60) return false
  const claimed = claims.request_body_sha256
  if (typeof claimed !== 'string') return false
  const hash = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', body)), (byte) => byte.toString(16).padStart(2, '0')).join('')
  if (!(await sameToken(claimed, hash))) return false
  // Then the signature, with the key Plaid gave for this key id. Plaid is asked only for
  // a key that is not held yet. A key Plaid has ended is not used and not held.
  let key = deps.keys.get(kid)
  if (!key) {
    const got = await plaid(deps, config, '/webhook_verification_key/get', { key_id: kid })
    const given = got.body.key
    if (!got.ok || !isObject(given)) return false
    if (given.kty !== 'EC' || given.crv !== 'P-256' || typeof given.x !== 'string' || typeof given.y !== 'string') return false
    key = { x: given.x, y: given.y, expired_at: typeof given.expired_at === 'number' ? given.expired_at : null }
    if (key.expired_at === null || key.expired_at > now) {
      if (deps.keys.size >= MAX_KEYS) deps.keys.clear()
      deps.keys.set(kid, key)
    }
  }
  if (key.expired_at !== null && key.expired_at <= now) {
    deps.keys.delete(kid)
    return false
  }
  try {
    const publicKey = await crypto.subtle.importKey(
      'jwk', { kty: 'EC', crv: 'P-256', x: key.x, y: key.y }, { name: 'ECDSA', namedCurve: 'P-256' }, false, ['verify'],
    )
    return await crypto.subtle.verify(
      { name: 'ECDSA', hash: 'SHA-256' }, publicKey, signature, new TextEncoder().encode(`${parts[0]}.${parts[1]}`),
    )
  } catch {
    return false
  }
}

// Plaid's call when something happened. It is checked first: a call that is not shown
// to be Plaid's is refused, and nothing of its body is read. And nothing is done on the
// word of one that is Plaid's: a bank is kept when the browser comes back from Plaid's
// page, attached when the app hands back the link code, and read when the pipeline asks
// Plaid. Plaid is told 200.
async function webhook(req: Request, deps: Deps, config: Setup): Promise<Response> {
  const body = await req.arrayBuffer()
  const token = req.headers.get('plaid-verification') ?? ''
  if (!(await fromPlaid(deps, config, token, body))) return json(401, { error: 'not verified' })
  return json(200, {})
}

function words(value: unknown): string | null {
  if (typeof value !== 'string') return null
  // deno-lint-ignore no-control-regex
  const clean = value.replace(/[\u0000-\u001f\u007f]/g, ' ').replace(/\p{Cs}/gu, ' ').replace(/\s+/g, ' ').trim()
  // Cut by whole characters: half of one (of an emoji) is a text the database refuses.
  return Array.from(clean).slice(0, 200).join('').trim() || null
}

// One of Plaid's own words (FOOD_AND_DRINK, in store). Anything else is left out.
function label(value: unknown, most: number): string | null {
  return typeof value === 'string' && value.length <= most && /^[A-Za-z0-9_ ]+$/.test(value) ? value : null
}

// A day that is on the calendar (30 February is not) and that the database has room for.
function realDay(day: string): boolean {
  const midnight = new Date(`${day}T00:00:00Z`)
  return !Number.isNaN(midnight.getTime()) && midnight.toISOString().slice(0, 10) === day && day >= '1970-01-01' && day <= '2100-12-31'
}

// A moment written in full, with its time zone: without one it would be read in the zone
// of the machine.
const MOMENT = /^(\d{4}-\d{2}-\d{2})T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,9})?)?(?:Z|[+-]\d{2}:\d{2})$/
function realMoment(at: unknown): at is string {
  if (typeof at !== 'string') return false
  const written = MOMENT.exec(at)
  return written !== null && realDay(written[1]) && !Number.isNaN(Date.parse(at))
}

// One transaction as an event, or null when nothing was bought with it.
export function eventOf(tx: unknown): Record<string, unknown> | null {
  if (!isObject(tx) || tx.pending === true) return null
  const id = tx.transaction_id
  const amount = tx.amount
  const day = tx.date
  if (typeof id !== 'string' || !TRANSACTION.test(id)) return null
  // Plaid counts money out as more than zero. Money in (pay, a refund) is not kept.
  // And an amount the events table has no room for is not kept: one such row would have
  // the whole batch refused, and the bank with it, at every read.
  if (typeof amount !== 'number' || !Number.isFinite(amount) || amount <= 0 || amount >= 1e9) return null
  if (typeof day !== 'string' || !DAY.test(day) || !realDay(day)) return null
  const category = isObject(tx.personal_finance_category) ? tx.personal_finance_category : {}
  const primary = label(category.primary, 60)
  if (primary && NOT_BOUGHT.includes(primary)) return null
  // The time of the purchase where the bank gives one, else the day.
  const moment = [tx.authorized_datetime, tx.datetime].find(realMoment)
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
      detail: label(category.detailed, 80),
      channel: label(tx.payment_channel, 20),
    },
    raw_ref: `plaid:${id}`,
  }
}

async function sync(deps: Deps, config: Setup, user: string): Promise<Response> {
  const held = await deps.rpc('plaid_items_held', { p_user_id: user })
  if (held.error || !Array.isArray(held.data)) return json(502, { error: 'the banks were not read' })
  if (held.data.length === 0) return json(409, { error: 'not_connected' })
  // A bank that cannot be read does not stop the others: it is counted and passed over.
  const told = { banks: 0, failed: 0, seen: 0, kept: 0, new: 0, changed: 0, removed: 0, cut_short: false }
  bank: for (const row of held.data) {
    if (!isObject(row) || typeof row.item_id !== 'string' || typeof row.access_token !== 'string') {
      deps.log('plaid sync: a bank has no token')
      told.failed++
      continue
    }
    // All pages of a bank are read before anything is kept, and the cursor is kept last.
    // A read that breaks off changes nothing and the next one starts where this one did,
    // which is what Plaid asks for when its data changes between two pages.
    let cursor = typeof row.cursor === 'string' ? row.cursor : ''
    // What Plaid says of each transaction, by its id, and the last word counts: the
    // event that is to be kept for it, or null when it is to be gone.
    const said = new Map<string, Record<string, unknown> | null>()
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
        told.failed++
        continue bank
      }
      const added = list(got.body.added)
      const modified = list(got.body.modified)
      const removed = list(got.body.removed)
      seen += added.length + modified.length + removed.length
      for (const tx of added) {
        const event = eventOf(tx)
        if (event) said.set(String(event.item_ref), event)
      }
      // A changed transaction changes its event. One with which nothing is bought any
      // more (the money came back, or it is a transfer now) takes its event with it.
      for (const tx of modified) {
        const id = isObject(tx) ? tx.transaction_id : null
        if (typeof id === 'string' && TRANSACTION.test(id)) said.set(id, eventOf(tx))
      }
      for (const tx of removed) {
        const id = isObject(tx) ? tx.transaction_id : null
        if (typeof id === 'string' && TRANSACTION.test(id)) said.set(id, null)
      }
      cursor = got.body.next_cursor
      if (got.body.has_more !== true) break
    }
    const events = [...said.values()].filter((event) => event !== null)
    const gone = [...said].filter(([, event]) => event === null).map(([id]) => id)
    const counted = { new: 0, changed: 0, removed: 0 }
    for (let from = 0; from < Math.max(events.length, gone.length); from += PAGE) {
      const stored = await deps.rpc('plaid_events_keep', {
        p_user_id: user,
        p_site: config.site,
        p_item_id: row.item_id,
        p_events: events.slice(from, from + PAGE),
        p_removed: gone.slice(from, from + PAGE),
      })
      const counts = stored.data
      if (stored.error || !isObject(counts) || typeof counts.inserted !== 'number' || typeof counts.changed !== 'number' || typeof counts.removed !== 'number') {
        // What was kept before stays, and the cursor does not move: the next read takes
        // this bank up from where this one began, and nothing is kept twice.
        deps.log('plaid sync: the transactions of a bank were not kept')
        told.failed++
        continue bank
      }
      counted.new += counts.inserted
      counted.changed += counts.changed
      counted.removed += counts.removed
    }
    const marked = await deps.rpc('plaid_synced', { p_user_id: user, p_item_id: row.item_id, p_cursor: cursor })
    if (marked.error) {
      told.failed++
      continue bank
    }
    told.banks++
    told.seen += seen
    told.kept += events.length
    told.new += counted.new
    told.changed += counted.changed
    told.removed += counted.removed
  }
  // With no bank read at all, the read failed. Why is in the log: Plaid refused, or the
  // database did.
  if (told.banks === 0 && told.failed > 0) return json(502, { error: 'no bank could be read', ...told })
  return json(200, told)
}

// Plaid is told to remove each Item the database queued: a bank whose account was
// deleted, or one of a try nobody finished. The queue names them, never the caller. When
// Plaid has removed the Item, or no longer knows it, its token is deleted from the Vault
// with the queue's row. One that Plaid did not remove stays queued for the next call.
async function forget(deps: Deps, config: Setup): Promise<Response> {
  const held = await deps.rpc('plaid_removals_held', { p_env: config.env })
  if (held.error || !Array.isArray(held.data)) return json(502, { error: 'the queue was not read' })
  const told = { queued: held.data.length, removed: 0, gone: 0, failed: 0 }
  for (const row of held.data) {
    if (!isObject(row) || typeof row.id !== 'number' || typeof row.access_token !== 'string') {
      told.failed++
      continue
    }
    const asked = await plaid(deps, config, '/item/remove', { access_token: row.access_token })
    // Plaid's word for an Item it no longer has: removed before, or the user took it away.
    const gone = !asked.ok && asked.body.error_code === 'ITEM_NOT_FOUND'
    if (!asked.ok && !gone) {
      told.failed++
      continue
    }
    const done = await deps.rpc('plaid_removal_done', { p_id: row.id })
    if (done.error || done.data !== true) {
      // Gone at Plaid, and still queued: the next call finds it gone there.
      told.failed++
      continue
    }
    if (gone) told.gone++
    else told.removed++
  }
  return json(200, told)
}

export async function handle(req: Request, deps: Deps): Promise<Response> {
  const url = new URL(req.url)
  const path = url.pathname.replace(/\/+$/, '')
  const door =
    req.method === 'GET' && path.endsWith('/plaid/start') ? 'start'
    : req.method === 'GET' && path.endsWith('/plaid/done') ? 'done'
    : req.method === 'POST' && path.endsWith('/plaid/webhook') ? 'webhook'
    : req.method === 'POST' && path.endsWith('/plaid') ? 'pipeline'
    : null
  if (!door) return json(404, { error: 'not found' })
  const config = setup(deps)
  const browser = door === 'start' || door === 'done'
  if (!config) return browser ? page(503, BROKEN) : json(503, { error: 'Plaid is not set up for this function' })
  try {
    if (door === 'start') return await start(url, deps, config)
    if (door === 'done') return await done(url, deps, config)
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
    if (body.op === 'forget') return await forget(deps, config)
    if (body.op !== 'sync') return json(400, { error: 'op must be sync or forget' })
    const user = body.user_id
    if (typeof user !== 'string' || !UUID.test(user)) return json(400, { error: 'user_id must be a UUID' })
    return await sync(deps, config, user)
  } catch {
    // The error itself may hold a token: it is not passed on and not logged. That it
    // happened is.
    deps.log(`plaid ${door}: the function failed`)
    return browser ? page(500, BROKEN) : json(500, { error: 'the plaid function failed' })
  }
}
