// Tests for mail.ts and the read_mail op of core.ts. Run by hand:
//
//     deno test supabase/functions/google/mail_test.ts
//
// No network and no database: the environment, the database call, fetch and the clock are
// stand-ins.

import { type Deps, handle, TOKEN_URL } from './core.ts'
import {
  DAYS_BACK, domainOf, FIELDS, FLAG_PAGE_SIZE, HEADERS, isSignIn, LIST_FIELDS, MAIL_SCOPE, MESSAGES_URL, PAGE_SIZE,
  skipList, SUBJECT_LONGEST, subjectLine, toMessage,
} from './mail.ts'

const BASE = 'https://project.supabase.co'
const USER = '0b0e6f0a-1c2d-4e3f-8a9b-0c1d2e3f4a5b'
const REFRESH = '1//refresh-token-that-must-not-leak'
const ACCESS = 'ya29.access-token-that-must-not-leak'
const SECRET = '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leak'
const NOW = new Date('2026-12-15T20:00:00.000Z')
const DAY = 24 * 60 * 60 * 1000
const FROM = new Date(NOW.getTime() - DAYS_BACK * DAY).toISOString()
const TO = NOW.toISOString()
// Which connection the token is: the id of its Vault secret, as the database names it.
const CONNECTION = '5b0e6f0a-1c2d-4e3f-8a9b-0c1d2e3f4a5c'
const READ = '7c0e6f0a-1c2d-4e3f-8a9b-0c1d2e3f4a5d'
const SENT = Date.parse('2026-06-01T18:30:00.000Z')

function equal(actual: unknown, expected: unknown, what = ''): void {
  const a = JSON.stringify(actual)
  const e = JSON.stringify(expected)
  if (a !== e) throw new Error(`${what}: got ${a}, expected ${e}`)
}

function truthy(value: unknown, what: string): void {
  if (!value) throw new Error(what)
}

// A mail as Google sends it when asked for FIELDS with the named headers: a receipt.
function receipt(id = 'a1', changes: Record<string, unknown> = {}, headers: Record<string, string | null> = {}): Record<string, unknown> {
  const all: Record<string, string | null> = {
    From: 'Corner Shop <orders@mail.shop.example.com>',
    Subject: 'Your order is on its way',
    'List-Unsubscribe': '<https://shop.example.com/unsubscribe?u=1>',
    ...headers,
  }
  return {
    id,
    threadId: `t${id}`,
    labelIds: ['INBOX', 'CATEGORY_UPDATES'],
    internalDate: String(SENT),
    payload: { headers: Object.entries(all).filter(([, value]) => value !== null).map(([name, value]) => ({ name, value })) },
    ...changes,
  }
}

const ROW = {
  message_id: 'a1', thread_id: 'ta1', sent_at: '2026-06-01T18:30:00.000Z', from_domain: 'mail.shop.example.com',
  mine: false, bulk: true, category: 'updates', inbox: true, unread: false, starred: false, important: false,
  kind: 'mail', subject: 'Your order is on its way',
}

const row = (message: unknown, skip: string[] = []) => toMessage(message, Date.parse(FROM), NOW.getTime(), skip)

type Call = { fn: string; args: Record<string, unknown> }
type Sent = { url: string; method: string; authorization: string | null; body: string; redirect: string | undefined }

function world(options: {
  scopes?: string[]
  rpc?: Record<string, unknown | Error>
  skip?: string
  list?: (url: URL) => Response
  mail?: (id: string, url: URL) => Response
} = {}) {
  const calls: Call[] = []
  const sent: Sent[] = []
  const env: Record<string, string | undefined> = {
    GOOGLE_CLIENT_ID: 'client-id.apps.googleusercontent.com',
    GOOGLE_CLIENT_SECRET: SECRET,
    SUPABASE_URL: BASE,
    INGEST_TOKEN: 'ingest-token',
    GMAIL_SKIP_DOMAINS: options.skip,
  }
  const answers: Record<string, unknown | Error> = {
    google_refresh_token: { refresh_token: REFRESH, scopes: options.scopes ?? ['openid', MAIL_SCOPE], token_secret: CONNECTION },
    google_token_checked: { status: 'connected' },
    gmail_read_open: { read_id: READ, from: FROM, to: TO, messages: 0, cut_short: false, done: false },
    gmail_read_keep: { messages: 2, full: false },
    gmail_read_mark: { marked: 1 },
    gmail_read_finish: { messages: 7, cut_short: false, from: FROM, to: TO },
    ...options.rpc,
  }
  const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })
  const deps: Deps = {
    env: (name) => env[name],
    now: () => NOW,
    rpc: (fn, args) => {
      calls.push({ fn, args })
      const answer = answers[fn]
      return Promise.resolve(
        answer instanceof Error ? { data: null, error: { message: answer.message } } : { data: answer, error: null },
      )
    },
    fetch: (input, init) => {
      const headers = new Headers(init?.headers)
      sent.push({
        url: input, method: init?.method ?? 'GET', authorization: headers.get('Authorization'),
        body: String(init?.body ?? ''), redirect: init?.redirect,
      })
      if (input === TOKEN_URL) return Promise.resolve(json({ access_token: ACCESS, expires_in: 3599 }))
      const url = new URL(input)
      if (input.startsWith(`${MESSAGES_URL}?`)) {
        return Promise.resolve(options.list ? options.list(url) : json({ messages: [{ id: 'a1' }, { id: 'a2' }], nextPageToken: 'page-2' }))
      }
      const id = url.pathname.split('/').pop() ?? ''
      return Promise.resolve(options.mail ? options.mail(id, url) : json(receipt(id)))
    },
  }
  const google = () => sent.filter((request) => request.url !== TOKEN_URL)
  return { deps, calls, sent, google, json }
}

