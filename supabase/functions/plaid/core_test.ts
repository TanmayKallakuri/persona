// Tests for core.ts. Run by hand:
//
//     deno test supabase/functions/plaid/core_test.ts
//
// No network and no database: the environment, the database call and fetch are stand-ins.

import { type Deps, eventOf, handle, HOSTS, LOOKS, MAX_KEYS, type PlaidKey, type RpcResult, WAIT_MS, WEBHOOK_SECONDS } from './core.ts'

const BASE = 'https://project.supabase.co'
const ADDRESS = `${BASE}/functions/v1/plaid`
const USER = '0b0e6f0a-1c2d-4e3f-8a9b-0c1d2e3f4a5b'
const STATE = 'ab'.repeat(32)
const KEY = 'cd'.repeat(32)
const CODE = 'ef'.repeat(32)
const BACK = 'exp://127.0.0.1:8081/--/bank'
const INGEST = 'ingest-token-that-must-not-leak'
const SECRET = 'plaid-secret-that-must-not-leak'
const ACCESS = 'access-sandbox-that-must-not-leak-0001'
const LINK = 'link-sandbox-af1a0311-da53-4636-b754-dd15cc058176'
const PAGE_URL = 'https://secure.plaid.com/hl/lp9o97618r1r6p93oon62nr025950ro4s3'
const FINISHED = { webhook_type: 'LINK', webhook_code: 'SESSION_FINISHED', link_token: LINK, public_tokens: ['public-sandbox-from-the-body'] }
const ENDED = 'This has ended. Go back to Persona and try again.'
// The time of the tests, in seconds, and a key pair that stands in for Plaid's.
const NOW = 1797500000
const KID = 'bfbd5111-8e33-4643-8ced-b2e642a72f3c'
const PLAIDS = await crypto.subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, true, ['sign', 'verify'])
const OTHERS = await crypto.subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, true, ['sign', 'verify'])
const PUBLIC = await crypto.subtle.exportKey('jwk', PLAIDS.publicKey)
const KEY_REPLY = { key: { alg: 'ES256', crv: 'P-256', kid: KID, kty: 'EC', use: 'sig', x: PUBLIC.x, y: PUBLIC.y, created_at: NOW - 86400, expired_at: null } }

function base64Url(bytes: Uint8Array): string {
  return btoa(String.fromCharCode(...bytes)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
}

async function sha256(text: string): Promise<string> {
  const hash = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text))
  return Array.from(new Uint8Array(hash), (byte) => byte.toString(16).padStart(2, '0')).join('')
}

// The token Plaid puts in the header Plaid-Verification for a body, signed as Plaid signs.
async function signed(body: string, change: { header?: Record<string, unknown>; claims?: Record<string, unknown>; key?: CryptoKey } = {}): Promise<string> {
  const encoder = new TextEncoder()
  const header = { alg: 'ES256', kid: KID, typ: 'JWT', ...change.header }
  const claims = { iat: NOW - 2, request_body_sha256: await sha256(body), ...change.claims }
  const start = `${base64Url(encoder.encode(JSON.stringify(header)))}.${base64Url(encoder.encode(JSON.stringify(claims)))}`
  const signature = await crypto.subtle.sign({ name: 'ECDSA', hash: 'SHA-256' }, change.key ?? PLAIDS.privateKey, encoder.encode(start))
  return `${start}.${base64Url(new Uint8Array(signature))}`
}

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
  // The time, in seconds, and the keys a function instance holds already.
  now?: number
  keys?: Map<string, PlaidKey>
}

function world(setting: Setting = {}) {
  const asked: Asked[] = []
  const rpcs: { fn: string; args: Record<string, unknown> }[] = []
  const logged: string[] = []
  const waits: number[] = []
  const keys = setting.keys ?? new Map<string, PlaidKey>()
  const env: Record<string, string | undefined> = {
    PLAID_ENV: 'sandbox', PLAID_CLIENT_ID: 'client-id', PLAID_SECRET: SECRET, INGEST_TOKEN: INGEST, SUPABASE_URL: BASE, ...setting.env,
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
      if (init?.method !== 'POST' || url.origin !== HOSTS[(env.PLAID_ENV ?? '').trim()]) throw new Error(`not Plaid: ${input}`)
      asked.push({ path: url.pathname, body })
      const answer = setting.plaid ? setting.plaid(url.pathname, body) : { body: {} }
      return Promise.resolve(new Response(JSON.stringify(answer.body), { status: answer.status ?? 200 }))
    },
    wait: (ms) => {
      waits.push(ms)
      return Promise.resolve()
    },
    log: (line) => {
      for (const hidden of [SECRET, ACCESS, INGEST, LINK, KEY, CODE, 'client-id']) {
        if (line.includes(hidden)) throw new Error(`a log line holds ${hidden}`)
      }
      logged.push(line)
    },
    now: () => (setting.now ?? NOW) * 1000,
    keys,
  }
  const said = async (response: Response) => {
    const text = await response.text()
    for (const hidden of [SECRET, ACCESS, INGEST, LINK]) {
      if (text.includes(hidden)) throw new Error(`a reply holds ${hidden}`)
    }
    return text
  }
  const post = async (body: unknown, headers: Record<string, string> = {}, address = ADDRESS) => {
    const response = await handle(new Request(address, { method: 'POST', headers, body: JSON.stringify(body) }), deps)
    return { status: response.status, body: JSON.parse(await said(response)) }
  }
  const open = async (state: string) => {
    const response = await handle(new Request(`${ADDRESS}/start?state=${state}`), deps)
    return { status: response.status, to: response.headers.get('location'), words: await said(response) }
  }
  // The browser, sent back by Plaid's page. A token is in no address it is sent on to.
  const back = async (key: string) => {
    const response = await handle(new Request(`${ADDRESS}/done?key=${key}`), deps)
    const to = response.headers.get('location')
    for (const hidden of [SECRET, ACCESS, LINK]) {
      if (to?.includes(hidden)) throw new Error(`an address holds ${hidden}`)
    }
    return { status: response.status, to, words: await said(response) }
  }
  // A call to the webhook door: the body as it is sent, and the token in Plaid's header.
  const nudge = async (body: string, token?: string) => {
    const headers: Record<string, string> = token === undefined ? {} : { 'Plaid-Verification': token }
    const response = await handle(new Request(`${ADDRESS}/webhook`, { method: 'POST', headers, body }), deps)
    return { status: response.status, body: JSON.parse(await said(response)) }
  }
  const pipeline = (user: unknown = USER, token = INGEST) => post({ op: 'sync', user_id: user }, { 'x-ingest-token': token })
  const forget = (token = INGEST) => post({ op: 'forget' }, { 'x-ingest-token': token })
  return { asked, rpcs, logged, keys, waits, post, open, back, nudge, pipeline, forget }
}

