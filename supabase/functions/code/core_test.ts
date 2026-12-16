// Tests for core.ts. Run by hand:
//
//     deno test supabase/functions/code/core_test.ts
//
// No network and no database: the database call is a stand-in.

import { handle, MAX_TEXT } from './core.ts'

const ADDRESS = 'https://project.supabase.co/functions/v1/code'
const TOKEN = 'forwarding-token-that-must-not-leak-0001'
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
const json = (value: unknown) => JSON.stringify(value)

Deno.test('the text of a forwarded message is passed on with its token, and nothing else of the body', async () => {
  const sent = await send(post(json({ text: TEXT, sender: '22395' })))
  equal([sent.status, sent.body], [204, ''])
  equal(sent.put, [[TOKEN, TEXT]])
  equal(sent.logged, [])
})

Deno.test('every POST gets the same answer, and nothing of it is logged', async () => {
  const cases = {
    'no token': await send({ method: 'POST', body: json({ text: TEXT }) }),
    'a short token': await send(post(json({ text: TEXT }), 'short')),
    'plain text': await send(post(TEXT)),
    'no text field': await send(post(json({ message: TEXT }))),
    'a text that is no string': await send(post(json({ text: 482913 }))),
    'an empty text': await send(post(json({ text: '' }))),
    'a body too long to read': await send(post(json({ text: 'x'.repeat(9000) }))),
    'a database that refused': await send(post(json({ text: TEXT })), true),
  }
  for (const [name, sent] of Object.entries(cases)) {
    equal([sent.status, sent.body], [204, ''], name)
    if (name !== 'a database that refused') equal(sent.put, [], name)
    for (const line of sent.logged) equal(line, 'code: the message was not passed on', name)
  }
})

Deno.test('a long text is cut before it is passed on', async () => {
  const sent = await send(post(json({ text: 'x'.repeat(MAX_TEXT + 500) })))
  equal(sent.put[0][1].length, MAX_TEXT)
})

Deno.test('only POST is taken', async () => {
  const sent = await send({ method: 'GET', headers: { authorization: `Bearer ${TOKEN}` } })
  equal([sent.status, sent.put], [405, []])
})