function read(deps: Deps, more: Record<string, unknown> = {}): Promise<Response> {
  return handle(
    new Request(`${BASE}/functions/v1/google`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'x-ingest-token': 'ingest-token' },
      body: JSON.stringify({ op: 'read_mail', user_id: USER, ...more }),
    }),
    deps,
  )
}

const later = (next: string) => ({ read_id: READ, next })
const open = (more: Record<string, unknown> = {}) => ({ read_id: READ, from: FROM, to: TO, messages: 0, cut_short: false, done: false, ...more })

// -- what is asked for --------------------------------------------------------------------

Deno.test('what is asked of Gmail is written down here, so a change of it is seen', () => {
  equal(MESSAGES_URL, 'https://gmail.googleapis.com/gmail/v1/users/me/messages')
  equal(MAIL_SCOPE, 'https://www.googleapis.com/auth/gmail.readonly')
  equal(HEADERS, ['From', 'Subject', 'List-Unsubscribe', 'List-Id', 'Precedence', 'Auto-Submitted'])
  equal(FIELDS, 'id,threadId,labelIds,internalDate,payload(headers(name,value))')
  equal(LIST_FIELDS, 'messages(id),nextPageToken')
  equal([DAYS_BACK, PAGE_SIZE, FLAG_PAGE_SIZE, SUBJECT_LONGEST], [365, 100, 500, 200])
})

// -- what is kept of a mail ---------------------------------------------------------------

Deno.test('a receipt a shop sent is kept as a time, a domain, Gmail\'s labels and its subject', () => {
  equal(row(receipt()), ROW)
  const labelled = receipt('a1', { labelIds: ['UNREAD', 'STARRED', 'IMPORTANT', 'CATEGORY_PROMOTIONS', 'Label_12'] })
  equal(row(labelled), { ...ROW, category: 'promotions', inbox: false, unread: true, starred: true, important: true })
  // Nothing but the named fields is carried over, whatever else a reply holds.
  const noisy = receipt('a1', { snippet: 'Hi Sam, your order of two flat whites', sizeEstimate: 4096, historyId: '99', raw: 'Zm9v' })
  equal(row(noisy), ROW)
})

Deno.test('only the domain of the sender is kept: no address, no name', () => {
  const cases: Array<[string | null, string | null]> = [
    ['Corner Shop <orders@mail.shop.example.com>', 'mail.shop.example.com'],
    ['orders@Shop.Example.COM', 'shop.example.com'],
    ['"Doe, Jane" <jane.doe@gmail.com>', 'gmail.com'],
    ['"weird@name.example" <real@sender.example.org>', 'sender.example.org'],
    ['someone@example.com (Some One)', 'example.com'],
    ['<bounce@a-b.example.co.uk>', 'a-b.example.co.uk'],
    ['user@example.com.', 'example.com'],
    ['No Address Here', null],
    ['user@localhost', null],
    ['user@-bad-.example.com', null],
    ['user@exa mple.com', null],
    ['', null],
    [null, null],
  ]
  for (const [from, expected] of cases) equal(domainOf(from), expected, String(from))
  const kept = JSON.stringify(row(receipt('a1', {}, { From: '"Doe, Jane" <jane.doe@gmail.com>' })))
  truthy(!kept.includes('jane') && !kept.includes('Doe') && kept.includes('gmail.com'), `a name or an address was kept: ${kept}`)
  equal(row(receipt('a1', {}, { From: null }))?.from_domain, null)
})