// The database for a user whose Plaid page is under way, and Plaid with one connected bank.
const pageUnderWay = (fn: string): RpcResult => ({
  data:
    fn === 'plaid_link_peek' ? USER
    : fn === 'plaid_link_back' ? { link_token: LINK, return_to: BACK }
    : fn === 'plaid_link_answer' ? { return_to: BACK, link_code: CODE }
    : fn === 'plaid_items_held' ? []
    : null,
  error: null,
})
const oneBank = (path: string): Answer =>
  path === '/link/token/get'
    ? { body: { link_sessions: [{ results: { item_add_results: [{ public_token: 'public-sandbox-1', institution: { name: 'First Platypus Bank' } }] } }, { results: null }] } }
    : { body: { access_token: ACCESS, item_id: 'item-0001' } }

function bought(id: string, more: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    transaction_id: id, pending: false, amount: 12.5, date: '2026-12-01', iso_currency_code: 'USD',
    name: 'SQ *BLUE BOTTLE', merchant_name: 'Blue Bottle Coffee', payment_channel: 'in store',
    personal_finance_category: { primary: 'FOOD_AND_DRINK', detailed: 'FOOD_AND_DRINK_COFFEE' },
    account_id: 'an-account-id-that-is-not-kept', ...more,
  }
}

Deno.test('start makes a page at Plaid for the user the state names and sends the browser there', async () => {
  const w = world({ rpc: pageUnderWay, plaid: () => ({ body: { link_token: LINK, hosted_link_url: PAGE_URL } }) })
  equal(await w.open(STATE), { status: 302, to: PAGE_URL, words: '' })
  // Plaid is told where to send the browser when its page ends: the done door, with a
  // key made for this try. The state is not in it: the one who began knows the state.
  const done = String((w.asked[0].body.hosted_link as Record<string, unknown>).completion_redirect_uri)
  const key = done.slice(`${ADDRESS}/done?key=`.length)
  equal([done.startsWith(`${ADDRESS}/done?key=`), /^[0-9a-f]{64}$/.test(key), key === STATE], [true, true, false])
  equal(w.asked, [{
    path: '/link/token/create',
    body: {
      client_id: 'client-id', secret: SECRET, client_name: 'Persona', language: 'en', country_codes: ['US'],
      user: { client_user_id: USER }, products: ['transactions'], transactions: { days_requested: 365 },
      webhook: `${ADDRESS}/webhook`, hosted_link: { completion_redirect_uri: done },
    },
  }])
  equal(w.rpcs, [
    { fn: 'plaid_link_peek', args: { p_state: STATE } },
    { fn: 'plaid_link_begin', args: { p_user_id: USER, p_link_token: LINK, p_key: key } },
  ])
  // Each try has a key of its own.
  const again = world({ rpc: pageUnderWay, plaid: () => ({ body: { link_token: LINK, hosted_link_url: PAGE_URL } }) })
  await again.open(STATE)
  equal(again.rpcs[1].args.p_key === key, false)
})

Deno.test('the second of two requests for one start address sends its browser nowhere', async () => {
  const w = world({
    rpc: (fn) => (fn === 'plaid_link_begin' ? { data: false, error: null } : pageUnderWay(fn)),
    plaid: () => ({ body: { link_token: LINK, hosted_link_url: PAGE_URL } }),
  })
  equal(await w.open(STATE), { status: 400, to: null, words: ENDED })
})

Deno.test('start with a state nobody made asks Plaid for nothing', async () => {
  for (const state of ['', 'short', STATE.toUpperCase(), `${STATE}0`]) {
    const w = world({ rpc: pageUnderWay })
    equal((await w.open(state)).status, 400, state)
    equal([w.asked, w.rpcs], [[], []])
  }
  const unknown = world()
  equal(await unknown.open(STATE), { status: 400, to: null, words: ENDED })
  equal(unknown.asked, [])
})

Deno.test('start sends the browser to no address that is not Plaids, and keeps nothing then', async () => {
  for (const url of ['https://plaid.com.evil.example/hl/x', 'http://secure.plaid.com/hl/x', 'persona://x', 'https://secure.plaid.com/hl/x\ny', 'https://secure.plaid.com/hl/\u4e2d', 7, undefined]) {
    const w = world({ rpc: pageUnderWay, plaid: () => ({ body: { link_token: LINK, hosted_link_url: url } }) })
    const ended = await w.open(STATE)
    equal([ended.status, ended.to], [502, null])
    equal(w.rpcs.map((call) => call.fn), ['plaid_link_peek'])
  }
  const refused = world({ rpc: pageUnderWay, plaid: () => ({ status: 400, body: { error_code: 'INVALID_API_KEYS', error_message: SECRET } }) })
  equal((await refused.open(STATE)).status, 502)
})

