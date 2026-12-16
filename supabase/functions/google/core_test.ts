// Tests for core.ts. Run by hand:
//
//     deno test supabase/functions/google/core_test.ts
//
// No network and no database: the environment, the database call and fetch are stand-ins.

import { AUTH_URL, type Deps, handle, REVOKE_URL, SCOPES, TOKEN_URL } from './core.ts'

const BASE = 'https://project.supabase.co'
const STATE = 'ab'.repeat(32)
const LINK = 'cd'.repeat(32)
// The proof key of the sign-in, as the database hands it over. The function passes the
// two halves on and computes neither, so any well-formed pair will do here.
const VERIFIER = 'ef'.repeat(32)
const CHALLENGE = 'E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM'
const BACK = 'exp://127.0.0.1:8081/--/google'
const USER = '0b0e6f0a-1c2d-4e3f-8a9b-0c1d2e3f4a5b'
const REFRESH = '1//refresh-token-that-must-not-leak'
const ACCESS = 'ya29.access-token-that-must-not-leak'
const SECRET = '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leak'

function equal(actual: unknown, expected: unknown, what = ''): void {
  const a = JSON.stringify(actual)
  const e = JSON.stringify(expected)
  if (a !== e) throw new Error(`${what}: got ${a}, expected ${e}`)
}

function truthy(value: unknown, what: string): void {
  if (!value) throw new Error(what)
}

function idToken(claims: Record<string, unknown>): string {
  const part = (value: unknown) =>
    btoa(String.fromCharCode(...new TextEncoder().encode(JSON.stringify(value))))
      .replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
  return `${part({ alg: 'none' })}.${part(claims)}.signature`
}

type Call = { fn: string; args: Record<string, unknown> }
type Sent = { url: string; fields: Record<string, string> }

function world(options: {
  env?: Record<string, string | undefined>
  rpc?: Record<string, unknown | Error>
  google?: (sent: Sent) => Response
} = {}) {
  const calls: Call[] = []
  const sent: Sent[] = []
  const env: Record<string, string | undefined> = {
    GOOGLE_CLIENT_ID: 'client-id.apps.googleusercontent.com',
    GOOGLE_CLIENT_SECRET: SECRET,
    SUPABASE_URL: BASE,
    INGEST_TOKEN: 'ingest-token',
    ...options.env,
  }
  const answers: Record<string, unknown | Error> = {
    google_signin_peek: { waiting: true, challenge: CHALLENGE, verifier: VERIFIER, return_to: BACK },
    google_signin_answer: { return_to: BACK, link_code: LINK },
    google_signin_refused: { return_to: BACK },
    google_refresh_token: { refresh_token: REFRESH, scopes: ['openid'] },
    google_token_checked: { status: 'connected' },
    ...options.rpc,
  }
  const deps: Deps = {
    env: (name) => env[name],
    rpc: (fn, args) => {
      calls.push({ fn, args })
      const answer = answers[fn]
      return Promise.resolve(
        answer instanceof Error ? { data: null, error: { message: answer.message } } : { data: answer, error: null },
      )
    },
    fetch: (input, init) => {
      const fields = Object.fromEntries(new URLSearchParams(String(init?.body ?? '')))
      const request = { url: input, fields }
      sent.push(request)
      if (input === REVOKE_URL) return Promise.resolve(new Response('{}', { status: 200 }))
      return Promise.resolve(
        options.google
          ? options.google(request)
          : new Response(
            JSON.stringify({
              access_token: ACCESS,
              expires_in: 3599,
              refresh_token: REFRESH,
              scope: 'openid https://www.googleapis.com/auth/gmail.readonly',
              id_token: idToken({ sub: '1234567890', email: 'ada@example.com', email_verified: true, name: 'Ada Lovelace' }),
            }),
            { status: 200 },
          ),
      )
    },
  }
  return { deps, calls, sent }
}

const get = (path: string) => new Request(`${BASE}${path}`)
const post = (body: unknown, token = 'ingest-token') =>
  new Request(`${BASE}/google`, { method: 'POST', headers: { 'x-ingest-token': token }, body: JSON.stringify(body) })

async function told(response: Response): Promise<string> {
  // Everything a caller is shown: the status, where it is sent and the body.
  return `${response.status} ${response.headers.get('Location') ?? ''} ${await response.text()}`
}

function noSecretIn(text: string): void {
  for (const secret of [REFRESH, ACCESS, SECRET, VERIFIER]) {
    if (text.includes(secret)) throw new Error(`a secret is in what the caller is shown: ${text.slice(0, 80)}`)
  }
}

