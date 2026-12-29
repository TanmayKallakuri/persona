// Tests for core.ts. Run by hand:
//
//     deno test supabase/functions/github/core_test.ts
//
// No network and no database: the environment, the database call and fetch are stand-ins.

import { API, AUTH_URL, type Deps, handle, PAGE, toItem, TOKEN_URL } from './core.ts'

const BASE = 'https://project.supabase.co'
const STATE = 'ab'.repeat(32)
const LINK = 'cd'.repeat(32)
const VERIFIER = 'ef'.repeat(32)
const CHALLENGE = 'E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM'
const BACK = 'exp://127.0.0.1:8081/--/github'
const USER = '0b0e6f0a-1c2d-4e3f-8a9b-0c1d2e3f4a5b'
const CONNECTION = '1b0e6f0a-1c2d-4e3f-8a9b-0c1d2e3f4a5b'
const TOKEN = 'gho_token_that_must_not_leak'
const SECRET = 'client-secret-that-must-not-leak'
const REVOKE = `${API}/applications/client-id/token`

function equal(actual: unknown, expected: unknown, what = ''): void {
  const a = JSON.stringify(actual)
  const e = JSON.stringify(expected)
  if (a !== e) throw new Error(`${what}: got ${a}, expected ${e}`)
}

type Call = { fn: string; args: Record<string, unknown> }
type Sent = { url: string; method: string; headers: Record<string, string>; body: string }

// A project as GitHub tells it, with things Persona never keeps.
function repo(id: number, more: Record<string, unknown> = {}) {
  return {
    id, name: `project-${id}`, full_name: `somebody/project-${id}`, owner: { login: 'somebody' }, private: false,
    fork: false, description: 'A thing', language: 'Python', topics: ['robots'], created_at: '2026-01-02T03:04:05Z', ...more,
  }
}
const star = (id: number, at = '2026-05-06T07:08:09Z', more = {}) => ({ starred_at: at, repo: repo(id, more) })

function world(options: { env?: Record<string, string | undefined>; rpc?: Record<string, unknown>; github?: Record<string, [number, unknown]> } = {}) {
  const calls: Call[] = []
  const sent: Sent[] = []
  const env: Record<string, string | undefined> = {
    GITHUB_CLIENT_ID: 'client-id', GITHUB_CLIENT_SECRET: SECRET, SUPABASE_URL: BASE, INGEST_TOKEN: 'ingest-token', ...options.env,
  }
  const answers: Record<string, unknown> = {
    github_signin_peek: { challenge: CHALLENGE, verifier: VERIFIER, return_to: BACK },
    github_signin_answer: { link_code: LINK },
    github_signin_refused: { ended: true },
    github_token: { token: TOKEN, token_secret: CONNECTION },
    github_token_refused: { marked: true },
    github_items_keep: { new: 2 },
    ...options.rpc,
  }
  const github: Record<string, [number, unknown]> = {
    [TOKEN_URL]: [200, { access_token: TOKEN, scope: '', token_type: 'bearer' }],
    [`${API}/user`]: [200, { id: 42, login: 'ada', email: 'ada@example.com' }],
    [`${API}/user/starred`]: [200, [star(1)]],
    [`${API}/user/repos`]: [200, [repo(2)]],
    ...options.github,
  }
  const deps: Deps = {
    env: (name) => env[name],
    rpc: (fn, args) => {
      calls.push({ fn, args })
      const answer = answers[fn]
      return Promise.resolve(answer instanceof Error ? { data: null, error: { message: answer.message } } : { data: answer, error: null })
    },
    fetch: (input, init) => {
      sent.push({ url: input, method: init?.method ?? 'GET', headers: init?.headers as Record<string, string>, body: String(init?.body ?? '') })
      if (input === REVOKE) return Promise.resolve(new Response(null, { status: 204 }))
      const [status, body] = github[input.split('?')[0]]
      if (status === 0) return Promise.reject(new Error(`no answer, with ${TOKEN}`))
      return Promise.resolve(new Response(JSON.stringify(body), { status }))
    },
  }
  return { deps, calls, sent, fns: () => calls.map((call) => call.fn), urls: () => sent.map((request) => request.url) }
}

const open = (path: string, deps: Deps) => handle(new Request(`${BASE}/functions/v1/github/${path}`), deps)
const ask = (deps: Deps, body: unknown = { op: 'read', user_id: USER }, token = 'ingest-token') =>
  handle(new Request(`${BASE}/functions/v1/github`, { method: 'POST', headers: { 'x-ingest-token': token }, body: JSON.stringify(body) }), deps)

Deno.test('start sends the browser to GitHub with the proof key, and asks for no scope', async () => {
  const { deps, fns } = world()
  const response = await open(`start?state=${STATE}`, deps)
  equal(response.status, 302)
  const to = new URL(response.headers.get('Location')!)
  equal(`${to.origin}${to.pathname}`, AUTH_URL)
  equal(Object.fromEntries(to.searchParams), {
    client_id: 'client-id', redirect_uri: `${BASE}/functions/v1/github/callback`, state: STATE,
    code_challenge: CHALLENGE, code_challenge_method: 'S256', prompt: 'select_account',
  })
  equal(fns(), ['github_signin_peek'])
})