Deno.test('why Plaid refused goes to the log by its codes, and Plaids sentence never does', async () => {
  const refused = world({
    rpc: pageUnderWay,
    plaid: () => ({
      status: 400,
      body: {
        error_type: 'INVALID_INPUT', error_code: 'INVALID_FIELD',
        // The sentence can repeat what was sent: the done address with its key among it.
        error_message: `${ADDRESS}/done?key=${KEY} is bad for client-id with ${SECRET} and ${ACCESS} and ${LINK}`,
      },
    }),
  })
  equal((await refused.open(STATE)).status, 502)
  equal(refused.logged, ['plaid /link/token/create: 400 INVALID_INPUT INVALID_FIELD'])

  // On any other call too, and codes of another shape are not logged at all.
  const sync = world({
    rpc: (fn) => (fn === 'plaid_items_held' ? { data: [{ item_id: 'item-0001', access_token: ACCESS, cursor: null }], error: null } : { data: null, error: null }),
    plaid: () => ({ status: 400, body: { error_type: 'ITEM_ERROR', error_code: `nothing like a code ${ACCESS}`, error_message: `about ${ACCESS}` } }),
  })
  equal((await sync.pipeline()).status, 502)
  equal(sync.logged, ['plaid /transactions/sync: 400 ITEM_ERROR unknown'])

  // A reply that is fine but holds no page is said so.
  const empty = world({ rpc: pageUnderWay, plaid: () => ({ body: { link_token: LINK } }) })
  equal((await empty.open(STATE)).status, 502)
  equal(empty.logged, ['plaid start: the reply holds a link token and no page address'])
  const odd = world({ rpc: pageUnderWay, plaid: () => ({ body: { link_token: 'something-else', hosted_link_url: PAGE_URL } }) })
  equal((await odd.open(STATE)).status, 502)
  equal(odd.logged, ['plaid start: the reply holds a link token of another shape and a page address'])
})

Deno.test('keys pasted with a space or a line break around them are used without it', async () => {
  const w = world({
    env: { PLAID_CLIENT_ID: ' client-id\n', PLAID_SECRET: `${SECRET}\n`, PLAID_ENV: 'sandbox ' },
    rpc: pageUnderWay,
    plaid: () => ({ body: { link_token: LINK, hosted_link_url: PAGE_URL } }),
  })
  equal((await w.open(STATE)).status, 302)
  equal([w.asked[0].body.client_id, w.asked[0].body.secret], ['client-id', SECRET])
})

Deno.test('the browser comes back from Plaids page, the bank is kept to wait, and the app is sent a link code', async () => {
  const w = world({ rpc: pageUnderWay, plaid: oneBank })
  equal(await w.back(KEY), { status: 302, to: `${BACK}?bank=ok&code=${CODE}`, words: '' })
  equal(w.asked.map((call) => call.path), ['/link/token/get', '/item/public_token/exchange'])
  equal([w.asked[0].body.link_token, w.asked[1].body.public_token], [LINK, 'public-sandbox-1'])
  // The token goes to the database to wait in the Vault. No bank is attached here.
  equal(w.rpcs, [
    { fn: 'plaid_link_back', args: { p_key: KEY } },
    { fn: 'plaid_link_answer', args: { p_key: KEY, p_item_id: 'item-0001', p_access_token: ACCESS, p_institution: 'First Platypus Bank' } },
  ])
  equal(w.logged, [])
})

Deno.test('a key nobody holds, or one that was taken, asks Plaid for nothing', async () => {
  for (const key of ['', 'short', KEY.toUpperCase(), `${KEY}0`]) {
    const w = world({ rpc: pageUnderWay, plaid: oneBank })
    equal(await w.back(key), { status: 400, to: null, words: ENDED }, key)
    equal([w.asked, w.rpcs], [[], []])
  }
  const taken = world({ rpc: () => ({ data: null, error: { message: 'this try is not waiting' } }), plaid: oneBank })
  equal(await taken.back(KEY), { status: 400, to: null, words: ENDED })
  equal([taken.asked, taken.rpcs.map((call) => call.fn)], [[], ['plaid_link_back']])
})

Deno.test('the browser is sent back to no address that is not the apps', async () => {
  for (const returnTo of ['https://evil.example/collect', 'persona://google', 'exp://192.168.1.20:8081/--/bank', `${BACK}?next=x`, 7, undefined]) {
    const w = world({
      rpc: (fn) => (fn === 'plaid_link_back' ? { data: { link_token: LINK, return_to: returnTo }, error: null } : pageUnderWay(fn)),
      plaid: oneBank,
    })
    equal(await w.back(KEY), { status: 400, to: null, words: ENDED }, String(returnTo))
    equal(w.asked, [])
  }
  for (const returnTo of ['persona://bank', 'exp://localhost:19000/--/bank']) {
    const w = world({
      rpc: (fn) => (fn === 'plaid_link_back' ? { data: { link_token: LINK, return_to: returnTo }, error: null } : pageUnderWay(fn)),
      plaid: oneBank,
    })
    equal((await w.back(KEY)).to, `${returnTo}?bank=ok&code=${CODE}`)
  }
})