Deno.test('start sends the browser to Google with the state, the challenge and no secret', async () => {
  const { deps, calls, sent } = world()
  const response = await handle(get(`/google/start?state=${STATE}`), deps)
  equal(response.status, 302)
  const to = new URL(response.headers.get('Location')!)
  equal(`${to.origin}${to.pathname}`, AUTH_URL)
  equal(to.searchParams.get('state'), STATE)
  equal(to.searchParams.get('redirect_uri'), `${BASE}/functions/v1/google/callback`)
  equal(to.searchParams.get('response_type'), 'code')
  equal(to.searchParams.get('access_type'), 'offline')
  truthy(to.searchParams.get('prompt')!.split(' ').includes('consent'), 'consent is asked for every time')
  equal(to.searchParams.get('scope'), SCOPES.join(' '))
  equal(to.searchParams.get('client_id'), 'client-id.apps.googleusercontent.com')
  // The proof key: the challenge goes to Google, the verifier stays behind.
  equal([to.searchParams.get('code_challenge'), to.searchParams.get('code_challenge_method')], [CHALLENGE, 'S256'])
  equal(calls, [{ fn: 'google_signin_peek', args: { p_state: STATE } }])
  equal(sent, [])
  noSecretIn(await told(response))
})

Deno.test('every scope asked for is read only', () => {
  for (const scope of SCOPES) {
    truthy(['openid', 'email', 'profile'].includes(scope) || scope.endsWith('.readonly'), `${scope} is not read only`)
  }
})

Deno.test('start refuses a state that is not waiting, and one that is no state', async () => {
  const gone = world({ rpc: { google_signin_peek: new Error('this sign-in is not waiting') } })
  equal((await handle(get(`/google/start?state=${STATE}`), gone.deps)).status, 400)
  for (const state of ['', 'short', STATE.toUpperCase(), `${STATE}0`, "' or 1=1"]) {
    const { deps, calls } = world()
    equal((await handle(get(`/google/start?state=${encodeURIComponent(state)}`), deps)).status, 400, state)
    equal(calls, [], 'the database is not asked about it')
  }
  // A sign-in the database describes badly is not started either.
  const whole = { waiting: true, challenge: CHALLENGE, verifier: VERIFIER, return_to: BACK }
  for (const peek of [
    { ...whole, challenge: undefined }, { ...whole, challenge: `${CHALLENGE}=` }, { ...whole, challenge: VERIFIER },
    { ...whole, verifier: undefined }, { ...whole, verifier: 'short' }, { ...whole, return_to: undefined }, null, 'yes',
  ]) {
    const odd = world({ rpc: { google_signin_peek: peek } })
    const response = await handle(get(`/google/start?state=${STATE}`), odd.deps)
    equal([response.status, response.headers.get('Location')], [400, null], JSON.stringify(peek))
  }
})

Deno.test('a callback for a sign-in that is not waiting trades nothing and ends nothing', async () => {
  // Google's answer came late, or the same address was opened a second time.
  const { deps, calls, sent } = world({ rpc: { google_signin_peek: new Error('this sign-in is not waiting') } })
  for (const query of [`state=${STATE}&code=4/the-code`, `state=${STATE}&error=access_denied`]) {
    const response = await handle(get(`/google/callback?${query}`), deps)
    equal([response.status, response.headers.get('Location')], [400, null], query)
  }
  equal(calls.map((call) => call.fn), ['google_signin_peek', 'google_signin_peek'], 'an answered sign-in is not ended')
  equal(sent, [], 'no code is traded')
})

Deno.test('a person is shown plain words and the pipeline is sent JSON', async () => {
  const gone = world({ rpc: { google_signin_peek: new Error('this sign-in is not waiting') } })
  for (const request of [get(`/google/start?state=${STATE}`), get(`/google/callback?state=${STATE}&code=c`), get('/google/start?state=x')]) {
    const response = await handle(request, gone.deps)
    equal(response.headers.get('Content-Type'), 'text/plain; charset=utf-8')
    equal(await response.text(), 'This sign-in has ended. Go back to Persona and try again.')
  }
  const unset = world({ env: { GOOGLE_CLIENT_ID: undefined } })
  const broken = await handle(get(`/google/start?state=${STATE}`), unset.deps)
  equal([broken.status, await broken.text()], [503, 'Google could not be connected just now. Go back to Persona and try again.'])
  const refused = await handle(post({ op: 'access_token', user_id: USER }, 'wrong'), world().deps)
  equal([refused.headers.get('Content-Type'), await refused.json()], ['application/json', { error: 'invalid token' }])
  const down = await handle(post({ op: 'access_token', user_id: USER }), unset.deps)
  equal([down.status, down.headers.get('Content-Type')], [503, 'application/json'])
})