Deno.test('a state that is not waiting gets plain words, at the start and at the callback', async () => {
  for (const [state, rpc] of [['nonsense', {}], [STATE, { github_signin_peek: new Error('not waiting') }],
    [STATE, { github_signin_peek: { challenge: CHALLENGE, verifier: VERIFIER, return_to: 'https://evil.test/github' } }]] as const) {
    for (const door of ['start', 'callback']) {
      const { deps, sent } = world({ rpc })
      const response = await open(`${door}?state=${state}&code=x`, deps)
      equal([response.status, response.headers.get('Location'), sent.length], [400, null, 0])
    }
  }
})

Deno.test('the callback trades the code, hands the token to the database and the app gets a link code', async () => {
  const { deps, calls, sent } = world()
  const response = await open(`callback?state=${STATE}&code=the-code`, deps)
  equal([response.status, response.headers.get('Location')], [302, `${BACK}?github=ok&code=${LINK}`])
  equal(sent.map(({ method, url }) => `${method} ${url}`), [`POST ${TOKEN_URL}`, `GET ${API}/user`])
  equal(Object.fromEntries(new URLSearchParams(sent[0].body)), {
    client_id: 'client-id', client_secret: SECRET, code: 'the-code',
    redirect_uri: `${BASE}/functions/v1/github/callback`, code_verifier: VERIFIER,
  })
  equal(calls[1], { fn: 'github_signin_answer', args: { p_state: STATE, p_id: 42, p_login: 'ada', p_token: TOKEN } })
})

Deno.test('a person who says no is sent back with nothing kept, and any other error is a failure', async () => {
  for (const [query, outcome] of [['error=access_denied', 'cancelled'], ['error=application_suspended', 'failed'], ['', 'failed']]) {
    const { deps, sent, fns } = world()
    const response = await open(`callback?state=${STATE}&${query}`, deps)
    equal(response.headers.get('Location'), `${BACK}?github=${outcome}`)
    equal([sent.length, fns()], [0, ['github_signin_peek', 'github_signin_refused']])
  }
})

Deno.test('a code GitHub does not take ends the sign-in', async () => {
  for (const answer of [[200, { error: 'bad_verification_code' }], [500, 'broken'], [0, null]] as [number, unknown][]) {
    const { deps, fns } = world({ github: { [TOKEN_URL]: answer } })
    equal((await open(`callback?state=${STATE}&code=x`, deps)).headers.get('Location'), `${BACK}?github=failed`)
    equal(fns(), ['github_signin_peek', 'github_signin_refused'])
  }
})

Deno.test('a token that can do more than read, or that cannot be kept, is ended at GitHub and not stored', async () => {
  for (const [options, stored] of [
    [{ github: { [TOKEN_URL]: [200, { access_token: TOKEN, scope: 'repo' }] } }, false],
    [{ github: { [`${API}/user`]: [500, {}] } }, false],
    [{ rpc: { github_signin_answer: new Error(`refused ${TOKEN}`) } }, true],
  ] as [Parameters<typeof world>[0], boolean][]) {
    const { deps, sent, fns } = world(options)
    equal((await open(`callback?state=${STATE}&code=x`, deps)).headers.get('Location'), `${BACK}?github=failed`)
    const last = sent[sent.length - 1]
    equal([last.method, last.url, last.body], ['DELETE', REVOKE, JSON.stringify({ access_token: TOKEN })])
    equal([fns().includes('github_signin_answer'), fns().pop()], [stored, 'github_signin_refused'])
  }
})

Deno.test('a read asks GitHub with GET only, keeps one line for each project and answers with counts', async () => {
  const { deps, calls, sent } = world()
  const response = await ask(deps)
  equal([response.status, await response.json()], [200, { starred: 1, made: 1, new: 2 }])
  equal(sent.map(({ method, url }) => `${method} ${url}`), [
    `GET ${API}/user/starred?sort=created&direction=desc&per_page=${PAGE}`,
    `GET ${API}/user/repos?visibility=public&affiliation=owner&sort=created&direction=desc&per_page=${PAGE}`,
  ])
  equal([sent[0].headers.Accept, sent[0].headers.Authorization], ['application/vnd.github.star+json', `Bearer ${TOKEN}`])
  equal(calls[1], {
    fn: 'github_items_keep',
    args: {
      p_user_id: USER, p_token_secret: CONNECTION,
      p_items: [
        { ref: 'star:1', name: 'starred project-1 (Python, robots): A thing', at: '2026-05-06T07:08:09Z' },
        { ref: 'repo:2', name: 'made project-2 (Python, robots): A thing', at: '2026-01-02T03:04:05Z' },
      ],
      p_stars_from: null, p_repos_from: null,
    },
  })
})

