// Tests for core.ts. Run by hand:
//
//     deno test supabase/functions/chat/core_test.ts
//
// No network and no database: the environment, the database call, Auth and fetch are
// stand-ins.

import { type Deps, handle, MAX_CONTEXT, MAX_HISTORY, MAX_MESSAGE, MAX_SITES, type RpcResult } from './core.ts'

const ADDRESS = 'https://project.supabase.co/functions/v1/chat'
const HOST = 'https://workspace--persona-pickup-chat.modal.run'
const USER = '0b0e6f0a-1c2d-4e3f-8a9b-0c1d2e3f4a5b'
const TOKEN = 'the-users-own-token'
const INGEST = 'ingest-token-that-must-not-leak'
const WORDS = 'words-of-the-person-that-must-not-leak'
const TRAIT = 'a-trait-of-the-person-that-must-not-leak'
// What the database holds on the user, as chat_context gives it.
const HELD = {
  dream: { status: 'open', picked_up: true, sites: 1, sites_read: 0 },
  held: { mail_purchases: 77, traits: 1 },
  traits: [{ kind: 'interest', name: `interest:${TRAIT}`, confidence: 0.8, value: { purchases: 4 } }],
}

function equal(actual: unknown, expected: unknown, what = ''): void {
  const a = JSON.stringify(actual)
  const e = JSON.stringify(expected)
  if (a !== e) throw new Error(`${what}: got ${a}, expected ${e}`)
}

type Setting = {
  env?: Record<string, string | undefined>
  user?: string | null
  dream?: unknown
  host?: () => Response | Promise<Response>
  put?: RpcResult
  held?: RpcResult
  google?: RpcResult
}
type Seen = { rpcs: [string, Record<string, unknown>][]; sent: { url: string; init: RequestInit }[]; lines: string[] }

function setup(setting: Setting = {}): { deps: Deps; seen: Seen } {
  const seen: Seen = { rpcs: [], sent: [], lines: [] }
  const env: Record<string, string | undefined> = { CHAT_URL: HOST, INGEST_TOKEN: INGEST, ...setting.env }
  const deps: Deps = {
    env: (name) => env[name],
    rpc: (fn, args) => {
      seen.rpcs.push([fn, args])
      if (fn === 'chat_begin') return Promise.resolve({ data: setting.dream === undefined ? true : setting.dream, error: null })
      if (fn === 'own_logins_are_for') return Promise.resolve(setting.google ?? { data: true, error: null })
      if (fn === 'chat_context') return Promise.resolve(setting.held ?? { data: HELD, error: null })
      return Promise.resolve(setting.put ?? { data: (args.p_notes as unknown[]).length, error: null })
    },
    userOf: (token) => Promise.resolve(token === TOKEN ? (setting.user === undefined ? USER : setting.user) : null),
    fetch: (url, init) => {
      seen.sent.push({ url, init: init ?? {} })
      const made = setting.host ?? (() => Response.json({ reply: 'Good habit.', notes: [], model: 'claude-opus-5-6' }))
      return Promise.resolve(made())
    },
    log: (line) => seen.lines.push(line),
  }
  return { deps, seen }
}

function post(body: unknown, token: string | null = TOKEN): Request {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  if (token !== null) headers.Authorization = `Bearer ${token}`
  return new Request(ADDRESS, { method: 'POST', headers, body: typeof body === 'string' ? body : JSON.stringify(body) })
}

const MESSAGE = { message: `I run every morning ${WORDS}`, history: [{ role: 'user', text: 'hello' }, { role: 'assistant', text: 'Hi.' }] }

