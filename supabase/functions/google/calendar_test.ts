// Tests for calendar.ts and the read_calendar op of core.ts. Run by hand:
//
//     deno test supabase/functions/google/calendar_test.ts
//
// No network and no database: the environment, the database call, fetch and the clock are
// stand-ins.

import { CALENDAR_SCOPE, DAYS_AHEAD, DAYS_BACK, EVENTS_URL, FIELDS, MAX_PAGES, PAGE_SIZE, toRow } from './calendar.ts'
import { type Deps, handle, TOKEN_URL } from './core.ts'

const BASE = 'https://project.supabase.co'
const USER = '0b0e6f0a-1c2d-4e3f-8a9b-0c1d2e3f4a5b'
const REFRESH = '1//refresh-token-that-must-not-leak'
const ACCESS = 'ya29.access-token-that-must-not-leak'
const SECRET = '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leak'
const NOW = new Date('2026-12-15T20:00:00.000Z')
// Which connection the token is: the id of its Vault secret, as the database names it.
const CONNECTION = '5b0e6f0a-1c2d-4e3f-8a9b-0c1d2e3f4a5c'

function equal(actual: unknown, expected: unknown, what = ''): void {
  const a = JSON.stringify(actual)
  const e = JSON.stringify(expected)
  if (a !== e) throw new Error(`${what}: got ${a}, expected ${e}`)
}

function truthy(value: unknown, what: string): void {
  if (!value) throw new Error(what)
}

// An event as Google sends it when asked for FIELDS.
function meeting(id = 'evt-1', changes: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id,
    status: 'confirmed',
    summary: 'Coffee with the team',
    location: 'Cafe Strada',
    start: { dateTime: '2026-12-15T15:00:00-08:00', timeZone: 'America/Los_Angeles' },
    end: { dateTime: '2026-12-15T15:30:00-08:00', timeZone: 'America/Los_Angeles' },
    organizer: { self: true },
    attendees: [{ self: true, responseStatus: 'accepted' }, { responseStatus: 'needsAction' }, { responseStatus: 'declined' }],
    created: '2026-12-01T10:00:00.000Z',
    updated: '2026-12-02T10:00:00.000Z',
    ...changes,
  }
}

const ROW = {
  event_id: 'evt-1', series_id: null, status: 'confirmed', title: 'Coffee with the team', place: 'Cafe Strada',
  all_day: false, starts_at: '2026-12-15T15:00:00-08:00', ends_at: '2026-12-15T15:30:00-08:00', start_date: null,
  end_date: null, time_zone: 'America/Los_Angeles', kind: 'default', busy: true, mine: true, guests: 2,
  my_answer: 'accepted', made_at: '2026-12-01T10:00:00.000Z', changed_at: '2026-12-02T10:00:00.000Z',
}

type Call = { fn: string; args: Record<string, unknown> }
type Sent = { url: string; method: string; authorization: string | null; body: string; redirect: string | undefined }

function world(options: {
  scopes?: string[]
  rpc?: Record<string, unknown | Error>
  token?: () => Response
  calendar?: (url: URL, n: number) => Response
} = {}) {
  const calls: Call[] = []
  const sent: Sent[] = []
  const env: Record<string, string | undefined> = {
    GOOGLE_CLIENT_ID: 'client-id.apps.googleusercontent.com',
    GOOGLE_CLIENT_SECRET: SECRET,
    SUPABASE_URL: BASE,
    INGEST_TOKEN: 'ingest-token',
  }
  const answers: Record<string, unknown | Error> = {
    google_refresh_token: { refresh_token: REFRESH, scopes: options.scopes ?? ['openid', CALENDAR_SCOPE], token_secret: CONNECTION },
    google_token_checked: { status: 'connected' },
    google_calendar_replace: { events: 1 },
    ...options.rpc,
  }
  let pages = 0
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
      sent.push({ url: input, method: init?.method ?? 'GET', authorization: headers.get('Authorization'), body: String(init?.body ?? ''), redirect: init?.redirect })
      if (input === TOKEN_URL) {
        return Promise.resolve(options.token ? options.token() : new Response(JSON.stringify({ access_token: ACCESS, expires_in: 3599 }), { status: 200 }))
      }
      const page = options.calendar
        ? options.calendar(new URL(input), pages)
        : new Response(JSON.stringify({ timeZone: 'America/Los_Angeles', items: [meeting()] }), { status: 200 })
      pages += 1
      return Promise.resolve(page)
    },
  }
  return { deps, calls, sent }
}

