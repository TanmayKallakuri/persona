// Tests for core.ts. Run by hand:
//
//     deno test supabase/functions/plaid/core_test.ts
//
// No network and no database: the environment, the database call, fetch and the session
// check are stand-ins.

import { type Deps, eventOf, handle, HOSTS, type RpcResult } from './core.ts'

const ADDRESS = 'https://project.supabase.co/functions/v1/plaid'
const USER = '0b0e6f0a-1c2d-4e3f-8a9b-0c1d2e3f4a5b'
const INGEST = 'ingest-token-that-must-not-leak'
const SECRET = 'plaid-secret-that-must-not-leak'
const ACCESS = 'access-sandbox-that-must-not-leak-0001'
const SESSION = 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.session-token-of-the-app'
const LINK = 'link-sandbox-af1a0311-da53-4636-b754-dd15cc058176'
const PAGE_URL = 'https://secure.plaid.com/hl/lp9o97618r1r6p93oon62nr025950ro4s3'

function equal(actual: unknown, expected: unknown, what = ''): void {
  const a = JSON.stringify(actual)
  const e = JSON.stringify(expected)
  if (a !== e) throw new Error(`${what}: got ${a}, expected ${e}`)
}

type Asked = { path: string; body: Record<string, unknown> }
type Answer = { status?: number; body: unknown }
type Setting = {
  env?: Record<string, string | undefined>
  plaid?: (path: string, body: Record<string, unknown>) => Answer
  rpc?: (fn: string, args: Record<string, unknown>) => RpcResult
  user?: string | null
}

function world(setting: Setting = {}) {
  const asked: Asked[] = []
  const rpcs: { fn: string; args: Record<string, unknown> }[] = []
  const sessions: string[] = []
  const env: Record<string, string | undefined> = {
    PLAID_ENV: 'sandbox', PLAID_CLIENT_ID: 'client-id', PLAID_SECRET: SECRET, INGEST_TOKEN: INGEST, ...setting.env,
  }
  const deps: Deps = {
    env: (name) => env[name],
    rpc: (fn, args) => {
      rpcs.push({ fn, args })
      return Promise.resolve(setting.rpc ? setting.rpc(fn, args) : { data: null, error: null })
    },
    fetch: (input, init) => {
      const url = new URL(input)
      const body = JSON.parse(String(init?.body))
      if (init?.method !== 'POST' || url.origin !== HOSTS[env.PLAID_ENV ?? '']) throw new Error(`not Plaid: ${input}`)
      asked.push({ path: url.pathname, body })
      const answer = setting.plaid ? setting.plaid(url.pathname, body) : { body: {} }
      return Promise.resolve(new Response(JSON.stringify(answer.body), { status: answer.status ?? 200 }))
    },
    userOf: (token) => {
      sessions.push(token)
      return Promise.resolve(setting.user === undefined ? USER : setting.user)
    },
  }
  const post = async (body: unknown, headers: Record<string, string> = {}, address = ADDRESS) => {
    const response = await handle(new Request(address, { method: 'POST', headers, body: JSON.stringify(body) }), deps)
    const text = await response.text()
    for (const hidden of [SECRET, ACCESS, INGEST, LINK]) {
      if (text.includes(hidden)) throw new Error(`a reply holds ${hidden}`)
    }
    return { status: response.status, body: JSON.parse(text) }
  }
  const app = (op: string) => post({ op }, { authorization: `Bearer ${SESSION}` })
  const pipeline = (user: unknown = USER, token = INGEST) => post({ op: 'sync', user_id: user }, { 'x-ingest-token': token })
  return { asked, rpcs, sessions, post, app, pipeline }
}

function bought(id: string, more: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    transaction_id: id, pending: false, amount: 12.5, date: '2026-12-01', iso_currency_code: 'USD',
    name: 'SQ *BLUE BOTTLE', merchant_name: 'Blue Bottle Coffee', payment_channel: 'in store',
    personal_finance_category: { primary: 'FOOD_AND_DRINK', detailed: 'FOOD_AND_DRINK_COFFEE' },
    account_id: 'an-account-id-that-is-not-kept', ...more,
  }
}

Deno.test('begin makes a page at Plaid for the signed-in user and tells the app its address', async () => {
  const w = world({ plaid: () => ({ body: { link_token: LINK, hosted_link_url: PAGE_URL } }) })
  equal(await w.app('begin'), { status: 200, body: { url: PAGE_URL } })
  equal(w.sessions, [SESSION])
  equal(w.asked, [{
    path: '/link/token/create',
    body: {
      client_id: 'client-id', secret: SECRET, client_name: 'Persona', language: 'en', country_codes: ['US'],
      user: { client_user_id: USER }, products: ['transactions'], transactions: { days_requested: 365 }, hosted_link: {},
    },
  }])
  equal(w.rpcs, [{ fn: 'plaid_link_begin', args: { p_user_id: USER, p_link_token: LINK } }])
})