Deno.test('a subject is offered only for what Gmail sorts as a company\'s mail', () => {
  const subject = (changes: Record<string, unknown>, headers: Record<string, string | null> = {}) => row(receipt('a1', changes, headers))?.subject ?? null
  for (const label of ['CATEGORY_UPDATES', 'CATEGORY_PROMOTIONS']) equal(subject({ labelIds: ['INBOX', label] }), 'Your order is on its way', label)
  // Mail between people, a discussion list, a forum, a social network, unsorted mail: a
  // person may have written the subject, whatever the headers say about a list.
  for (const labels of [['INBOX', 'CATEGORY_PERSONAL'], ['INBOX', 'CATEGORY_FORUMS'], ['INBOX', 'CATEGORY_SOCIAL'], ['INBOX'], []]) {
    equal(subject({ labelIds: labels }), null, JSON.stringify(labels))
    equal(subject({ labelIds: labels }, { 'List-Id': '<talk.lists.example.org>', Precedence: 'list' }), null, JSON.stringify(labels))
  }
  // The user's own mail.
  equal(subject({ labelIds: ['SENT', 'CATEGORY_UPDATES'] }), null)
  equal(row(receipt('a1', { labelIds: ['SENT'] }))?.mine, true)
  // A reply, a forward, an automatic answer, a bounce: a person's own words follow.
  const persons = [
    'Re: lunch on Friday?', 'RE: Q3 numbers', 'Fwd: see below', 'FW: the offer', ' re : hi', 'AW: Termin', 'Automatic reply: lunch on Friday?',
    'Out of office: back Monday', 'Undeliverable: lunch on Friday?', 'Read: lunch on Friday?', 'Accepted: Sync @ Mon', 'Declined: Sync',
    'Invitation: Dinner with Sam', 'Updated invitation: Dinner with Sam', 'Delivery Status Notification: failure',
  ]
  for (const said of persons) equal(subject({}, { Subject: said }), null, said)
  equal(subject({}, { Subject: 'Ready: your order is on its way' }), 'Ready: your order is on its way')
  // A header that was not decoded cannot be judged: it is not offered.
  equal(subject({}, { Subject: '=?UTF-8?B?WW91ciBjb2RlIGlzIDQ4MjkxMw==?=' }), null)
  equal(subject({}, { Subject: null }), null)
})

Deno.test('bulk mail is told by its headers, and that is kept as a flag only', () => {
  const signs: Array<Record<string, string>> = [{ 'List-Unsubscribe': '<mailto:u@x.example>' }, { 'List-Id': '<news.shop.example.com>' }, { Precedence: 'bulk' }, { Precedence: ' List ' }, { 'Auto-Submitted': 'auto-generated' }]
  for (const headers of signs) {
    equal(row(receipt('a1', { labelIds: ['INBOX'] }, { 'List-Unsubscribe': null, ...headers }))?.bulk, true, JSON.stringify(headers))
  }
  equal(row(receipt('a1', { labelIds: ['INBOX'] }, { 'List-Unsubscribe': null, 'Auto-Submitted': 'no', Precedence: 'first-class' }))?.bulk, false)
  // Headers are named in any capitals.
  const lower = { id: 'a1', threadId: 'ta1', labelIds: ['CATEGORY_UPDATES'], internalDate: String(SENT), payload: { headers: [{ name: 'from', value: 'x@shop.example.com' }, { name: 'SUBJECT', value: 'Hello there' }, { name: 'list-unsubscribe', value: '<x>' }] } }
  const kept = row(lower)
  equal([kept?.from_domain, kept?.subject, kept?.bulk], ['shop.example.com', 'Hello there', true])
})