const read = (deps: Deps, token = 'ingest-token', user: unknown = USER) =>
  handle(
    new Request(`${BASE}/google`, { method: 'POST', headers: { 'x-ingest-token': token }, body: JSON.stringify({ op: 'read_calendar', user_id: user }) }),
    deps,
  )

const stored = (calls: Call[]) => calls.filter((call) => call.fn === 'google_calendar_replace')
const asked = (sent: Sent[]) => sent.filter((request) => request.url.startsWith(EVENTS_URL))

Deno.test('an event with a time becomes a row with its time, title, place and counts', () => {
  equal(toRow(meeting(), 'Europe/Berlin'), ROW)
})

Deno.test('a whole-day event keeps its dates and no time', () => {
  const row = toRow(meeting('day', { start: { date: '2026-12-24' }, end: { date: '2026-12-26' }, transparency: 'transparent', attendees: undefined, organizer: {} }), 'Europe/Berlin')
  equal(row, {
    ...ROW, event_id: 'day', all_day: true, starts_at: null, ends_at: null, start_date: '2026-12-24', end_date: '2026-12-26',
    time_zone: 'Europe/Berlin', busy: false, mine: false, guests: 0, my_answer: null,
  })
})

Deno.test('who the guests are is never in a row, only how many', () => {
  const guests = [
    { self: true, responseStatus: 'tentative', email: 'me@example.com' },
    { email: 'guest@example.com', displayName: 'A Guest', responseStatus: 'accepted' },
    'not a guest', null,
  ]
  const row = toRow(meeting('evt-1', { attendees: guests, description: 'SECRET-NOTES', hangoutLink: 'https://meet.example/x', creator: { email: 'c@example.com' } }), null)
  equal([row!.guests, row!.my_answer], [1, 'tentative'])
  // A room on the invitation is not a person.
  const rooms = [{ self: true, responseStatus: 'accepted' }, { resource: true, responseStatus: 'accepted' }, { responseStatus: 'accepted' }, { resource: false }]
  equal(toRow(meeting('evt-1', { attendees: rooms }), null)!.guests, 2)
  const whole = JSON.stringify(row)
  for (const hidden of ['example.com', 'A Guest', 'SECRET-NOTES', 'meet.example']) truthy(!whole.includes(hidden), `${hidden} is in the row`)
  equal(Object.keys(row!).sort(), Object.keys(ROW).sort(), 'a row has the columns of the table and no other')
})

Deno.test('what Google is asked for names no description, no guest and no link', () => {
  const names = FIELDS.split(/[^A-Za-z]+/).filter(Boolean)
  for (const hidden of ['description', 'email', 'displayName', 'htmlLink', 'hangoutLink', 'conferenceData', 'attachments', 'creator', 'extendedProperties', 'source', 'comment', 'gadget']) {
    truthy(!names.includes(hidden), `${hidden} is asked for`)
  }
  // Every name that is asked for, so that one more is a decision and not a slip.
  equal(
    [...new Set(names)].sort(),
    ['attendees', 'created', 'end', 'eventType', 'id', 'items', 'location', 'nextPageToken', 'organizer', 'recurringEventId',
      'resource', 'responseStatus', 'self', 'start', 'status', 'summary', 'timeZone', 'transparency', 'updated'],
  )
  truthy(FIELDS.includes('attendees(self,responseStatus,resource)'), 'of a guest only whether it is the user or a room, and the answer')
  truthy(FIELDS.includes('organizer(self)'), 'of the organizer only whether it is the user')
})