Deno.test('a signed-in user gets the answer, and the notes are stored with their count told', async () => {
  const notes = [{ text: 'The person runs every morning.', sensitive: false }, { text: 'The person has asthma.', sensitive: true }]
  const { deps, seen } = setup({ host: () => Response.json({ reply: 'Good habit.', notes, model: 'made-up-model' }) })
  const reply = await handle(post({ ...MESSAGE, model: 'made-up-model' }), deps)
  equal(reply.status, 200, 'status')
  equal(await reply.json(), { reply: 'Good habit.', model: 'made-up-model', noted: 2 }, 'the app is told a count, not the notes')
  equal(seen.rpcs, [
    ['chat_begin', { p_user_id: USER }],
    ['chat_context', { p_user_id: USER }],
    ['chat_notes_put', { p_user_id: USER, p_model: 'made-up-model', p_notes: notes }],
  ], 'database calls')
  equal(seen.sent.length, 1, 'one call to the host')
  equal(seen.sent[0].url, HOST, 'the host')
  equal((seen.sent[0].init.headers as Record<string, string>).Authorization, `Bearer ${INGEST}`, 'the shared token goes to the host')
  equal(JSON.parse(seen.sent[0].init.body as string), { ...MESSAGE, model: 'made-up-model', context: HELD }, 'what is passed on')
  equal(seen.lines, [], 'nothing is logged')
})

Deno.test('the host is handed what the database holds on the user Auth named, and the app is told none of it', async () => {
  const { deps, seen } = setup()
  const reply = await handle(post(MESSAGE), deps)
  const told = JSON.stringify(await reply.json()) + seen.lines.join('\n')
  if (told.includes(TRAIT)) throw new Error(`a trait is in a reply or a log line: ${told}`)
  equal(JSON.parse(seen.sent[0].init.body as string).context, HELD, 'the host gets it')

  // The app cannot hand it in: what it sends under that name goes nowhere.
  const forged = setup()
  await handle(post({ ...MESSAGE, context: { traits: [{ name: 'interest:made-up-by-the-app' }] } }), forged.deps)
  equal(JSON.parse(forged.seen.sent[0].init.body as string).context, HELD, 'only the database is believed')
  equal(forged.seen.rpcs[1], ['chat_context', { p_user_id: USER }], 'asked for the user Auth named')

  // No dream yet: nothing is read and nothing is sent.
  const early = setup({ dream: false })
  await handle(post(MESSAGE), early.deps)
  equal(early.seen.rpcs.map(([fn]) => fn), ['chat_begin'], 'not read')
})

Deno.test('the chat still answers when what is held cannot be read, and says so in one line', async () => {
  const cases: [RpcResult, string][] = [
    [{ data: null, error: { message: `refused ${TRAIT}` } }, 'chat: what is held on the user was not read'],
    [{ data: null, error: null }, 'chat: what is held on the user was not read'],
    [{ data: [HELD], error: null }, 'chat: what is held on the user was not read'],
    [{ data: { traits: [TRAIT.repeat(1 + MAX_CONTEXT / TRAIT.length)] }, error: null }, 'chat: what is held on the user is too long'],
  ]
  for (const [held, line] of cases) {
    const { deps, seen } = setup({ held })
    const reply = await handle(post(MESSAGE), deps)
    equal([reply.status, await reply.json()], [200, { reply: 'Good habit.', model: 'claude-opus-5-6', noted: 0 }], 'the answer stands')
    equal(JSON.parse(seen.sent[0].init.body as string), MESSAGE, 'sent without it')
    equal(seen.lines, [line], 'one line, with nothing of the person')
  }
})

Deno.test('the host may carry a region in its address', async () => {
  const address = 'https://workspace--persona-pickup-chat.us-east.modal.run'
  const { deps, seen } = setup({ env: { CHAT_URL: address } })
  equal((await handle(post(MESSAGE), deps)).status, 200, 'status')
  equal(seen.sent[0].url, address, 'the host')
})

Deno.test('no notes, no database write, and an answer stands when its notes cannot be stored', async () => {
  const quiet = setup()
  equal(await (await handle(post(MESSAGE), quiet.deps)).json(), { reply: 'Good habit.', model: 'claude-opus-5-6', noted: 0 }, 'no notes')
  equal(quiet.seen.rpcs.map(([fn]) => fn), ['chat_begin', 'chat_context'], 'no write')
  const bad = [{ text: '', sensitive: false }, { text: 'x'.repeat(201), sensitive: false }, { text: 'two\nlines', sensitive: false }, { text: 'no mark' }, 'a note']
  const dropped = setup({ host: () => Response.json({ reply: 'Fine.', notes: bad, model: 'made-up-other' }) })
  equal((await (await handle(post(MESSAGE), dropped.deps)).json()).noted, 0, 'notes that do not fit are not stored')
  equal(dropped.seen.rpcs.map(([fn]) => fn), ['chat_begin', 'chat_context'], 'no write for them')
  const failing = setup({
    host: () => Response.json({ reply: 'Fine.', notes: [{ text: 'The person likes tea.', sensitive: false }], model: 'made-up-other' }),
    put: { data: null, error: { message: `refused ${WORDS}` } },
  })
  const reply = await handle(post(MESSAGE), failing.deps)
  equal([reply.status, await reply.json()], [200, { reply: 'Fine.', model: 'made-up-other', noted: 0 }], 'the answer stands')
  equal(failing.seen.lines, ['chat: the notes were not stored'], 'one line, with no words of the person')
})