Deno.test('a page left with no bank ends the try, after Plaid was asked a few times', async () => {
  for (const sessions of [[], [{ results: null }], [{ results: { item_add_results: [] } }], [{ results: { item_add_results: [{ public_token: 7 }] } }]]) {
    const w = world({ rpc: pageUnderWay, plaid: () => ({ body: { link_sessions: sessions } }) })
    equal(await w.back(KEY), { status: 302, to: `${BACK}?bank=cancelled`, words: '' })
    equal(w.asked.map((call) => call.path), Array(LOOKS).fill('/link/token/get'))
    equal(w.waits, Array(LOOKS - 1).fill(WAIT_MS))
    // One arrival: the key is taken once, however often Plaid is asked.
    equal(w.rpcs.map((call) => call.fn), ['plaid_link_back', 'plaid_link_refused'])
  }
})

Deno.test('a bank Plaid names a moment after the browser came is still held for the finish', async () => {
  let look = 0
  const w = world({ rpc: pageUnderWay, plaid: (path) => (path === '/link/token/get' && ++look < 3 ? { body: { link_sessions: [{ results: null }] } } : oneBank(path)) })
  equal(await w.back(KEY), { status: 302, to: `${BACK}?bank=ok&code=${CODE}`, words: '' })
  equal(w.asked.map((call) => call.path), ['/link/token/get', '/link/token/get', '/link/token/get', '/item/public_token/exchange'])
  equal(w.waits, [WAIT_MS, WAIT_MS])
  equal(w.rpcs, [
    { fn: 'plaid_link_back', args: { p_key: KEY } },
    { fn: 'plaid_link_answer', args: { p_key: KEY, p_item_id: 'item-0001', p_access_token: ACCESS, p_institution: 'First Platypus Bank' } },
  ])
  // A bank that is there at the first look is not waited for, and a refusal of Plaid's is not asked again.
  const first = world({ rpc: pageUnderWay, plaid: oneBank })
  await first.back(KEY)
  equal(first.waits, [])
  const down = world({ rpc: pageUnderWay, plaid: () => ({ status: 500, body: {} }) })
  await down.back(KEY)
  equal([down.asked.length, down.waits], [1, []])
})

Deno.test('a bank that cannot be kept ends the try, and a token the database refuses is taken back', async () => {
  const down = world({ rpc: pageUnderWay, plaid: () => ({ status: 500, body: {} }) })
  equal(await down.back(KEY), { status: 302, to: `${BACK}?bank=failed`, words: '' })
  equal(down.rpcs.map((call) => call.fn), ['plaid_link_back', 'plaid_link_refused'])

  const untraded = world({ rpc: pageUnderWay, plaid: (path) => (path === '/link/token/get' ? oneBank(path) : { status: 400, body: { error_code: 'INVALID_PUBLIC_TOKEN' } }) })
  equal((await untraded.back(KEY)).to, `${BACK}?bank=failed`)
  equal(untraded.rpcs.map((call) => call.fn), ['plaid_link_back', 'plaid_link_refused'])

  const lost = world({
    rpc: (fn) => (fn === 'plaid_link_answer' ? { data: null, error: { message: 'no' } } : pageUnderWay(fn)),
    plaid: oneBank,
  })
  equal((await lost.back(KEY)).to, `${BACK}?bank=failed`)
  equal(lost.asked[2], { path: '/item/remove', body: { client_id: 'client-id', secret: SECRET, access_token: ACCESS } })
  equal(lost.rpcs.map((call) => call.fn), ['plaid_link_back', 'plaid_link_answer', 'plaid_link_refused'])
  equal(lost.logged, ['plaid: a bank was not kept'])
})

Deno.test('Plaids own call is checked by Plaids signature, and nothing is done on its word even then', async () => {
  for (const said of [FINISHED, { ...FINISHED, webhook_type: 'TRANSACTIONS', webhook_code: 'SYNC_UPDATES_AVAILABLE' }, [FINISHED], 'text']) {
    // As Plaid sends it: two spaces deep. The hash is of the body as it came.
    const body = JSON.stringify(said, null, 2)
    const w = world({ rpc: pageUnderWay, plaid: (path) => (path === '/webhook_verification_key/get' ? { body: KEY_REPLY } : oneBank(path)) })
    equal(await w.nudge(body, await signed(body)), { status: 200, body: {} })
    // Plaid is asked for the key the token names, and for nothing else. The database is not called.
    equal(w.asked, [{ path: '/webhook_verification_key/get', body: { client_id: 'client-id', secret: SECRET, key_id: KID } }])
    equal([w.rpcs, w.logged], [[], []])
  }
})

