// Tests for the rules every source shares. Run by hand:
//
//     deno test supabase/functions/_shared/source_rules_test.ts

import { type Fetch, plainLine, readOnly } from './source_rules.ts'

function equal(actual: unknown, expected: unknown, what = ''): void {
  const a = JSON.stringify(actual)
  const e = JSON.stringify(expected)
  if (a !== e) throw new Error(`${what}: got ${a}, expected ${e}`)
}

type Seen = { url: string; method: string | undefined; redirect: string | undefined }

function recorder(): { fetch: Fetch; seen: Seen[] } {
  const seen: Seen[] = []
  const fetch: Fetch = (input, init) => {
    seen.push({ url: input, method: init?.method, redirect: init?.redirect })
    return Promise.resolve(new Response('{}', { status: 200 }))
  }
  return { fetch, seen }
}

async function refused(run: () => Promise<Response>): Promise<string> {
  try {
    await run()
  } catch (error) {
    return error instanceof Error ? error.message : 'threw something else'
  }
  return 'was let through'
}

Deno.test('a read goes out as a GET to the source\'s own host, and follows no redirect', async () => {
  const { fetch, seen } = recorder()
  const get = readOnly(fetch, ['api.example.com'])
  const response = await get('https://api.example.com/v1/things?page=2', { headers: { Authorization: 'Bearer x' } })
  equal(response.status, 200)
  equal(seen, [{ url: 'https://api.example.com/v1/things?page=2', method: 'GET', redirect: 'error' }])
  // The caller cannot ask for redirects to be followed.
  await get('https://api.example.com/v1/things', { redirect: 'follow' })
  equal(seen[1].redirect, 'error')
})

Deno.test('anything but a GET is refused before a request is made', async () => {
  for (const method of ['POST', 'PUT', 'PATCH', 'DELETE', 'post', 'HEAD', 'OPTIONS']) {
    const { fetch, seen } = recorder()
    const said = await refused(() => readOnly(fetch, ['api.example.com'])('https://api.example.com/v1/things', { method }))
    equal([method, said, seen.length], [method, 'a source is only read', 0])
  }
  // A GET that carries a body is not a read either.
  const { fetch, seen } = recorder()
  const said = await refused(() => readOnly(fetch, ['api.example.com'])('https://api.example.com/v1/things', { method: 'GET', body: 'x' }))
  equal([said, seen.length], ['a source is only read', 0])
})

Deno.test('another host, another scheme, a port or a name in the address is refused', async () => {
  const addresses = [
    'https://evil.example.com/v1/things',
    'https://api.example.com.evil.example/v1/things',
    'https://sub.api.example.com/v1/things',
    'http://api.example.com/v1/things',
    'https://api.example.com:8443/v1/things',
    'https://user:pass@api.example.com/v1/things',
    'https://api.example.com@evil.example/v1/things',
  ]
  for (const address of addresses) {
    const { fetch, seen } = recorder()
    const said = await refused(() => readOnly(fetch, ['api.example.com'])(address))
    equal([address, said, seen.length], [address, 'a source is read from its own hosts only', 0])
  }
  const { fetch, seen } = recorder()
  equal(await refused(() => readOnly(fetch, ['api.example.com'])('not an address')), 'a source is read from an address')
  equal(seen.length, 0)
  // A source with no host named reads nothing.
  equal(await refused(() => readOnly(fetch, [])('https://api.example.com/')), 'a source is read from its own hosts only')
})

Deno.test('a kept line is plain words: links, addresses and what cannot be shown are taken out', () => {
  const cases: Array<[unknown, string | null]> = [
    ['Coffee with the team', 'Coffee with the team'],
    ['  Standup   at   ten  ', 'Standup at ten'],
    ['Sync https://zoom.us/j/123456?pwd=abc today', 'Sync today'],
    ['Sync zoom.us/j/123456?pwd=abc', 'Sync'],
    ['See www.example.com/page now', 'See now'],
    ['Call tel:+14155550100,,123456# now', 'Call now'],
    ['Write mailto:someone@example.com please', 'Write please'],
    ['Ask someone@example.com about it', 'Ask about it'],
    ['odd ://left over', 'odd left over'],
    ['https://only.a.link/here', null],
    ['', null],
    [42, null],
    [null, null],
    [undefined, null],
    [{ a: 1 }, null],
  ]
  for (const [given, expected] of cases) equal(plainLine(given, 500), expected, JSON.stringify(given))
})

Deno.test('characters that cannot be shown become blanks, the separators of lines too', () => {
  const bell = String.fromCharCode(7)
  const escape = String.fromCharCode(27)
  const lineSeparator = String.fromCharCode(0x2028)
  const paragraphSeparator = String.fromCharCode(0x2029)
  const loneHigh = String.fromCharCode(0xd83d)
  const loneLow = String.fromCharCode(0xde00)
  equal(plainLine(`a${bell}b${escape}c`, 500), 'a b c')
  equal(plainLine(`one${lineSeparator}two${paragraphSeparator}three`, 500), 'one two three')
  equal(plainLine(`tab\there\nand a new line`, 500), 'tab here and a new line')
  equal(plainLine(`half ${loneHigh} of a pair ${loneLow} goes`, 500), 'half of a pair goes')
  // A whole pair is a character and stays.
  equal(plainLine(`smile ${loneHigh}${loneLow} stays`, 500), `smile ${loneHigh}${loneLow} stays`)
  // A link ends at a line separator, not after it.
  equal(plainLine(`https://a.example/x${lineSeparator}kept`, 500), 'kept')
})

Deno.test('a line is cut to the length asked for, counted in characters', () => {
  equal(plainLine('abcdefghij', 4), 'abcd')
  equal(plainLine('abc defghij', 4), 'abc')
  const smile = String.fromCharCode(0xd83d, 0xde00)
  equal(plainLine(smile.repeat(5), 3), smile.repeat(3))
  // Only the first 2,000 characters are looked through at all.
  const long = 'x'.repeat(1990) + ' tail-that-is-cut-off https://late.example/link'
  equal(plainLine(long, 5000)?.length, 2000)
  equal(plainLine('y'.repeat(3000), 5000)?.length, 2000)
})