Deno.test('the callback trades the code, keeps the token through the database and sends the app a link code', async () => {
  const { deps, calls, sent } = world()
  const response = await handle(get(`/google/callback?state=${STATE}&code=4/the-code&scope=x`), deps)
  equal(response.status, 302)
  equal(response.headers.get('Location'), `${BACK}?google=ok&code=${LINK}`)
  equal(sent.length, 1)
  equal(sent[0].url, TOKEN_URL)
  equal(sent[0].fields, {
    code: '4/the-code',
    client_id: 'client-id.apps.googleusercontent.com',
    client_secret: SECRET,
    redirect_uri: `${BASE}/functions/v1/google/callback`,
    grant_type: 'authorization_code',
    code_verifier: VERIFIER,
  })
  equal(calls, [{ fn: 'google_signin_peek', args: { p_state: STATE } }, {
    fn: 'google_signin_answer',
    args: {
      p_state: STATE,
      p_sub: '1234567890',
      p_email: 'ada@example.com',
      p_name: 'Ada Lovelace',
      p_scopes: ['openid', 'https://www.googleapis.com/auth/gmail.readonly'],
      p_refresh_token: REFRESH,
    },
  }])
  noSecretIn(await told(response))
})

Deno.test('a user who says no at Google is sent back with nothing kept', async () => {
  for (const query of [`state=${STATE}&error=access_denied`, `state=${STATE}`, `state=${STATE}&error=x&code=4/code`]) {
    const { deps, calls, sent } = world()
    const response = await handle(get(`/google/callback?${query}`), deps)
    equal(response.headers.get('Location'), `${BACK}?google=cancelled`, query)
    equal(calls.slice(1), [{ fn: 'google_signin_refused', args: { p_state: STATE } }])
    equal(sent, [], 'no code is traded')
  }
})

Deno.test('a trade Google refuses ends the sign-in as failed', async () => {
  const { deps, calls } = world({ google: () => new Response('{"error":"invalid_grant"}', { status: 400 }) })
  const response = await handle(get(`/google/callback?state=${STATE}&code=4/code`), deps)
  equal(response.headers.get('Location'), `${BACK}?google=failed`)
  equal(calls.map((call) => call.fn), ['google_signin_peek', 'google_signin_refused'])
})

Deno.test('tokens that cannot be kept are taken back at Google and nothing is stored', async () => {
  const full = { access_token: ACCESS, refresh_token: REFRESH, scope: 'openid', id_token: idToken({ sub: '123' }) }
  const cases: Array<[string, Record<string, unknown>, string]> = [
    ['no refresh token', { ...full, refresh_token: undefined }, ACCESS],
    ['no account', { ...full, id_token: idToken({ email: 'a@b.co' }) }, REFRESH],
    ['an id token that is no token', { ...full, id_token: 'nonsense' }, REFRESH],
    ['no scope', { ...full, scope: '' }, REFRESH],
  ]
  for (const [what, body, revoked] of cases) {
    const { deps, calls, sent } = world({ google: () => new Response(JSON.stringify(body), { status: 200 }) })
    const response = await handle(get(`/google/callback?state=${STATE}&code=4/code`), deps)
    equal(response.headers.get('Location'), `${BACK}?google=failed`, what)
    equal(calls.map((call) => call.fn), ['google_signin_peek', 'google_signin_refused'], what)
    equal(sent.map((request) => request.url), [TOKEN_URL, REVOKE_URL], what)
    equal(sent[1].fields, { token: revoked }, what)
    noSecretIn(await told(response))
  }
})

Deno.test('a token the database does not take is taken back, and the app is told it failed', async () => {
  for (const answer of [new Error('this sign-in is not waiting'), { return_to: BACK }, { return_to: BACK, link_code: 7 }, null]) {
    const { deps, calls, sent } = world({ rpc: { google_signin_answer: answer } })
    const response = await handle(get(`/google/callback?state=${STATE}&code=4/code`), deps)
    equal([response.status, response.headers.get('Location')], [302, `${BACK}?google=failed`])
    equal(calls.map((call) => call.fn), ['google_signin_peek', 'google_signin_answer', 'google_signin_refused'])
    equal(sent.map((request) => request.url), [TOKEN_URL, REVOKE_URL])
    equal(sent[1].fields, { token: REFRESH })
    noSecretIn(await told(response))
  }
})