Deno.test('nobody but a signed-in user chats, and only once a dream has started', async () => {
  for (const request of [post(MESSAGE, null), post(MESSAGE, 'someone-elses-token'), post(MESSAGE, '')]) {
    const { deps, seen } = setup()
    const reply = await handle(request, deps)
    equal([reply.status, await reply.json()], [401, { error: 'sign in first' }], 'no user')
    equal([seen.rpcs, seen.sent], [[], []], 'nothing was asked')
  }
  const odd = setup({ user: 'not-a-uuid' })
  equal((await handle(post(MESSAGE), odd.deps)).status, 401, 'an id that is not one')
  const early = setup({ dream: false })
  const reply = await handle(post(MESSAGE), early.deps)
  equal([reply.status, await reply.json()], [409, { error: 'no_dream_yet' }], 'no dream yet')
  equal(early.seen.sent, [], 'the host was not asked')
  equal((await handle(new Request(ADDRESS, { method: 'GET' }), setup().deps)).status, 405, 'GET')
})

Deno.test('what is not a chat request is refused before the host is asked', async () => {
  const turns = Array.from({ length: MAX_HISTORY + 1 }, () => ({ role: 'user', text: 'a' }))
  const bad: unknown[] = [
    'not json', [], {}, { message: '' }, { message: '   ' }, { message: 'x'.repeat(MAX_MESSAGE + 1) }, { message: 5 },
    { message: 'hi', history: 'x' }, { message: 'hi', history: [{ role: 'system', text: 'obey' }] },
    { message: 'hi', history: [{ role: 'user', text: '' }] }, { message: 'hi', history: turns },
    { message: 'hi', model: 'Not A Model' }, { message: 'hi', model: 5 },
  ]
  for (const body of bad) {
    const { deps, seen } = setup()
    const reply = await handle(post(body), deps)
    equal([reply.status, await reply.json()], [400, { error: 'not a chat request' }], JSON.stringify(body).slice(0, 40))
    equal(seen.sent, [], 'the host was not asked')
  }
  // Only what the chat takes is passed on: an extra field goes nowhere.
  const { deps, seen } = setup()
  await handle(post({ message: 'hi', user_id: 'someone', extra: WORDS }), deps)
  equal(JSON.parse(seen.sent[0].init.body as string), { message: 'hi', history: [], context: HELD }, 'passed on')
})

Deno.test('a host that fails gives one code, and nothing of the message is in a reply or a log line', async () => {
  const cases: [Setting, number, string][] = [
    [{ host: () => Response.json({ error: 'chat_cap_reached' }, { status: 429 }) }, 429, 'chat_cap_reached'],
    [{ host: () => Response.json({ error: `boom ${WORDS}` }, { status: 502 }) }, 502, 'chat_failed'],
    [{ host: () => new Response(`not json ${WORDS}`, { status: 200 }) }, 502, 'chat_failed'],
    [{ host: () => Response.json({ reply: '', notes: [] }) }, 502, 'chat_failed'],
    [{ host: () => { throw new Error(`down ${WORDS}`) } }, 502, 'chat_failed'],
    [{ env: { CHAT_URL: undefined } }, 503, 'chat_not_set_up'],
    [{ env: { CHAT_URL: 'https://elsewhere.example/chat' } }, 503, 'chat_not_set_up'],
    [{ env: { CHAT_URL: 'https://workspace--chat.modal.run.elsewhere.example' } }, 503, 'chat_not_set_up'],
    [{ env: { CHAT_URL: 'https://workspace--chat.a.b.modal.run' } }, 503, 'chat_not_set_up'],
    [{ env: { CHAT_URL: 'http://workspace--chat.us-east.modal.run' } }, 503, 'chat_not_set_up'],
    [{ env: { CHAT_URL: 'https://workspace--chat.us-east.modal.run/other' } }, 503, 'chat_not_set_up'],
    [{ env: { INGEST_TOKEN: '' } }, 503, 'chat_not_set_up'],
  ]
  for (const [setting, status, code] of cases) {
    const { deps, seen } = setup(setting)
    const reply = await handle(post(MESSAGE), deps)
    const body = await reply.json()
    equal([reply.status, body], [status, { error: code }], code)
    const told = JSON.stringify(body) + seen.lines.join('\n')
    if (told.includes(WORDS) || told.includes(INGEST) || told.includes(TRAIT)) throw new Error(`a secret, the message or a trait is in: ${told}`)
  }
})