Deno.test('a mail about signing in is a time and a domain only', () => {
  const signIn = [
    'Your verification code', '482913 is your Shop code', '123 456 is your Shop code', 'Code: 123-456', 'Verify your email address',
    'Reset your password', 'Password changed', 'Your one-time passcode', 'New sign-in to your account', 'Sign in to Shop',
    'Log in with this link', 'Security alert', 'Your login code: 7731', 'Two-factor authentication is on', '2-step verification',
    'Your OTP for Shop', 'Here is your magic link', 'Confirm your account', 'Use code 55120 to continue', 'Account recovery request',
    'A new device was used', 'Your access code', 'Confirmation code: Q4X-9ZK', 'Ihr Code 123 456', 'Tu codigo: 5512 88',
  ]
  for (const said of signIn) {
    truthy(isSignIn(said), `not seen as a sign-in mail: ${said}`)
    const mail = row(receipt('a1', {}, { Subject: said }))
    equal([mail?.kind, mail?.subject], ['auth', null], said)
  }
  // A word for a code with no digits beside it is not a sign-in mail, and its subject is not offered either: a code is not always digits.
  for (const said of ['Use code SAVE20 for 20% off', 'Dress code for Friday', 'Zip code update', 'Your PIN was changed', 'Kode promo untukmu', 'Scan the barcode at the door']) {
    truthy(!isSignIn(said), `seen as a sign-in mail: ${said}`)
    const mail = row(receipt('a1', {}, { Subject: said }))
    equal([mail?.kind, mail?.subject], ['mail', null], said)
  }
  for (const said of ['Your order is on its way', 'Your receipt from Corner Shop', 'Table for two on Friday', 'Thanks for riding with us', 'Shipping update', 'Pinterest picks for you']) {
    truthy(!isSignIn(said), `seen as a sign-in mail: ${said}`)
    const mail = row(receipt('a1', {}, { Subject: said }))
    equal([mail?.kind, mail?.subject], ['mail', said], said)
  }
  // The user's own mail is not judged: its subject is not kept anyway.
  equal(row(receipt('a1', { labelIds: ['SENT'] }, { Subject: 'my password is hunter2' })), { ...ROW, mine: true, category: null, inbox: false, subject: null })
})

Deno.test('a subject that is offered is plain words with no link and no group of digits', () => {
  const subject = (said: string) => row(receipt('a1', {}, { Subject: said }))?.subject ?? null
  equal(subject('Order #112-9685975-5907428 has shipped'), 'Order # has shipped')
  equal(subject('Track it: https://shop.example.com/t/abc123 today'), 'Track it: today')
  equal(subject('Write to help@shop.example.com   now'), 'Write to now')
  equal(subject('Card ending 4417 was charged'), 'Card ending was charged')
  equal(subject('Your number is 123 456, thanks'), 'Your number is , thanks')
  equal(subject('Ref 12-34 and 1.2.3.4 and 5 6 7 8'), 'Ref and and')
  equal(subject('Up to 500 points, 12 days, 3 for 2'), 'Up to 500 points, 12 days, 3 for 2')
  equal(subject('1234567890'), null)
  // Digits of other scripts are digits.
  const wide = String.fromCharCode(0xff11, 0xff12, 0xff13, 0xff14)
  equal(subject(`Number ${wide} here`), 'Number here')
  // Taking a group out does not leave a new one standing.
  for (const said of ['12  3456  78', '12 (3456) 78', '1 2 3 4', '12\t34', '99 x 1234 x 99']) {
    const line = subjectLine(said)
    truthy(line === null || !/[0-9]([\s.-]?[0-9]){3}/.test(line), `digits are left together in ${JSON.stringify(line)} from ${JSON.stringify(said)}`)
  }
  equal(subject('x'.repeat(500))?.length, SUBJECT_LONGEST)
  const bell = String.fromCharCode(7)
  equal(subject(`Ding${bell}dong`), 'Ding dong')
})

Deno.test('what is not mail, or not of the window, is not kept', () => {
  for (const label of ['DRAFT', 'CHAT', 'SPAM', 'TRASH']) equal(row(receipt('a1', { labelIds: ['INBOX', label] })), null, label)
  const before = String(Date.parse(FROM) - 1)
  const first = String(Date.parse(FROM))
  equal(row(receipt('a1', { internalDate: before })), null)
  equal(row(receipt('a1', { internalDate: first }))?.sent_at, FROM)
  equal(row(receipt('a1', { internalDate: String(NOW.getTime() + 2 * DAY) })), null)
  for (const internalDate of ['', 'yesterday', '12.5', '-5', '99999999999999999', 1780338600000, null]) {
    equal(row(receipt('a1', { internalDate })), null, String(internalDate))
  }
  for (const id of ['', 'a/b', '../x', 'a b', 'x'.repeat(65), 7, null]) equal(row(receipt('a1', { id })), null, String(id))
  equal(row(receipt('a1', { threadId: 'a/b' })), null)
  for (const odd of [null, 'mail', 7, [], undefined]) equal(row(odd), null)
  // Labels and headers of the wrong kind are read as none.
  equal(row(receipt('a1', { labelIds: 'INBOX', payload: 'headers' })), { ...ROW, from_domain: null, bulk: false, category: null, inbox: false, subject: null })
})