Deno.test('an event that is cancelled or not understood is not a row', () => {
  const far = 'x'.repeat(1025)
  for (const [what, event] of [
    ['cancelled', meeting('a', { status: 'cancelled' })],
    // Google makes these from the user's contacts: another person's name and day.
    ['a birthday', meeting('a', { eventType: 'birthday', summary: 'A Friend\u2019s birthday' })],
    ['an id with a blank', meeting('evt 1', {})],
    ['an id with a line break', meeting('evt\n1', {})],
    ['an id that is not plain', meeting('evt-\u00e9', {})],
    ['no status', meeting('a', { status: undefined })],
    ['no id', meeting('', {})],
    ['an id that is too long', meeting(far, {})],
    ['no start', meeting('a', { start: undefined })],
    ['no end', meeting('a', { end: {} })],
    ['an end before the start', meeting('a', { end: { dateTime: '2026-12-15T14:59:59-08:00' } })],
    ['a start that is no moment', meeting('a', { start: { dateTime: 'tomorrow at three' } })],
    ['a start with no offset', meeting('a', { start: { dateTime: '2026-12-15T15:00:00' } })],
    ['a day that is no date', meeting('a', { start: { date: '24 December' }, end: { date: '2026-12-26' } })],
    ['a day with a time in it', meeting('a', { start: { date: '2026-12-24T00:00' }, end: { date: '2026-12-26' } })],
    ['an end day that is no date', meeting('a', { start: { date: '2026-12-24' }, end: { date: '2026-12-26 or so' } })],
    ['a whole day that ends before it starts', meeting('a', { start: { date: '2026-12-24' }, end: { date: '2026-12-23' } })],
    ['a whole day with a timed end', meeting('a', { start: { date: '2026-12-24' }, end: { dateTime: '2026-12-25T00:00:00Z' } })],
    ['not an event', 'event'], ['nothing', null], ['a list', []],
  ] as Array<[string, unknown]>) {
    equal(toRow(event, null), null, what)
  }
})

Deno.test('a link is taken out of a title and a place, with what follows it', () => {
  // People paste the join link into the place or the title. It carries the passcode.
  const cases: Array<[string, string | null]> = [
    ['https://us02web.zoom.example/j/8123456789?pwd=SECRETpass1', null],
    ['Sync https://meet.example/abc-defg-hij now', 'Sync now'],
    ['Call (zoommtg://zoom.example/join?confno=812&pwd=SECRET)', 'Call ('],
    ['www.calendly.example/me/30min', null],
    ['see www.meet.example now', 'see now'],
    ['zoom.example/j/8123456789?pwd=SECRETpass1 room 4', 'room 4'],
    ['Lunch at cafe.example/menu', 'Lunch at'],
    ['HTTPS://MEET.EXAMPLE/X', null],
    ['what is left ://of one', 'what is left of one'],
    // Links that are written without slashes, and a mail address on its own.
    ['Dial in tel:+16465550100,,85123456789#,,,,*SECRET# or join', 'Dial in or join'],
    ['mailto:jane@guest.example', null],
    ['Join msteams:/l/meetup-join/19%3aSECRET here', 'Join here'],
    ['SIP:room@video.example', null],
    ['Lunch with jane@guest.example today', 'Lunch with today'],
    // Plain words stay as they are, and so does a number with a dot and a slash.
    ['Cafe Strada, 2300 College Ave', 'Cafe Strada, 2300 College Ave'],
    ['Score 3.5/5 review', 'Score 3.5/5 review'],
    ['1:1 with Sam', '1:1 with Sam'],
    ['Call: tel 555 0100 @ noon', 'Call: tel 555 0100 @ noon'],
  ]
  for (const [given, kept] of cases) {
    const row = toRow(meeting('evt-1', { summary: given, location: given }), null)!
    equal([row.title, row.place], [kept, kept], given)
    const whole = JSON.stringify(row)
    truthy(!whole.includes('SECRET') && !whole.includes('://') && !whole.includes('guest.example'), `${given}: a link is kept`)
  }
})