Deno.test('a full page says how far back it reached', async () => {
  const full = Array.from({ length: PAGE }, (_, n) => star(n + 1, `2026-05-06T07:08:${String(59 - (n % 60)).padStart(2, '0')}Z`))
  const { deps, calls } = world({ github: { [`${API}/user/starred`]: [200, full] } })
  await ask(deps)
  equal([calls[1].args.p_stars_from, calls[1].args.p_repos_from], [full[PAGE - 1].starred_at, null])
  // When that cannot be told, nothing that was kept may be taken away.
  const odd = [...full.slice(1), { repo: null }]
  const other = world({ github: { [`${API}/user/starred`]: [200, odd] } })
  await ask(other.deps)
  equal(other.calls[1].args.p_stars_from, 'infinity')
})

Deno.test('what is not public, a fork and what is not understood make no item, and a line holds no link, address or owner', () => {
  const at = '2026-01-02T03:04:05Z'
  equal(toItem(repo(1, { private: true }), at, 'starred'), null)
  equal(toItem(repo(1, { private: undefined }), at, 'made'), null)
  equal(toItem(repo(1, { fork: true }), at, 'made'), null)
  equal(toItem(repo(1, { fork: true }), at, 'starred')?.ref, 'star:1')
  equal(toItem(repo(1, { name: ' ' }), at, 'starred'), null)
  for (const odd of [null, 'text', {}, { id: '1' }]) equal(toItem(odd, at, 'starred'), null)
  for (const odd of [null, 'yesterday', '2026-13-45T99:00:00Z']) equal(toItem(repo(1), odd, 'starred'), null)
  equal(
    toItem(repo(1, { description: 'Ask me\u0000 at ada@example.com or https://x.test/a?b www.y.test\nnow', topics: 'none', language: null }), at, 'made')?.name,
    'made project-1: Ask me at or now',
  )
  const long = toItem(repo(1, { name: 'n'.repeat(100), description: 'd'.repeat(5000), topics: Array(20).fill('t'.repeat(50)) }), at, 'starred')
  equal(long!.name.length < 500, true, 'the database takes 500')
})

Deno.test('a token GitHub no longer takes marks the connection, and any other failure keeps nothing and marks nothing', async () => {
  const gone = world({ github: { [`${API}/user/repos`]: [401, {}] } })
  const response = await ask(gone.deps)
  equal([response.status, await response.json()], [409, { error: 'needs_sign_in' }])
  equal(gone.calls[1], { fn: 'github_token_refused', args: { p_user_id: USER, p_token_secret: CONNECTION } })
  for (const answer of [[403, {}], [0, null], [200, { message: TOKEN }]] as [number, unknown][]) {
    const { deps, fns } = world({ github: { [`${API}/user/starred`]: answer } })
    const failed = await ask(deps)
    equal([failed.status, await failed.json()], [502, { error: 'GitHub did not answer' }])
    equal(fns(), ['github_token'])
  }
  const refused = await ask(world({ rpc: { github_items_keep: new Error('no') } }).deps)
  equal([refused.status, await refused.json()], [502, { error: 'the read was not kept' }])
})

Deno.test('the pipeline door takes the ingest token, one op and a user id, and nothing else', async () => {
  for (const [body, token, status] of [
    [{ op: 'read', user_id: USER }, 'wrong', 401], [{ op: 'token', user_id: USER }, 'ingest-token', 400],
    [{ op: 'read', user_id: 'me' }, 'ingest-token', 400], [[], 'ingest-token', 400],
  ] as [unknown, string, number][]) {
    const { deps, calls } = world()
    equal([(await ask(deps, body, token)).status, calls.length], [status, 0])
  }
  equal((await ask(world({ env: { INGEST_TOKEN: undefined } }).deps)).status, 503)
  const none = world({ rpc: { github_token: new Error('not connected') } })
  equal([(await ask(none.deps)).status, none.sent.length], [409, 0])
})

Deno.test('with no OAuth app set up the browser is told in plain words, and an unknown address is not found', async () => {
  const { deps, calls } = world({ env: { GITHUB_CLIENT_SECRET: undefined } })
  equal([(await open(`start?state=${STATE}`, deps)).status, calls.length], [503, 0])
  equal((await open('elsewhere', world().deps)).status, 404)
})

Deno.test('no reply holds the token, the client secret or the proof key', async () => {
  for (const options of [{}, { github: { [`${API}/user/starred`]: [0, null] } }, { rpc: { github_items_keep: new Error(TOKEN) } }] as Parameters<typeof world>[0][]) {
    const { deps } = world(options)
    for (const response of [await ask(deps), await open(`start?state=${STATE}`, deps), await open(`callback?state=${STATE}&code=x`, deps)]) {
      const told = `${await response.text()} ${response.headers.get('Location')}`
      for (const secret of [TOKEN, SECRET, VERIFIER]) equal(told.includes(secret), false, 'a secret was told')
    }
  }
})