Deno.test('a sender on the skip list is never kept', () => {
  equal(skipList(' Chase.com , bank.example.org,,not a domain, localhost '), ['chase.com', 'bank.example.org'])
  equal(skipList(undefined), [])
  const from = (address: string) => receipt('a1', {}, { From: `Bank <${address}>` })
  equal(row(from('alerts@chase.com'), ['chase.com']), null)
  equal(row(from('no-reply@mail.alerts.chase.com'), ['chase.com']), null)
  equal(row(from('news@purchase.com'), ['chase.com'])?.from_domain, 'purchase.com')
  equal(row(from('news@chase.com.example.org'), ['chase.com'])?.from_domain, 'chase.com.example.org')
})

// -- a read, a page at a time --------------------------------------------------------------

Deno.test('the first call begins a read and asks for the ids Gmail marks as purchases', async () => {
  const { deps, calls, sent, google } = world()
  const response = await read(deps)
  equal([response.status, await response.json()], [200, { read_id: READ, kept: 0, from: FROM, to: TO, cut_short: false, next: 'purchases:page-2' }])
  equal(calls.map((call) => call.fn), ['google_refresh_token', 'google_token_checked', 'gmail_read_open', 'gmail_read_mark'])
  equal(calls[2].args, { p_user_id: USER, p_token_secret: CONNECTION, p_read_id: null, p_from: FROM, p_to: TO })
  equal(calls[3].args, { p_user_id: USER, p_token_secret: CONNECTION, p_read_id: READ, p_flag: 'purchase', p_ids: ['a1', 'a2'] })
  // One trade for a token and one list. Not one mail is fetched for a mark.
  equal(sent.length, 2)
  equal([sent[0].url, sent[0].method], [TOKEN_URL, 'POST'])
  equal(Object.fromEntries(new URL(google()[0].url).searchParams), {
    q: 'category:purchases after:2025/12/14', maxResults: String(FLAG_PAGE_SIZE), includeSpamTrash: 'false', fields: LIST_FIELDS,
  })
})

Deno.test('the marks are asked for to their end, purchases and then reservations, and the mail comes after', async () => {
  const asked: Array<Record<string, string>> = []
  const { deps, calls, google, json } = world({
    list: (url) => {
      asked.push(Object.fromEntries(url.searchParams))
      return json({ messages: [{ id: 'c3' }] })
    },
  })
  let response = await read(deps, later('purchases:more'))
  equal(await response.json(), { read_id: READ, kept: 0, from: FROM, to: TO, cut_short: false, next: 'reservations:' })
  response = await read(deps, later('reservations:'))
  equal(await response.json(), { read_id: READ, kept: 0, from: FROM, to: TO, cut_short: false, next: 'all:' })
  equal(asked, [
    { q: 'category:purchases after:2025/12/14', maxResults: String(FLAG_PAGE_SIZE), includeSpamTrash: 'false', fields: LIST_FIELDS, pageToken: 'more' },
    { q: 'category:reservations after:2025/12/14', maxResults: String(FLAG_PAGE_SIZE), includeSpamTrash: 'false', fields: LIST_FIELDS },
  ])
  equal(google().length, 2)
  const marks = calls.filter((call) => call.fn === 'gmail_read_mark').map((call) => [call.args.p_flag, call.args.p_ids, call.args.p_read_id])
  equal(marks, [['purchase', ['c3'], READ], ['reservation', ['c3'], READ]])
  equal(calls.filter((call) => call.fn === 'gmail_read_keep' || call.fn === 'gmail_read_finish').length, 0)
  equal(calls.filter((call) => call.fn === 'gmail_read_open').map((call) => call.args.p_read_id), [READ, READ])
})