Deno.test('a very long title is cut before it is looked through, and quickly', () => {
  // One invitation with a huge title must not use up the function's two seconds.
  const huge = `Start ${'a.b'.repeat(200000)} https://meet.example/SECRET`
  const began = performance.now()
  const row = toRow(meeting('evt-1', { summary: huge, location: huge }), null)!
  truthy(performance.now() - began < 500, 'a long title takes long')
  equal([row.title!.length, row.title!.startsWith('Start a.ba.b'), row.place!.length], [500, true, 500])
  truthy(!JSON.stringify(row).includes('SECRET'), 'what is past the cut is kept')
})

Deno.test('a title or a place the database could not hold is made plain', () => {
  const row = toRow(meeting('evt-1', { summary: 'Line one\nline\ttwo\u0000 \u0085 end\u2028', location: `half \ud83d of a pair \udc00 here` }), null)!
  equal([row.title, row.place], ['Line one line two end', 'half of a pair here'])
  // A whole pair is a character and stays.
  equal(toRow(meeting('evt-1', { summary: 'Party \ud83c\udf89' }), null)!.title, 'Party \ud83c\udf89')
  // The row goes to the database as JSON: nothing in it may be a character jsonb refuses.
  truthy(!/[\u0000-\u001f]/.test(JSON.parse(JSON.stringify(row)).title), 'a control character is kept')
})

Deno.test('an invitation the user declined does not block their time', () => {
  const busy = (attendees: unknown, transparency?: string) => toRow(meeting('evt-1', { attendees, transparency }), null)!.busy
  equal(busy([{ self: true, responseStatus: 'declined' }, { responseStatus: 'accepted' }]), false)
  equal(busy([{ self: true, responseStatus: 'accepted' }, { responseStatus: 'declined' }]), true)
  equal(busy([{ self: true, responseStatus: 'tentative' }]), true)
  equal(busy(undefined), true)
  equal(busy(undefined, 'transparent'), false)
})

Deno.test('odd values are left out and the event is kept', () => {
  const row = toRow(meeting('evt-1', {
    summary: `  ${'t'.repeat(600)}  `, location: '   ', recurringEventId: 'series-9', eventType: 'focusTime',
    start: { dateTime: '2026-12-15T15:00:00-08:00', timeZone: 'Not A Zone; drop' },
    // Google marks some old events with the year 0000.
    created: '0000-12-31T00:00:00.000Z', updated: 'yesterday',
    attendees: [{ self: true, responseStatus: 'maybe' }],
  }), 'UTC')
  equal(
    [row!.title!.length, row!.place, row!.series_id, row!.kind, row!.time_zone, row!.made_at, row!.changed_at, row!.my_answer, row!.guests],
    [500, null, 'series-9', 'focusTime', null, null, null, null, 0],
  )
  equal(toRow(meeting('evt-1', { eventType: 'weird kind!', start: { dateTime: '2026-12-15T15:00:00-08:00' } }), 'UTC')!.kind, 'default')
  equal(toRow(meeting('evt-1', { start: { dateTime: '2026-12-15T15:00:00-08:00' } }), 'Asia/Kolkata')!.time_zone, 'Asia/Kolkata')
  equal(toRow(meeting('evt-1', { summary: 7, location: ['x'] }), null)!.title, null)
  // A series id that is not plain is left out, and the event is kept.
  equal(toRow(meeting('evt-1', { recurringEventId: 'series 9' }), null)!.series_id, null)
})

Deno.test('a read asks Google for one window of the user\'s own calendar and keeps it through the database', async () => {
  const { deps, calls, sent } = world()
  const response = await read(deps)
  const day = 24 * 60 * 60 * 1000
  const from = new Date(NOW.getTime() - DAYS_BACK * day).toISOString()
  const to = new Date(NOW.getTime() + DAYS_AHEAD * day).toISOString()
  equal([response.status, await response.json()], [200, { kept: 1, from, to, cut_short: false, next: null }])

  equal(sent.map((request) => request.url.split('?')[0]), [TOKEN_URL, EVENTS_URL])
  const asking = new URL(sent[1].url)
  equal([sent[1].method, sent[1].authorization, sent[1].body], ['GET', `Bearer ${ACCESS}`, ''])
  equal(Object.fromEntries(asking.searchParams), {
    singleEvents: 'true', orderBy: 'startTime', timeMin: from, timeMax: to, maxResults: String(PAGE_SIZE), fields: FIELDS,
  })
  equal(calls.map((call) => call.fn), ['google_refresh_token', 'google_token_checked', 'google_calendar_replace'])
  // The read is handed over with the connection it was made with: the database keeps it
  // only if the user's connection is still that one.
  equal(stored(calls)[0].args, { p_user_id: USER, p_token_secret: CONNECTION, p_from: from, p_to: to, p_events: [ROW], p_cut_short: false })
})