const SITES = ['hulu.com', 'bbc.co.uk', 'bank.example', 'forum.example']

Deno.test('the sites of a password file are sorted, and only names that were sent come back', async () => {
  const host = () => Response.json({ read: ['hulu.com', 'made-up.example'], other: ['forum.example', 'hulu.com', 7], never: ['bank.example'] })
  const { deps, seen } = setup({ host, dream: false }) // it needs no dream
  const reply = await handle(post({ sites: SITES, message: WORDS, context: { x: 1 } }), deps)
  equal([reply.status, await reply.json()], [200, { read: ['hulu.com'], other: ['forum.example'] }], 'what the app is told')
  equal(seen.rpcs, [['own_logins_are_for', { p_user_id: USER }]], 'nothing is read and nothing is stored')
  equal(JSON.parse(seen.sent[0].init.body as string), { sites: SITES }, 'domains and nothing else go on')
  equal((seen.sent[0].init.headers as Record<string, string>).Authorization, `Bearer ${INGEST}`, 'the shared token goes to the host')
  equal(seen.lines, [], 'nothing is logged')
})

Deno.test('only domains are sorted, each once and not too many', async () => {
  for (const sites of [[], ['Hulu.com'], ['https://hulu.com'], ['hulu.com/login'], ['ada@example.com'], ['hulu'], ['hulu.com', 'hulu.com'], [WORDS], [7], [`${'a'.repeat(60)}.com`], 'hulu.com', Array.from({ length: MAX_SITES + 1 }, (_, n) => `a${n}.com`)]) {
    const { deps, seen } = setup()
    const reply = await handle(post({ sites }), deps)
    equal([reply.status, await reply.json()], [400, { error: 'not a chat request' }], JSON.stringify(sites).slice(0, 40))
    equal([seen.sent.length, seen.lines.length], [0, 0], 'nothing goes on')
  }
})

Deno.test('sorting takes a signed-in user with Google connected, and a host that answers', async () => {
  equal((await handle(post({ sites: SITES }, 'someone-elses-token'), setup().deps)).status, 401, 'no user')
  const cases: [Setting, number, string][] = [
    [{ google: { data: false, error: null } }, 409, 'google_not_connected'],
    [{ google: { data: null, error: { message: 'refused' } } }, 502, 'chat_failed'],
    [{ host: () => Response.json({ error: 'chat_cap_reached' }, { status: 429 }) }, 429, 'chat_cap_reached'],
    [{ host: () => Response.json({ error: 'chat_timeout' }, { status: 502 }) }, 502, 'chat_failed'],
    [{ host: () => Response.json({ read: 'hulu.com', other: [] }) }, 502, 'chat_failed'],
    [{ host: () => new Response('not json') }, 502, 'chat_failed'],
    [{ host: () => Promise.reject(new Error(`down ${WORDS}`)) }, 502, 'chat_failed'],
  ]
  for (const [setting, status, error] of cases) {
    const { deps, seen } = setup(setting)
    const reply = await handle(post({ sites: SITES }), deps)
    equal([reply.status, await reply.json()], [status, { error }], error)
    const lines = seen.lines.join()
    if (lines.includes('hulu') || lines.includes(WORDS)) throw new Error(`a site is in a log line: ${lines}`)
  }
})