Deno.test('a page of mail asks Google for headers only and keeps the rows', async () => {
  const { deps, calls, sent, google } = world()
  const response = await read(deps, later('all:'))
  equal([response.status, await response.json()], [200, { read_id: READ, kept: 2, from: FROM, to: TO, cut_short: false, next: 'all:page-2' }])
  equal(calls.map((call) => call.fn), ['google_refresh_token', 'google_token_checked', 'gmail_read_open', 'gmail_read_keep'])
  equal(calls[3].args, {
    p_user_id: USER, p_token_secret: CONNECTION, p_read_id: READ,
    p_messages: [ROW, { ...ROW, message_id: 'a2', thread_id: 'ta2' }],
  })
  // One trade for a token, one list, one request for each mail.
  equal(sent.length, 4)
  const list = new URL(google()[0].url)
  equal(`${list.origin}${list.pathname}`, MESSAGES_URL)
  equal(Object.fromEntries(list.searchParams), {
    q: 'after:2025/12/14 -in:chats -in:drafts', maxResults: String(PAGE_SIZE), includeSpamTrash: 'false', fields: LIST_FIELDS,
  })
  for (const request of google().slice(1)) {
    const url = new URL(request.url)
    truthy(/^\/gmail\/v1\/users\/me\/messages\/a[12]$/.test(url.pathname), `an odd address: ${url.pathname}`)
    equal(url.searchParams.get('format'), 'metadata')
    equal(url.searchParams.get('fields'), FIELDS)
    equal(url.searchParams.getAll('metadataHeaders'), HEADERS)
    equal([...new Set(url.searchParams.keys())].sort(), ['fields', 'format', 'metadataHeaders'])
  }
  // Everything asked of Gmail is a GET to Gmail's own host, with the access token, and no redirect is followed.
  for (const request of google()) {
    equal([request.method, request.authorization, request.body, request.redirect], ['GET', `Bearer ${ACCESS}`, '', 'error'], request.url)
    equal(new URL(request.url).host, 'gmail.googleapis.com')
  }
  truthy(!FIELDS.includes('snippet') && !FIELDS.includes('body') && !FIELDS.includes('raw') && !FIELDS.includes('parts'), 'the field list asks for text of a mail')
  // A later page of mail carries Google's token for it.
  const second = world()
  await read(second.deps, later('all:page-2'))
  equal(new URL(second.google()[0].url).searchParams.get('pageToken'), 'page-2')
})

Deno.test('the page that finds no mail left ends the read in the same call', async () => {
  const { deps, calls, json } = world({ list: () => json({ messages: [{ id: 'b1' }] }), rpc: { gmail_read_keep: { messages: 201, full: false } } })
  const response = await read(deps, later('all:page-3'))
  equal([response.status, await response.json()], [200, { read_id: READ, kept: 7, from: FROM, to: TO, cut_short: false, next: null }])
  equal(calls.map((call) => call.fn).slice(2), ['gmail_read_open', 'gmail_read_keep', 'gmail_read_finish'])
  equal(calls[4].args, { p_user_id: USER, p_token_secret: CONNECTION, p_read_id: READ })
})

Deno.test('a read that holds all it takes stops asking for mail, ends and is told as cut short', async () => {
  // The database says the read is full when the page is kept: Google has more, and it is not asked.
  let asked = world({ rpc: { gmail_read_keep: { messages: 50000, full: true }, gmail_read_finish: { messages: 50000, cut_short: true } } })
  let response = await read(asked.deps, later('all:page-9'))
  equal(await response.json(), { read_id: READ, kept: 50000, from: FROM, to: TO, cut_short: true, next: null })
  equal(asked.calls.map((call) => call.fn).slice(3), ['gmail_read_keep', 'gmail_read_finish'])
  // A page asked for when the read is already full does not go to Google at all.
  asked = world({ rpc: { gmail_read_open: open({ messages: 50000, cut_short: true }), gmail_read_finish: { messages: 50000, cut_short: true } } })
  response = await read(asked.deps, later('all:page-10'))
  equal(await response.json(), { read_id: READ, kept: 50000, from: FROM, to: TO, cut_short: true, next: null })
  equal([asked.google().length, asked.calls.map((call) => call.fn).slice(3)], [0, ['gmail_read_finish']])
})

Deno.test('a read that has ended is told again as ended, and nothing more is asked or kept', async () => {
  for (const next of ['purchases:', 'reservations:x', 'all:page-3']) {
    const { deps, calls, google } = world({ rpc: { gmail_read_open: open({ messages: 412, done: true }) } })
    const response = await read(deps, later(next))
    equal([response.status, await response.json()], [200, { read_id: READ, kept: 412, from: FROM, to: TO, cut_short: false, next: null }], next)
    equal([google().length, calls.map((call) => call.fn).slice(2)], [0, ['gmail_read_open']], next)
  }
})

Deno.test('a mail Google lists twice is kept once, a deleted one is passed over, and an odd id is not asked for', async () => {
  const fetched: string[] = []
  const { deps, calls, json } = world({
    list: () => json({ messages: [{ id: 'a1' }, { id: 'a1' }, { id: 'gone' }, { id: '../../drafts' }, { id: 7 }, 'a9', { id: 'a2' }], nextPageToken: 'more' }),
    mail: (id) => {
      fetched.push(id)
      return id === 'gone' ? new Response('{"error":{"code":404}}', { status: 404 }) : json(receipt(id))
    },
  })
  const response = await read(deps, later('all:'))
  equal(response.status, 200)
  equal(fetched.sort(), ['a1', 'a1', 'a2', 'gone'])
  equal((calls[3].args.p_messages as Array<{ message_id: string }>).map((kept) => kept.message_id), ['a1', 'a2'])
})

