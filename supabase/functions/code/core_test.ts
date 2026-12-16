// Tests for core.ts. Run by hand:
//
//     deno test supabase/functions/code/core_test.ts
//
// No network and no database: the database call is a stand-in.

import { handle, MAX_BODY } from './core.ts'

const ADDRESS = 'https://project.supabase.co/functions/v1/code'
const TOKEN = 'forwarding-token-that-must-not-leak'
const TEXT = 'Your Example code is 482913. Do not share it.'

function equal(actual: unknown, expected: unknown, what = ''): void {
  const a = JSON.stringify(actual)
  const e = JSON.stringify(expected)
  if (a !== e) throw new Error(`${what}: got ${a}, expected ${e}`)
}

async function send(init: RequestInit, fails = false) {
  const put: string[][] = []
  const logged: string[] = []
  const response = await handle(
    new Request(ADDRESS, init),
    (token, text) => {
      put.push([token, text])
      return fails ? Promise.reject(new Error(`made-up failure with ${TOKEN} ${TEXT}`)) : Promise.resolve()
    },
    (line) => logged.push(line),
  )
  return { status: response.status, body: await response.text(), put, logged }
}

const post = (body: string, token = TOKEN) =>
  ({ method: 'POST', body, headers: { authorization: `Bearer ${token}` } }) as RequestInit

Deno.test('a forwarded message is passed on with its token', async () => {
  const sent = await send(post(TEXT))
  equal([sent.status, sent.body], [204, ''])
  equal(sent.put, [[TOKEN, TEXT]])
  equal(sent.logged, [])
})

Deno.test('every POST gets the same answer, and nothing of it is logged', async () => {
  const missing = await send({ method: 'POST', body: TEXT })
  const empty = await send(post(''))
  const refused = await send(post(TEXT), true)
  for (const sent of [missing, empty, refused]) equal([sent.status, sent.body], [204, ''])
  equal([missing.put, empty.put], [[], []])
  equal(refused.logged, ['code: the message was not passed on'])
})

Deno.test('a long body is cut before it is passed on', async () => {
  const sent = await send(post('x'.repeat(MAX_BODY + 500)))
  equal(sent.put[0][1].length, MAX_BODY)
})

Deno.test('only POST is taken', async () => {
  const sent = await send({ method: 'GET', headers: { authorization: `Bearer ${TOKEN}` } })
  equal([sent.status, sent.put], [405, []])
})