Deno.test('the app doors want a session token, and the user is never a name the caller gives', async () => {
  const tries: Record<string, string>[] = [{}, { authorization: 'Bearer short' }, { authorization: SESSION }, { 'x-ingest-token': INGEST }]
  for (const headers of tries) {
    const w = world()
    equal(await w.post({ op: 'begin', user_id: USER }, headers), { status: 401, body: { error: 'sign in first' } })
    equal([w.asked, w.rpcs], [[], []])
  }
  const stranger = world({ user: null })
  equal((await stranger.app('finish')).status, 401)
  equal([stranger.asked, stranger.rpcs], [[], []])
})

Deno.test('begin gives the app no address that is not Plaids, and keeps nothing then', async () => {
  for (const url of ['https://plaid.com.evil.example/hl/x', 'http://secure.plaid.com/hl/x', 'persona://x', 7, undefined]) {
    const w = world({ plaid: () => ({ body: { link_token: LINK, hosted_link_url: url } }) })
    equal(await w.app('begin'), { status: 502, body: { error: 'Plaid did not start' } })
    equal(w.rpcs, [])
  }
  const refused = world({ plaid: () => ({ status: 400, body: { error_code: 'INVALID_API_KEYS', error_message: SECRET } }) })
  equal(await refused.app('begin'), { status: 502, body: { error: 'Plaid did not start' } })
})

Deno.test('finish trades a connected bank for its token and puts the token in the Vault', async () => {
  const w = world({
    rpc: (fn) => ({ data: fn === 'plaid_link_held' ? LINK : null, error: null }),
    plaid: (path) =>
      path === '/link/token/get'
        ? { body: { link_sessions: [{ results: { item_add_results: [{ public_token: 'public-sandbox-1', institution: { name: 'First Platypus Bank' } }] } }, { results: null }] } }
        : { body: { access_token: ACCESS, item_id: 'item-0001' } },
  })
  equal(await w.app('finish'), { status: 200, body: { connected: 1 } })
  equal(w.asked.map((call) => call.path), ['/link/token/get', '/item/public_token/exchange'])
  equal(w.asked[0].body.link_token, LINK)
  equal(w.asked[1].body.public_token, 'public-sandbox-1')
  equal(w.rpcs[1], {
    fn: 'plaid_item_keep',
    args: { p_user_id: USER, p_item_id: 'item-0001', p_access_token: ACCESS, p_institution: 'First Platypus Bank' },
  })
})

Deno.test('finish with no page, a page closed early, or a token that cannot be kept', async () => {
  const none = world()
  equal(await none.app('finish'), { status: 409, body: { error: 'no_link' } })
  equal(none.asked, [])

  const early = world({ rpc: () => ({ data: LINK, error: null }), plaid: () => ({ body: { link_sessions: [] } }) })
  equal(await early.app('finish'), { status: 200, body: { connected: 0 } })
  equal(early.rpcs.map((call) => call.fn), ['plaid_link_held'])

  // The database refuses the token: it is taken back at Plaid.
  const lost = world({
    rpc: (fn) => (fn === 'plaid_link_held' ? { data: LINK, error: null } : { data: null, error: { message: 'no' } }),
    plaid: (path) =>
      path === '/link/token/get'
        ? { body: { link_sessions: [{ results: { item_add_results: [{ public_token: 'public-sandbox-1' }] } }] } }
        : { body: { access_token: ACCESS, item_id: 'item-0001' } },
  })
  equal(await lost.app('finish'), { status: 200, body: { connected: 0 } })
  equal(lost.asked[2], { path: '/item/remove', body: { client_id: 'client-id', secret: SECRET, access_token: ACCESS } })
})

Deno.test('sync wants the ingest token and a user', async () => {
  const w = world()
  equal(await w.pipeline(USER, 'wrong'), { status: 401, body: { error: 'invalid token' } })
  equal(await w.post({ op: 'sync', user_id: USER }, { authorization: `Bearer ${SESSION}` }), { status: 401, body: { error: 'invalid token' } })
  equal((await w.pipeline('me')).status, 400)
  equal([w.asked, w.rpcs, w.sessions], [[], [], []])
  equal(await world({ rpc: () => ({ data: [], error: null }) }).pipeline(), { status: 409, body: { error: 'not_connected' } })
})