Deno.test('an empty mailbox is a read of nothing', async () => {
  const { deps, calls } = world({
    list: () => new Response('{"resultSizeEstimate":0}', { status: 200 }),
    rpc: { gmail_read_keep: { messages: 0, full: false }, gmail_read_finish: { messages: 0, cut_short: false } },
  })
  for (const [next, then] of [['purchases:', 'reservations:'], ['reservations:', 'all:']]) {
    equal((await (await read(deps, later(next))).json()).next, then)
  }
  equal(await (await read(deps, later('all:'))).json(), { read_id: READ, kept: 0, from: FROM, to: TO, cut_short: false, next: null })
  equal(calls.filter((call) => call.fn === 'gmail_read_keep')[0].args.p_messages, [])
  equal(calls.filter((call) => call.fn === 'gmail_read_mark').map((call) => call.args.p_ids), [[], []])
})

Deno.test('the senders named in GMAIL_SKIP_DOMAINS are not kept', async () => {
  const { deps, calls, json } = world({
    skip: 'chase.com',
    mail: (id) => json(receipt(id, {}, { From: id === 'a1' ? 'Chase <no-reply@alerts.chase.com>' : 'Shop <orders@shop.example.com>' })),
  })
  equal((await read(deps, later('all:'))).status, 200)
  equal((calls[3].args.p_messages as Array<{ from_domain: string }>).map((kept) => kept.from_domain), ['shop.example.com'])
})

// -- when it does not go well --------------------------------------------------------------

Deno.test('a page Google does not give is not kept, in any part', async () => {
  const failures: Array<[string, Parameters<typeof world>[0]]> = [
    ['the list is refused', { list: () => new Response('{"error":{"code":403}}', { status: 403 }) }],
    ['the list is not JSON', { list: () => new Response('<html>', { status: 200 }) }],
    ['the list is not an object', { list: () => new Response('[]', { status: 200 }) }],
    ['an odd token for the next page', { list: () => new Response(JSON.stringify({ messages: [], nextPageToken: 'a b' }), { status: 200 }) }],
    ['one mail is refused', { mail: (id) => (id === 'a2' ? new Response('{}', { status: 429 }) : new Response(JSON.stringify(receipt(id)), { status: 200 })) }],
    ['one mail is not JSON', { mail: (id) => new Response(id === 'a2' ? 'oops' : JSON.stringify(receipt(id)), { status: 200 }) }],
    ['one mail is not an object', { mail: () => new Response('[]', { status: 200 }) }],
  ]
  for (const [what, options] of failures) {
    const { deps, calls } = world(options)
    const response = await read(deps, later('all:'))
    equal([response.status, await response.json()], [502, { error: 'Google did not give the mail' }], what)
    equal(calls.filter((call) => call.fn === 'gmail_read_keep' || call.fn === 'gmail_read_finish').length, 0, what)
  }
  // The same for a list of marks.
  for (const more of [{}, later('reservations:')]) {
    const { deps, calls } = world({ list: () => new Response('{}', { status: 500 }) })
    const response = await read(deps, more)
    equal([response.status, await response.json()], [502, { error: 'Google did not give the mail' }])
    equal(calls.filter((call) => call.fn.startsWith('gmail_read_') && call.fn !== 'gmail_read_open').length, 0)
  }
})

Deno.test('a fetch that breaks off is a page Google did not give', async () => {
  const { deps } = world()
  const broken: Deps = { ...deps, fetch: (input, init) => (input === TOKEN_URL ? deps.fetch(input, init) : Promise.reject(new Error(`network down ${ACCESS}`))) }
  for (const more of [{}, later('all:')]) {
    const response = await read(broken, more)
    equal([response.status, await response.text()], [502, '{"error":"Google did not give the mail"}'])
  }
})