Deno.test('the reply to the pipeline holds counts and never an event or a token', async () => {
  const { deps } = world({ rpc: { google_calendar_replace: { events: 1, title: 'Coffee with the team' } } })
  const response = await read(deps)
  const told = `${response.status} ${JSON.stringify([...response.headers])} ${await response.text()}`
  for (const hidden of [ACCESS, REFRESH, SECRET, 'Coffee', 'Cafe Strada', 'evt-1']) truthy(!told.includes(hidden), `${hidden} is in the reply`)
})

Deno.test('the access token goes to Google\'s calendar address and nowhere else', async () => {
  const { deps, calls, sent } = world()
  await read(deps)
  for (const request of sent) {
    equal(request.authorization, request.url.startsWith(EVENTS_URL) ? `Bearer ${ACCESS}` : null, request.url)
    truthy(!request.url.includes(ACCESS) && !request.body.includes(ACCESS), 'the token is in an address or a body')
  }
  truthy(!JSON.stringify(calls).includes(ACCESS), 'the token is handed to the database')
})

Deno.test('a calendar of several pages is read to its end and kept as one read', async () => {
  const pages = [
    { timeZone: 'UTC', nextPageToken: 'page-2', items: [meeting('a'), meeting('b'), meeting('gone', { status: 'cancelled' })] },
    { timeZone: 'UTC', nextPageToken: 'page-3', items: [meeting('b', { summary: 'Listed twice' }), meeting('c')] },
    { timeZone: 'UTC', items: [meeting('d')] },
  ]
  const { deps, calls, sent } = world({
    rpc: { google_calendar_replace: { events: 4 } },
    calendar: (_url, n) => new Response(JSON.stringify(pages[n]), { status: 200 }),
  })
  equal((await (await read(deps)).json()).kept, 4)
  equal(asked(sent).map((request) => new URL(request.url).searchParams.get('pageToken')), [null, 'page-2', 'page-3'])
  equal(stored(calls).length, 1, 'one read, one write')
  const kept = stored(calls)[0].args.p_events as Array<{ event_id: string; title: string }>
  equal(kept.map((row) => [row.event_id, row.title]), [['a', 'Coffee with the team'], ['b', 'Listed twice'], ['c', 'Coffee with the team'], ['d', 'Coffee with the team']])
  equal(stored(calls)[0].args.p_cut_short, false)
})

Deno.test('a calendar with more pages than a read takes is cut short and says so', async () => {
  const { deps, calls, sent } = world({
    calendar: (_url, n) => new Response(JSON.stringify({ nextPageToken: `page-${n + 2}`, items: [meeting(`e${n}`)] }), { status: 200 }),
  })
  const body = await (await read(deps)).json()
  equal(asked(sent).length, MAX_PAGES)
  equal([body.cut_short, stored(calls)[0].args.p_cut_short, (stored(calls)[0].args.p_events as unknown[]).length], [true, true, MAX_PAGES])
})

Deno.test('a calendar the user did not agree to is not asked for', async () => {
  for (const scopes of [['openid', 'https://www.googleapis.com/auth/gmail.readonly'], [], ['https://www.googleapis.com/auth/calendar']]) {
    const { deps, calls, sent } = world({ scopes })
    const response = await read(deps)
    equal([response.status, await response.json()], [409, { error: 'calendar_not_granted' }])
    equal([sent, calls.map((call) => call.fn)], [[], ['google_refresh_token']], 'Google is not asked for a token either')
  }
})