Deno.test('a call that is not shown to be Plaids is refused and changes nothing', async () => {
  const body = JSON.stringify(FINISHED, null, 2)
  const keyed = (path: string): Answer => (path === '/webhook_verification_key/get' ? { body: KEY_REPLY } : oneBank(path))
  const refused = async (token: string | undefined, sent = body, plaid = keyed) => {
    const w = world({ rpc: pageUnderWay, plaid })
    equal(await w.nudge(sent, token), { status: 401, body: { error: 'not verified' } })
    equal(w.rpcs, [])
    return w
  }
  // No token, or nothing like one: Plaid is not even asked for a key.
  for (const token of [undefined, '', 'a.b', 'a.b.c', `${await signed(body)}.more`]) equal((await refused(token)).asked, [])
  // Signed another way, or not at all, or with no key named.
  for (const header of [{ alg: 'HS256' }, { alg: 'none' }, { alg: 'ES384' }, { alg: undefined }, { kid: undefined }, { kid: 'a key/../id' }]) {
    equal((await refused(await signed(body, { header }))).asked, [])
  }
  // A signature that is not the length of an ES256 one.
  const [start, claimed, signature] = (await signed(body)).split('.')
  for (const cut of [signature.slice(0, 40), `${signature}AAAA`, '']) equal((await refused(`${start}.${claimed}.${cut}`)).asked, [])
  // Signed by somebody else with Plaid's key id.
  equal((await refused(await signed(body, { key: OTHERS.privateKey }))).asked.length, 1)
  // Plaid's own token for another body, and a body with other spacing. What the token
  // itself shows to be wrong costs no call to Plaid.
  equal((await refused(await signed(body), JSON.stringify({ ...FINISHED, link_token: 'link-sandbox-another' }, null, 2))).asked, [])
  equal((await refused(await signed(body), JSON.stringify(FINISHED))).asked, [])
  equal((await refused(await signed(body, { claims: { request_body_sha256: undefined } }))).asked, [])
  equal((await refused(await signed(body, { claims: { request_body_sha256: (await sha256(body)).toUpperCase() } }))).asked, [])
  // Signed more than five minutes ago, at a time still to come, or at no time.
  for (const iat of [NOW - WEBHOOK_SECONDS - 1, NOW + 61, undefined, String(NOW), null]) {
    equal((await refused(await signed(body, { claims: { iat } }))).asked, [])
  }
  // A token whose claims were changed after Plaid signed it: the body fits, the signature does not.
  const [head, , tail] = (await signed(body)).split('.')
  const forged = base64Url(new TextEncoder().encode(JSON.stringify({ iat: NOW, request_body_sha256: await sha256('{}') })))
  equal((await refused(`${head}.${forged}.${tail}`, '{}')).asked.length, 1)
  // Plaid does not give the key, gives one that has ended, or one of another kind.
  await refused(await signed(body), body, () => ({ status: 400, body: { error_type: 'INVALID_INPUT', error_code: 'INVALID_WEBHOOK_VERIFICATION_KEY_ID' } }))
  await refused(await signed(body), body, () => ({ body: {} }))
  await refused(await signed(body), body, () => ({ body: { key: { ...KEY_REPLY.key, expired_at: NOW - 1 } } }))
  await refused(await signed(body), body, () => ({ body: { key: { ...KEY_REPLY.key, crv: 'P-384' } } }))
  await refused(await signed(body), body, () => ({ body: { key: { ...KEY_REPLY.key, x: 'not a point' } } }))
  // The edges that still pass: five minutes old, a minute ahead.
  for (const iat of [NOW - WEBHOOK_SECONDS, NOW + 60]) {
    const w = world({ plaid: keyed })
    equal((await w.nudge(body, await signed(body, { claims: { iat } }))).status, 200)
  }
})

Deno.test('a read attaches nothing: a page that was finished and never handed back stays out', async () => {
  const w = world({ rpc: pageUnderWay, plaid: oneBank })
  equal(await w.pipeline(), { status: 409, body: { error: 'not_connected' } })
  equal(w.rpcs.map((call) => call.fn), ['plaid_items_held'])
  equal(w.asked, [])
})

Deno.test('sync wants the ingest token and a user', async () => {
  const w = world()
  equal(await w.pipeline(USER, 'wrong'), { status: 401, body: { error: 'invalid token' } })
  equal(await w.post({ op: 'sync', user_id: USER }), { status: 401, body: { error: 'invalid token' } })
  equal((await w.pipeline('me')).status, 400)
  equal(await w.post({ op: 'spend', user_id: USER }, { 'x-ingest-token': INGEST }), { status: 400, body: { error: 'op must be sync or forget' } })
  equal(await w.forget('wrong'), { status: 401, body: { error: 'invalid token' } })
  equal([w.asked, w.rpcs], [[], []])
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
      : fn === 'plaid_events_keep' ? { data: { inserted: 1, changed: 0, removed: 0 }, error: null }
      : { data: null, error: null },
    plaid: (_path, body) => ({ body: pages[String(body.cursor)] }),
  })
  equal(await w.pipeline(), { status: 200, body: { banks: 1, failed: 0, seen: 4, kept: 2, new: 1, changed: 0, removed: 0, cut_short: false } })
  equal(w.asked.map((call) => [call.path, call.body.access_token, call.body.cursor, call.body.count]), [
    ['/transactions/sync', ACCESS, 'c0', 500],
    ['/transactions/sync', ACCESS, 'c1', 500],
  ])
  equal(w.rpcs.map((call) => call.fn), ['plaid_items_held', 'plaid_events_keep', 'plaid_synced'])
  const stored = w.rpcs[1].args
  equal([stored.p_user_id, stored.p_site, stored.p_item_id, stored.p_removed], [USER, 'plaid_sandbox', 'item-0001', []])
  equal((stored.p_events as { item_ref: string }[]).map((event) => event.item_ref), ['transaction-0001', 'transaction-0004'])
  equal(w.rpcs[2].args, { p_user_id: USER, p_item_id: 'item-0001', p_cursor: 'c2' })
})