Deno.test('what the database does not take is said in fixed words, and a read that was given up is told apart', async () => {
  const cases: Array<[Record<string, unknown | Error>, Record<string, unknown>, number, string]> = [
    [{ gmail_read_open: new Error(`this is not the connection the mail was read with ${REFRESH}`) }, {}, 502, 'the mail was not kept'],
    [{ gmail_read_open: new Error('this is not the read in progress') }, later('all:x'), 409, 'read_replaced'],
    [{ gmail_read_open: open({ read_id: 'not-a-uuid' }) }, {}, 502, 'the mail was not kept'],
    [{ gmail_read_open: open({ from: 'when' }) }, {}, 502, 'the mail was not kept'],
    [{ gmail_read_open: open({ done: 'yes' }) }, {}, 502, 'the mail was not kept'],
    [{ gmail_read_open: open({ messages: -1 }) }, {}, 502, 'the mail was not kept'],
    [{ gmail_read_open: null }, {}, 502, 'the mail was not kept'],
    [{ gmail_read_mark: new Error('this is not the read in progress') }, {}, 409, 'read_replaced'],
    [{ gmail_read_mark: new Error('there is no such mark') }, later('reservations:'), 502, 'the mail was not kept'],
    [{ gmail_read_keep: new Error('new row violates check constraint "gmail_messages_subject"') }, later('all:'), 502, 'the mail was not kept'],
    [{ gmail_read_keep: new Error('this is not the read in progress') }, later('all:'), 409, 'read_replaced'],
    [{ gmail_read_keep: { messages: 'many' } }, later('all:'), 502, 'the mail was not kept'],
    [{ gmail_read_finish: new Error('this is not the read in progress') }, later('all:last'), 409, 'read_replaced'],
    [{ gmail_read_finish: { messages: 7 } }, later('all:last'), 502, 'the mail was not kept'],
  ]
  for (const [rpc, more, status, error] of cases) {
    const { deps } = world({ rpc, list: () => new Response(JSON.stringify({ messages: [{ id: 'a1' }] }), { status: 200 }) })
    const response = await read(deps, more)
    equal([response.status, await response.text()], [status, JSON.stringify({ error })], JSON.stringify([Object.keys(rpc), more]))
  }
})

Deno.test('a read of the mail is asked for with a read and a cursor together, or with neither', async () => {
  const bad: Array<[Record<string, unknown>, string]> = [
    [{ read_id: READ }, 'read_id and next come together'],
    [{ next: 'all:page-2' }, 'read_id and next come together'],
    [{ read_id: 'one', next: 'all:x' }, 'read_id must be a UUID'],
    [{ read_id: 7, next: 'all:x' }, 'read_id must be a UUID'],
    [{ read_id: READ, next: 'everything:x' }, 'next must be a cursor a reply named'],
    [{ read_id: READ, next: 'all' }, 'next must be a cursor a reply named'],
    [{ read_id: READ, next: 'all:a b' }, 'next must be a cursor a reply named'],
    [{ read_id: READ, next: 7 }, 'next must be a cursor a reply named'],
    [{ read_id: READ, next: `all:${'x'.repeat(2049)}` }, 'next must be a cursor a reply named'],
  ]
  for (const [more, error] of bad) {
    const { deps, calls, sent } = world()
    const response = await read(deps, more)
    equal([response.status, await response.json()], [400, { error }], JSON.stringify(more))
    equal([calls.length, sent.length], [0, 0], JSON.stringify(more))
  }
})

Deno.test('mail the user did not agree to is not read, and Google is not asked', async () => {
  const { deps, calls, sent } = world({ scopes: ['openid', 'https://www.googleapis.com/auth/calendar.events.readonly'] })
  const response = await read(deps)
  equal([response.status, await response.json()], [409, { error: 'mail_not_granted' }])
  equal([calls.map((call) => call.fn), sent.length], [['google_refresh_token'], 0])
  // A connection the database cannot name keeps nothing either.
  const unnamed = world({ rpc: { google_refresh_token: { refresh_token: REFRESH, scopes: [MAIL_SCOPE] } } })
  const second = await read(unnamed.deps)
  equal([second.status, await second.json(), unnamed.sent.length], [502, { error: 'the mail was not kept' }, 0])
})

Deno.test('a reply to the pipeline never holds a mail, a token or a key', async () => {
  const replies: string[] = []
  for (const more of [{}, later('purchases:x'), later('reservations:'), later('all:'), later('all:page-2')]) {
    const { deps } = world()
    replies.push(await (await read(deps, more)).text())
  }
  for (const reply of replies) {
    for (const secret of [ACCESS, REFRESH, SECRET, 'shop.example.com', 'Your order', 'orders@', 'a1', 'ta1']) {
      truthy(!reply.includes(secret), `a reply holds ${secret}: ${reply}`)
    }
    equal(Object.keys(JSON.parse(reply)).sort(), ['cut_short', 'from', 'kept', 'next', 'read_id', 'to'])
  }
})