Deno.test('the browser is only ever sent back to the app itself', async () => {
  const peek = (back: unknown) => ({ waiting: true, challenge: CHALLENGE, verifier: VERIFIER, return_to: back })
  // A web page, an address with a query, another path, and above all a host somebody
  // else chose: Expo Go would load that host's app and hand it the link code.
  for (const back of [
    'https://evil.example/collect', 'javascript:alert(1)', '', null,
    'exp://127.0.0.1:8081/--/google?x=1', 'exp://127.0.0.1:8081/--/other', 'exp://127.0.0.1:8081/google',
    'exp://127.0.0.1/--/google', 'exp://evil.example:8081/--/google', 'exp://127.0.0.1.evil.example:8081/--/google',
    'exp://8.8.8.8:8081/--/google', 'exp://172.32.0.1:8081/--/google', 'exp://192.169.1.1:8081/--/google',
    'exp://user@127.0.0.1:8081/--/google', 'exps://127.0.0.1:8081/--/google', 'persona://google/more',
    'persona://evil', 'PERSONA://google', 'persona://google\n',
    'https://evil.example/persona://google', 'xpersona://google', 'aexp://127.0.0.1:8081/--/google',
    // An address on the network: on shared Wi-Fi that can be somebody else's laptop.
    'exp://192.168.1.20:8081/--/google', 'exp://10.0.0.7:8081/--/google', 'exp://172.16.5.4:8081/--/google',
    'exp://127.0.0.2:8081/--/google',
  ]) {
    const { deps, calls, sent } = world({ rpc: { google_signin_peek: peek(back) } })
    for (const path of [`/google/callback?state=${STATE}&code=4/code`, `/google/callback?state=${STATE}&error=access_denied`, `/google/start?state=${STATE}`]) {
      const response = await handle(get(path), deps)
      equal([response.status, response.headers.get('Location')], [400, null], `${String(back)} ${path}`)
    }
    equal([calls.filter((call) => call.fn !== 'google_signin_peek'), sent], [[], []], `${String(back)}: nothing is traded or ended`)
  }
  // The built app, and Expo Go on the machine it runs on.
  for (const back of ['persona://google', 'exp://localhost:19000/--/google', 'exp://127.0.0.1:8081/--/google']) {
    const { deps } = world({ rpc: { google_signin_peek: peek(back) } })
    const cancelled = await handle(get(`/google/callback?state=${STATE}&error=access_denied`), deps)
    equal(cancelled.headers.get('Location'), `${back}?google=cancelled`)
    const done = await handle(get(`/google/callback?state=${STATE}&code=4/code`), deps)
    equal(done.headers.get('Location'), `${back}?google=ok&code=${LINK}`)
  }
})

Deno.test('an unverified address is not kept as the account address', async () => {
  const body = {
    access_token: ACCESS, refresh_token: REFRESH, scope: 'openid',
    id_token: idToken({ sub: '123', email: 'not-yet@example.com', email_verified: false, name: 'Zoë Ünïcode' }),
  }
  const { deps, calls } = world({ google: () => new Response(JSON.stringify(body), { status: 200 }) })
  await handle(get(`/google/callback?state=${STATE}&code=4/code`), deps)
  equal([calls[1].args.p_email, calls[1].args.p_name], [null, 'Zoë Ünïcode'])
  // Nor is one Google says nothing about, or says something odd about.
  for (const verified of [undefined, 'true', 1, null]) {
    const silent = { ...body, id_token: idToken({ sub: '123', email: 'who@example.com', email_verified: verified }) }
    const other = world({ google: () => new Response(JSON.stringify(silent), { status: 200 }) })
    await handle(get(`/google/callback?state=${STATE}&code=4/code`), other.deps)
    equal([other.calls[1].fn, other.calls[1].args.p_email], ['google_signin_answer', null], String(verified))
  }
})