Deno.test('a first read sends no cursor, and a real bank goes to the line named plaid', async () => {
  const w = world({
    env: { PLAID_ENV: 'production' },
    rpc: (fn) =>
      fn === 'plaid_items_held' ? { data: [{ item_id: 'item-0001', access_token: ACCESS, cursor: null }], error: null }
      : fn === 'plaid_events_keep' ? { data: { inserted: 1, changed: 0, removed: 0 }, error: null }
      : { data: null, error: null },
    plaid: () => ({ body: { added: [bought('transaction-0001')], has_more: false, next_cursor: 'c1' } }),
  })
  equal((await w.pipeline()).body, { banks: 1, failed: 0, seen: 1, kept: 1, new: 1, changed: 0, removed: 0, cut_short: false })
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
    body: { error: 'no bank could be read', banks: 0, failed: 1, seen: 0, kept: 0, new: 0, changed: 0, removed: 0, cut_short: false },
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

Deno.test('a transaction the events table would refuse is left out, so that it cannot block its bank', () => {
  for (const odd of [
    { amount: 1e10 }, { amount: 1e9 }, { date: '2026-02-30' }, { date: '2026-13-01' }, { date: '2026-00-10' },
  ]) {
    equal(eventOf(bought('transaction-0001', odd)), null, JSON.stringify(odd))
  }
  equal(eventOf(bought('transaction-0001', { amount: 999999999.99 }))?.amount, 999999999.99)
  // A time that is not written as one is not read as one: the day is used.
  for (const at of ['1', 'soon', '12/01/2026', 20261201]) {
    equal(eventOf(bought('transaction-0001', { authorized_datetime: at }))?.occurred_at, '2026-12-01T00:00:00Z', String(at))
  }
})

Deno.test('a transaction is written so that the database takes it: whole characters, real moments, Plaid\'s own words', () => {
  // A name cut in the middle of an emoji keeps no half of it.
  const emoji = String.fromCodePoint(0x1f600)
  const long = eventOf(bought('transaction-0001', { merchant_name: 'a'.repeat(199) + emoji, name: emoji.slice(0, 1) + 'Corner shop' }))
  equal([long?.merchant, (long?.payload as Record<string, unknown>).description], ['a'.repeat(199) + emoji, 'Corner shop'])
  equal(JSON.stringify(long).includes('\\ud83d'), false)
  // A day the database has no room for, and a moment that is none or has no time zone.
  for (const date of ['0000-01-01', '1969-12-31', '2101-01-01']) equal(eventOf(bought('transaction-0001', { date })), null, date)
  for (const at of ['2026-02-30T10:00:00Z', '2026-12-01T08:15:00', '2026-12-01T25:00:00Z', '0000-01-01T00:00:00Z']) {
    equal(eventOf(bought('transaction-0001', { authorized_datetime: at }))?.occurred_at, '2026-12-01T00:00:00Z', at)
  }
  equal(eventOf(bought('transaction-0001', { authorized_datetime: '2026-12-01T08:15:00-08:00' }))?.occurred_at, '2026-12-01T16:15:00.000Z')
  // A category, a detail or a channel that is not one of Plaid's words is left out.
  const odd = eventOf(bought('transaction-0001', {
    personal_finance_category: { primary: 'FOOD' + String.fromCharCode(0) + 'AND', detailed: 'A' + String.fromCharCode(0) + 'B' },
    payment_channel: 'in' + String.fromCharCode(0) + 'store',
  }))
  equal([odd?.category, (odd?.payload as Record<string, unknown>).detail, (odd?.payload as Record<string, unknown>).channel], [null, null, null])
})

Deno.test('a bank with no token is counted as not read, and a door that breaks says so in the log', async () => {
  const w = world({ rpc: (fn) => (fn === 'plaid_items_held' ? { data: [{ item_id: 'item-0001', access_token: null, cursor: null }], error: null } : { data: null, error: null }) })
  equal((await w.pipeline()).status, 502)
  equal(w.logged, ['plaid sync: a bank has no token'])

  const broken = world({ rpc: () => { throw new Error(`no key ${SECRET}`) } })
  equal((await broken.pipeline()).status, 500)
  equal((await broken.forget()).status, 500)
  equal((await broken.back(KEY)).status, 500)
  equal(broken.logged, ['plaid pipeline: the function failed', 'plaid pipeline: the function failed', 'plaid done: the function failed'])
})

Deno.test('the log line holds no key in any capitals and no token wherever it stands', async () => {
  const key = 'a1b2c3d4e5f60718293a4b5c6d7e8f'
  const refused = world({
    env: { PLAID_SECRET: key },
    rpc: pageUnderWay,
    plaid: () => ({
      status: 400,
      body: {
        error_type: key.toUpperCase(), error_code: 'INVALID_FIELD',
        error_message: `bad ${key.toUpperCase()} and token_${ACCESS} and CLIENT-ID`,
      },
    }),
  })
  equal((await refused.open(STATE)).status, 502)
  equal(refused.logged, ['plaid /link/token/create: 400 unknown INVALID_FIELD'])
})

Deno.test('other addresses and a function that is not set up', async () => {
  const w = world()
  equal((await w.post({ op: 'sync' }, {}, `${BASE}/functions/v1/other`)).status, 404)
  equal((await handle(new Request(ADDRESS), { env: () => undefined, rpc: () => Promise.reject(new Error('no')), fetch: () => Promise.reject(new Error('no')), log: () => undefined, now: () => 0, keys: new Map() })).status, 404)
  equal((await w.post([1], { 'x-ingest-token': INGEST })).status, 400)
  for (const missing of ['PLAID_ENV', 'PLAID_CLIENT_ID', 'PLAID_SECRET', 'SUPABASE_URL']) {
    const unset = world({ env: { [missing]: undefined } })
    equal((await unset.pipeline()).status, 503, missing)
    equal((await unset.open(STATE)).status, 503, missing)
    equal((await unset.back(KEY)).status, 503, missing)
  }
  for (const env of ['development', 'constructor', '__proto__', 'toString']) {
    equal((await world({ env: { PLAID_ENV: env } }).pipeline()).status, 503, env)
  }
})

Deno.test('a bank that cannot be read does not stop the others', async () => {
  const w = world({
    rpc: (fn) =>
      fn === 'plaid_items_held'
        ? { data: [{ item_id: 'item-dead', access_token: 'access-sandbox-dead-0000-0000', cursor: null }, { item_id: 'item-0001', access_token: ACCESS, cursor: 'c0' }], error: null }
        : fn === 'plaid_events_keep' ? { data: { inserted: 1, changed: 0, removed: 0 }, error: null }
        : { data: null, error: null },
    plaid: (_path, body) =>
      body.access_token === ACCESS
        ? { body: { added: [bought('transaction-0001')], has_more: false, next_cursor: 'c1' } }
        : { status: 400, body: { error_type: 'INVALID_INPUT', error_code: 'INVALID_ACCESS_TOKEN' } },
  })
  equal(await w.pipeline(), { status: 200, body: { banks: 1, failed: 1, seen: 1, kept: 1, new: 1, changed: 0, removed: 0, cut_short: false } })
  // Only the bank that was read has its cursor moved.
  equal(w.rpcs.filter((call) => call.fn === 'plaid_synced').map((call) => call.args.p_item_id), ['item-0001'])
  equal(w.logged, ['plaid /transactions/sync: 400 INVALID_INPUT INVALID_ACCESS_TOKEN'])
})

Deno.test('what Plaid says was changed or removed is kept, and the last word on a transaction counts', async () => {
  const pages: Record<string, unknown> = {
    'c0': {
      added: [bought('transaction-0001'), bought('transaction-0002'), bought('transaction-0009', { pending: true })],
      // One whose amount changed, and one with which nothing is bought any more.
      modified: [bought('transaction-0003', { amount: 19 }), bought('transaction-0004', { amount: -12.5 })],
      removed: [{ transaction_id: 'transaction-0005', account_id: 'an-account-id-that-is-not-kept' }, { transaction_id: 7 }, null],
      has_more: true, next_cursor: 'c1',
    },
    // The next page changes one that the first added, and removes another.
    'c1': {
      added: [],
      modified: [bought('transaction-0001', { merchant_name: 'Blue Bottle Oakland' })],
      removed: [{ transaction_id: 'transaction-0002' }],
      has_more: false, next_cursor: 'c2',
    },
  }
  const w = world({
    rpc: (fn) =>
      fn === 'plaid_items_held' ? { data: [{ item_id: 'item-0001', access_token: ACCESS, cursor: 'c0' }], error: null }
      : fn === 'plaid_events_keep' ? { data: { inserted: 1, changed: 1, removed: 2 }, error: null }
      : { data: null, error: null },
    plaid: (_path, body) => ({ body: pages[String(body.cursor)] }),
  })
  equal(await w.pipeline(), { status: 200, body: { banks: 1, failed: 0, seen: 10, kept: 2, new: 1, changed: 1, removed: 2, cut_short: false } })
  equal(w.rpcs.map((call) => call.fn), ['plaid_items_held', 'plaid_events_keep', 'plaid_synced'])
  const stored = w.rpcs[1].args
  equal(
    (stored.p_events as { item_ref: string; merchant: string; amount: number }[]).map((event) => [event.item_ref, event.merchant, event.amount]),
    [['transaction-0001', 'Blue Bottle Oakland', 12.5], ['transaction-0003', 'Blue Bottle Coffee', 19]],
  )
  equal(stored.p_removed, ['transaction-0002', 'transaction-0004', 'transaction-0005'])
  // Nothing of an account goes to the database.
  equal(JSON.stringify(stored).includes('an-account-id-that-is-not-kept'), false)
  equal(w.rpcs[2].args.p_cursor, 'c2')
})

Deno.test('a read with only removed transactions is kept too, and one the database refuses leaves the cursor', async () => {
  const held = (fn: string): RpcResult | null => (fn === 'plaid_items_held' ? { data: [{ item_id: 'item-0001', access_token: ACCESS, cursor: 'c0' }], error: null } : null)
  const plaid = () => ({ body: { added: [], modified: [], removed: [{ transaction_id: 'transaction-0001' }], has_more: false, next_cursor: 'c1' } })
  const w = world({ rpc: (fn) => held(fn) ?? (fn === 'plaid_events_keep' ? { data: { inserted: 0, changed: 0, removed: 1 }, error: null } : { data: null, error: null }), plaid })
  equal((await w.pipeline()).body, { banks: 1, failed: 0, seen: 1, kept: 0, new: 0, changed: 0, removed: 1, cut_short: false })
  equal(w.rpcs[1].args, { p_user_id: USER, p_site: 'plaid_sandbox', p_item_id: 'item-0001', p_events: [], p_removed: ['transaction-0001'] })

  for (const reply of [{ data: null, error: { message: 'no' } }, { data: [{ received: 1, inserted: 1 }], error: null }, { data: { inserted: 1 }, error: null }]) {
    const refused = world({ rpc: (fn) => held(fn) ?? (fn === 'plaid_events_keep' ? reply : { data: null, error: null }), plaid })
    equal((await refused.pipeline()).status, 502)
    equal(refused.rpcs.map((call) => call.fn), ['plaid_items_held', 'plaid_events_keep'])
    equal(refused.logged, ['plaid sync: the transactions of a bank were not kept'])
  }
})

Deno.test('forget tells Plaid to remove each queued Item, and only then is its token deleted', async () => {
  const tokens = ['access-sandbox-removed-0000-0001', 'access-sandbox-not-known-0002', 'access-sandbox-plaid-down-0003', 'access-sandbox-not-marked-0004']
  const w = world({
    rpc: (fn, args) =>
      fn === 'plaid_removals_held' ? { data: [...tokens.map((token, index) => ({ id: index + 1, access_token: token })), { id: 5, access_token: null }, 'odd'], error: null }
      : fn === 'plaid_removal_done' ? { data: args.p_id !== 4, error: null }
      : { data: null, error: null },
    plaid: (_path, body) =>
      body.access_token === tokens[1] ? { status: 400, body: { error_type: 'ITEM_ERROR', error_code: 'ITEM_NOT_FOUND' } }
      : body.access_token === tokens[2] ? { status: 500, body: { error_type: 'API_ERROR', error_code: 'INTERNAL_SERVER_ERROR' } }
      : { body: { request_id: 'a-request' } },
  })
  // Counts and nothing else: no token, no id.
  equal(await w.forget(), { status: 200, body: { queued: 6, removed: 1, gone: 1, failed: 4 } })
  equal(w.asked.map((call) => [call.path, call.body.access_token]), tokens.map((token) => ['/item/remove', token]))
  // The queue is read for the environment the function runs in. An Item Plaid did not
  // remove is not marked.
  equal(w.rpcs, [
    { fn: 'plaid_removals_held', args: { p_env: 'sandbox' } },
    { fn: 'plaid_removal_done', args: { p_id: 1 } },
    { fn: 'plaid_removal_done', args: { p_id: 2 } },
    { fn: 'plaid_removal_done', args: { p_id: 4 } },
  ])
  equal(w.logged, ['plaid /item/remove: 400 ITEM_ERROR ITEM_NOT_FOUND', 'plaid /item/remove: 500 API_ERROR INTERNAL_SERVER_ERROR'])
})

Deno.test('forget names nothing itself: an empty queue asks Plaid for nothing, and one that cannot be read says so', async () => {
  const empty = world({ env: { PLAID_ENV: 'production' }, rpc: () => ({ data: [], error: null }) })
  equal(await empty.post({ op: 'forget', user_id: USER, access_token: ACCESS, id: 7 }, { 'x-ingest-token': INGEST }), { status: 200, body: { queued: 0, removed: 0, gone: 0, failed: 0 } })
  equal([empty.asked, empty.rpcs], [[], [{ fn: 'plaid_removals_held', args: { p_env: 'production' } }]])
  const unread = world({ rpc: () => ({ data: null, error: { message: 'no' } }) })
  equal(await unread.forget(), { status: 502, body: { error: 'the queue was not read' } })
  equal(unread.asked, [])
})

Deno.test('Plaid is asked for a key once: the next call with the same key id is checked with the key that is held', async () => {
  const body = JSON.stringify(FINISHED, null, 2)
  const other = JSON.stringify({ ...FINISHED, webhook_code: 'EVENTS' }, null, 2)
  const w = world({ plaid: (path) => (path === '/webhook_verification_key/get' ? { body: KEY_REPLY } : { body: {} }) })
  equal((await w.nudge(body, await signed(body))).status, 200)
  equal((await w.nudge(other, await signed(other))).status, 200)
  equal(w.asked.map((call) => [call.path, call.body.key_id]), [['/webhook_verification_key/get', KID]])
  // The key that is held is the public one, and nothing else of Plaid's reply.
  equal([...w.keys], [[KID, { x: PUBLIC.x, y: PUBLIC.y, expired_at: null }]])
  // A held key still refuses what it did not sign, and that costs no call to Plaid.
  equal((await w.nudge(body, await signed(body, { key: OTHERS.privateKey }))).status, 401)
  equal((await w.nudge(other, await signed(body))).status, 401)
  equal(w.asked.length, 1)
  // Another key id is asked for, once.
  const second = 'a-second-key-id'
  equal((await w.nudge(body, await signed(body, { header: { kid: second } }))).status, 200)
  equal((await w.nudge(body, await signed(body, { header: { kid: second } }))).status, 200)
  equal(w.asked.map((call) => call.body.key_id), [KID, second])
})

Deno.test('a key Plaid marks as ended is not used and not held, and no more than a few keys are held', async () => {
  const body = JSON.stringify(FINISHED, null, 2)
  // Ended when Plaid gives it: refused, and asked for again the next time.
  const ended = world({ plaid: () => ({ body: { key: { ...KEY_REPLY.key, expired_at: NOW - 1 } } }) })
  equal((await ended.nudge(body, await signed(body))).status, 401)
  equal((await ended.nudge(body, await signed(body))).status, 401)
  equal([ended.asked.length, ended.keys.size], [2, 0])
  // Given with an end that is still to come: used until then, and dropped after.
  const keys = new Map<string, PlaidKey>()
  const plaid = () => ({ body: { key: { ...KEY_REPLY.key, expired_at: NOW + 600 } } })
  equal((await world({ keys, plaid }).nudge(body, await signed(body))).status, 200)
  const later = world({ keys, plaid, now: NOW + 601 })
  equal((await later.nudge(body, await signed(body, { claims: { iat: NOW + 600 } }))).status, 401)
  equal([later.asked, keys.size], [[], 0])
  // The keys that are held stay few, whatever key ids the calls name.
  const many = world({ plaid: () => ({ body: KEY_REPLY }) })
  for (let n = 0; n < MAX_KEYS + 3; n++) equal((await many.nudge(body, await signed(body, { header: { kid: `key-${n}` } }))).status, 200)
  equal(many.keys.size <= MAX_KEYS, true)
})