Deno.test('sync reads every page of a bank, keeps what was bought, and keeps the cursor last', async () => {
  const pages: Record<string, unknown> = {
    'c0': { added: [bought('transaction-0001'), bought('transaction-0002', { pending: true })], has_more: true, next_cursor: 'c1' },
    'c1': { added: [bought('transaction-0003', { amount: -40 }), bought('transaction-0004')], has_more: false, next_cursor: 'c2' },
  }
  const w = world({
    rpc: (fn) =>
      fn === 'plaid_items_held' ? { data: [{ item_id: 'item-0001', access_token: ACCESS, cursor: 'c0' }], error: null }
      : fn === 'ingest_events' ? { data: [{ received: 2, inserted: 1 }], error: null }
      : { data: null, error: null },
    plaid: (_path, body) => ({ body: pages[String(body.cursor)] }),
  })
  equal(await w.pipeline(), { status: 200, body: { banks: 1, seen: 4, kept: 2, new: 1, cut_short: false } })
  equal(w.asked.map((call) => [call.path, call.body.access_token, call.body.cursor, call.body.count]), [
    ['/transactions/sync', ACCESS, 'c0', 500],
    ['/transactions/sync', ACCESS, 'c1', 500],
  ])
  equal(w.rpcs.map((call) => call.fn), ['plaid_items_held', 'ingest_events', 'plaid_synced'])
  const stored = w.rpcs[1].args
  equal([stored.p_user_id, stored.p_site, stored.p_run_id], [USER, 'plaid_sandbox', null])
  equal((stored.p_events as { item_ref: string }[]).map((event) => event.item_ref), ['transaction-0001', 'transaction-0004'])
  equal(w.rpcs[2].args, { p_user_id: USER, p_item_id: 'item-0001', p_cursor: 'c2' })
})

Deno.test('a first read sends no cursor, and a real bank goes to the line named plaid', async () => {
  const w = world({
    env: { PLAID_ENV: 'production' },
    rpc: (fn) =>
      fn === 'plaid_items_held' ? { data: [{ item_id: 'item-0001', access_token: ACCESS, cursor: null }], error: null }
      : { data: [{ received: 1, inserted: 1 }], error: null },
    plaid: () => ({ body: { added: [bought('transaction-0001')], has_more: false, next_cursor: 'c1' } }),
  })
  equal((await w.pipeline()).body, { banks: 1, seen: 1, kept: 1, new: 1, cut_short: false })
  equal('cursor' in w.asked[0].body, false)
  equal(w.rpcs[1].args.p_site, 'plaid')
})

Deno.test('a read that breaks off keeps nothing and leaves the cursor where it was', async () => {
  let call = 0
  const w = world({
    rpc: (fn) => (fn === 'plaid_items_held' ? { data: [{ item_id: 'item-0001', access_token: ACCESS, cursor: 'c0' }], error: null } : { data: null, error: null }),
    plaid: () =>
      ++call === 1
        ? { body: { added: [bought('transaction-0001')], has_more: true, next_cursor: 'c1' } }
        : { status: 400, body: { error_code: 'TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION' } },
  })
  equal(await w.pipeline(), {
    status: 502,
    body: { error: 'Plaid did not give the transactions', banks: 0, seen: 0, kept: 0, new: 0, cut_short: false },
  })
  equal(w.rpcs.map((entry) => entry.fn), ['plaid_items_held'])
})

Deno.test('what is kept of a transaction', () => {
  equal(eventOf(bought('transaction-0001', { authorized_datetime: '2026-12-01T08:15:00-08:00' })), {
    collector: 'api', type: 'purchased', occurred_at: '2026-12-01T16:15:00.000Z', item_ref: 'transaction-0001',
    merchant: 'Blue Bottle Coffee', category: 'FOOD_AND_DRINK', amount: 12.5, currency: 'USD',
    payload: { description: 'SQ *BLUE BOTTLE', detail: 'FOOD_AND_DRINK_COFFEE', channel: 'in store' },
    raw_ref: 'plaid:transaction-0001',
  })
  const plain = eventOf(bought('transaction-0002', { merchant_name: null, iso_currency_code: null, personal_finance_category: null }))
  equal([plain?.occurred_at, plain?.merchant, plain?.currency, plain?.category], ['2026-12-01T00:00:00Z', 'SQ *BLUE BOTTLE', null, null])
  for (const dropped of [
    { pending: true }, { amount: -5 }, { amount: 0 }, { amount: '12' }, { date: 'soon' }, { transaction_id: 'x' },
    { personal_finance_category: { primary: 'TRANSFER_OUT' } }, { personal_finance_category: { primary: 'LOAN_PAYMENTS' } },
  ]) {
    equal(eventOf(bought('transaction-0003', dropped)), null, JSON.stringify(dropped))
  }
  equal(eventOf(null), null)
})

Deno.test('other addresses, other ops and a function that is not set up', async () => {
  const w = world()
  equal((await w.post({ op: 'begin' }, {}, 'https://project.supabase.co/functions/v1/other')).status, 404)
  equal(await w.post({ op: 'spend' }), { status: 400, body: { error: 'op must be begin, finish or sync' } })
  equal((await w.post([1])).status, 400)
  for (const missing of ['PLAID_ENV', 'PLAID_CLIENT_ID', 'PLAID_SECRET']) {
    equal((await world({ env: { [missing]: undefined } }).app('begin')).status, 503, missing)
  }
  equal((await world({ env: { PLAID_ENV: 'development' } }).app('begin')).status, 503)
})