Deno.test('the pipeline gets an access token with the ingest token and never the refresh token', async () => {
  const { deps, calls, sent } = world({ google: () => new Response(JSON.stringify({ access_token: ACCESS, expires_in: 3599 }), { status: 200 }) })
  const response = await handle(post({ op: 'access_token', user_id: USER }), deps)
  equal(response.status, 200)
  const body = await response.json()
  equal(body, { access_token: ACCESS, expires_in: 3599, scopes: ['openid'] })
  equal(sent[0].fields, {
    client_id: 'client-id.apps.googleusercontent.com',
    client_secret: SECRET,
    grant_type: 'refresh_token',
    refresh_token: REFRESH,
  })
  equal(calls, [
    { fn: 'google_refresh_token', args: { p_user_id: USER } },
    { fn: 'google_token_checked', args: { p_user_id: USER, p_valid: true } },
  ])
  truthy(!JSON.stringify(body).includes(REFRESH) && !JSON.stringify(body).includes(SECRET), 'no refresh token and no client secret')
})

Deno.test('the pipeline door is shut without the ingest token', async () => {
  for (const token of ['', 'wrong', 'ingest-token2', 'ingest-toke']) {
    const { deps, calls, sent } = world()
    equal((await handle(post({ op: 'access_token', user_id: USER }, token), deps)).status, 401, token)
    equal([calls, sent], [[], []])
  }
  const unset = world({ env: { INGEST_TOKEN: undefined } })
  equal((await handle(post({ op: 'access_token', user_id: USER }, ''), unset.deps)).status, 503)
})

Deno.test('the pipeline door takes one op and a user id, and nothing else', async () => {
  for (const body of [{ op: 'refresh_token', user_id: USER }, { op: 'access_token' }, { op: 'access_token', user_id: 'me' }, [], 'x']) {
    const { deps, calls } = world()
    equal((await handle(post(body), deps)).status, 400, JSON.stringify(body))
    equal(calls, [])
  }
})

Deno.test('a user with no connected account gets no token, and Google is not asked', async () => {
  const { deps, sent } = world({ rpc: { google_refresh_token: new Error('Google is not connected for this user') } })
  const response = await handle(post({ op: 'access_token', user_id: USER }), deps)
  equal([response.status, await response.json()], [409, { error: 'not_connected' }])
  equal(sent, [])
})

Deno.test('a token Google no longer takes marks the account, and any other failure does not', async () => {
  const gone = world({ google: () => new Response('{"error":"invalid_grant","error_description":"Token has been revoked"}', { status: 400 }) })
  const response = await handle(post({ op: 'access_token', user_id: USER }), gone.deps)
  equal([response.status, await response.json()], [409, { error: 'needs_sign_in' }])
  equal(gone.calls[1], { fn: 'google_token_checked', args: { p_user_id: USER, p_valid: false } })

  for (const google of [
    () => new Response('{"error":"internal_failure"}', { status: 500 }),
    () => new Response('not json', { status: 200 }),
    () => { throw new Error(`network down ${REFRESH}`) },
  ]) {
    const down = world({ google })
    const failed = await handle(post({ op: 'access_token', user_id: USER }), down.deps)
    equal(failed.status, 502)
    equal(down.calls.map((call) => call.fn), ['google_refresh_token'], 'the account is not marked')
    noSecretIn(await told(failed))
  }
})

Deno.test('with no Google client set up, every door says so and does nothing', async () => {
  for (const missing of ['GOOGLE_CLIENT_ID', 'GOOGLE_CLIENT_SECRET', 'SUPABASE_URL']) {
    for (const request of [get(`/google/start?state=${STATE}`), get(`/google/callback?state=${STATE}&code=c`), post({ op: 'access_token', user_id: USER })]) {
      const { deps, calls, sent } = world({ env: { [missing]: undefined } })
      equal((await handle(request, deps)).status, 503, missing)
      equal([calls, sent], [[], []])
    }
  }
})

Deno.test('any other address or method is not found', async () => {
  const { deps, calls } = world()
  for (const request of [
    get('/google'), get('/google/other'), get('/elsewhere/start'),
    new Request(`${BASE}/google/start?state=${STATE}`, { method: 'POST' }),
    new Request(`${BASE}/google/callback?state=${STATE}&code=c`, { method: 'POST' }),
  ]) {
    equal((await handle(request, deps)).status, 404, request.url)
  }
  equal(calls, [])
})

Deno.test('a failure inside is answered in fixed words', async () => {
  const { deps } = world()
  deps.rpc = () => Promise.reject(new Error(`the database said ${REFRESH}`))
  const response = await handle(get(`/google/start?state=${STATE}`), deps)
  equal(response.status, 500)
  noSecretIn(await told(response))
})