Deno.test('a read is not started when the database does not say which connection the token is', async () => {
  for (const secret of [undefined, null, 'not-a-uuid', 7]) {
    const { deps, calls, sent } = world({ rpc: { google_refresh_token: { refresh_token: REFRESH, scopes: [CALENDAR_SCOPE], token_secret: secret } } })
    const response = await read(deps)
    equal([response.status, await response.json()], [502, { error: 'the calendar was not kept' }], String(secret))
    equal([sent, stored(calls)], [[], []], 'Google is not asked and nothing is written')
  }
})

Deno.test('the other op is as it was: an access token, with or without a named connection', async () => {
  for (const held of [{ refresh_token: REFRESH, scopes: ['openid'] }, { refresh_token: REFRESH, scopes: ['openid'], token_secret: CONNECTION }]) {
    const { deps, sent } = world({ rpc: { google_refresh_token: held } })
    const response = await handle(
      new Request(`${BASE}/google`, { method: 'POST', headers: { 'x-ingest-token': 'ingest-token' }, body: JSON.stringify({ op: 'access_token', user_id: USER }) }),
      deps,
    )
    equal([response.status, await response.json()], [200, { access_token: ACCESS, expires_in: 3599, scopes: ['openid'] }])
    equal(asked(sent), [], 'the calendar is not read')
  }
})

Deno.test('with no connected account, or one Google no longer takes, nothing is read', async () => {
  const none = world({ rpc: { google_refresh_token: new Error('Google is not connected for this user') } })
  equal([(await read(none.deps)).status, none.sent], [409, []])
  const gone = world({ token: () => new Response('{"error":"invalid_grant"}', { status: 400 }) })
  const response = await read(gone.deps)
  equal([response.status, await response.json()], [409, { error: 'needs_sign_in' }])
  equal(gone.calls[1], { fn: 'google_token_checked', args: { p_user_id: USER, p_valid: false } })
  equal([asked(gone.sent), stored(gone.calls)], [[], []])
})

Deno.test('a read Google does not answer keeps nothing, and what was kept before stays', async () => {
  for (const calendar of [
    () => new Response('{"error":{"code":403,"message":"Insufficient Permission"}}', { status: 403 }),
    () => new Response('{"error":{"code":500}}', { status: 500 }),
    () => new Response('not json', { status: 200 }),
    () => new Response('[]', { status: 200 }),
    () => { throw new Error(`network down ${ACCESS}`) },
    // The second page fails: the first is not kept on its own.
    (_url: URL, n: number) => n === 0 ? new Response(JSON.stringify({ nextPageToken: 'p2', items: [meeting()] }), { status: 200 }) : new Response('{}', { status: 503 }),
  ]) {
    const { deps, calls } = world({ calendar })
    const response = await read(deps)
    const text = await response.text()
    equal([response.status, JSON.parse(text)], [502, { error: 'Google did not give the calendar' }])
    equal(stored(calls), [], 'nothing is written')
    truthy(!text.includes(ACCESS), 'the token is in the reply')
  }
})

Deno.test('a read the database does not take is said plainly', async () => {
  for (const answer of [new Error(`events must be a list ${ACCESS}`), { events: 'many' }, null]) {
    const { deps } = world({ rpc: { google_calendar_replace: answer } })
    const response = await read(deps)
    equal([response.status, await response.json()], [502, { error: 'the calendar was not kept' }])
  }
})

Deno.test('an empty calendar is a read of nothing', async () => {
  const { deps, calls } = world({
    rpc: { google_calendar_replace: { events: 0 } },
    calendar: () => new Response(JSON.stringify({ timeZone: 'UTC' }), { status: 200 }),
  })
  equal((await (await read(deps)).json()).kept, 0)
  equal(stored(calls)[0].args.p_events, [])
})

Deno.test('the read is behind the ingest token and takes a user id', async () => {
  const shut = world()
  equal([(await read(shut.deps, 'wrong')).status, shut.calls, shut.sent], [401, [], []])
  const odd = world()
  equal([(await read(odd.deps, 'ingest-token', 'me')).status, odd.calls, odd.sent], [400, [], []])
})
