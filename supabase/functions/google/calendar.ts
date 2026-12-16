// Reading the calendar of a connected Google account (step AA).
//
// One read asks Google for the events of the user's own calendar in a fixed window and
// hands all of them to google_calendar_replace, which replaces what was kept for the user
// in one transaction. The access token is used here and goes nowhere else.
//
// What is asked for is what is kept: when, the title, the place, and a few flags and
// counts. The `fields` parameter leaves the rest out of Google's reply: no description,
// no guest's name or address, no link, no attachment ever reaches this function. People
// paste join links into a title or a place, so links and mail addresses are taken out of
// those two as well.
// A birthday is not kept: it is called by another person's name.
//
// The reply to the pipeline holds counts and the window. Never an event.

import type { Deps } from './core.ts'

export const CALENDAR_SCOPE = 'https://www.googleapis.com/auth/calendar.events.readonly'
export const EVENTS_URL = 'https://www.googleapis.com/calendar/v3/calendars/primary/events'
// Everything this function ever sees of an event.
export const FIELDS =
  'timeZone,nextPageToken,items(id,status,summary,location,start,end,recurringEventId,eventType,transparency,organizer(self),attendees(self,responseStatus,resource),created,updated)'
// The window of one read: a year back, and two months ahead.
export const DAYS_BACK = 365
export const DAYS_AHEAD = 60
// Google gives at most 2,500 events a page. Four pages are 10,000, which is also the most
// the database takes for one read.
export const PAGE_SIZE = 2500
export const MAX_PAGES = 4

const DAY = /^\d{4}-\d{2}-\d{2}$/
// A moment as Google writes one (RFC 3339): a date, a time, and Z or an offset.
const MOMENT = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,9})?(Z|[+-]\d{2}:\d{2})$/
const ZONE = /^[A-Za-z0-9_+/-]{1,64}$/
// An id as Google writes one: printable, with no blank.
const ID = /^[!-~]{1,1024}$/
// A link: anything with a scheme, anything that starts with www., and a host with a path
// behind it (zoom.us/j/...). What follows it up to the next blank goes too: that is where
// a passcode sits.
const LINK = /(?:[a-z][a-z0-9+.-]*:\/\/|www\.)\S*|\b[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}\/\S*/gi
// Links that are written without slashes: a dial-in number with its PIN, a mail address
// behind mailto, an app's own join link.
const BARE_LINK = /\b(?:tel|sms|mailto|sip|sips|callto|skype|facetime|msteams|zoommtg|zoomus|webcal|webex|gmeet):\S*/gi
// A mail address on its own: a guest's address is never kept.
const ADDRESS = /\S+@\S+\.\S+/g
// The patterns are run on this many characters at most: they slow down with the square
// of a long text, and the platform gives a function two seconds.
const LONGEST = 2000
// Control characters, and half of a pair of surrogates: the database takes neither.
const UNPRINTABLE = /[\u0000-\u001f\u007f-\u009f\u2028\u2029]|[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/g
const KIND = /^[A-Za-z]{1,40}$/
const ANSWERS = ['accepted', 'declined', 'tentative', 'needsAction']

export type Row = {
  event_id: string
  series_id: string | null
  status: string
  title: string | null
  place: string | null
  all_day: boolean
  starts_at: string | null
  ends_at: string | null
  start_date: string | null
  end_date: string | null
  time_zone: string | null
  kind: string
  busy: boolean
  mine: boolean
  guests: number
  my_answer: string | null
  made_at: string | null
  changed_at: string | null
}

export type ReadResult =
  | { ok: true; events: number; from: string; to: string; cutShort: boolean }
  | { ok: false; error: 'google_failed' | 'not_kept' }

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

// A line of text as it is kept: plain words with no link in it, single blanks, at most
// 500 characters, or nothing.
function text(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const plain = Array.from(value).slice(0, LONGEST).join('')
    .replace(UNPRINTABLE, ' ')
    .replace(LINK, ' ')
    .replace(BARE_LINK, ' ')
    .replace(ADDRESS, ' ')
    .replace(/:\/\//g, ' ') // whatever is left of a link the pattern did not take whole
    .replace(/\s+/g, ' ')
    .trim()
  const cut = Array.from(plain).slice(0, 500).join('').trim()
  return cut === '' ? null : cut
}

// A moment Google gave, as it is kept. Google marks some old events with the year 0000,
// which the database cannot hold: anything before 1970 is left out.
function moment(value: unknown): string | null {
  if (typeof value !== 'string' || !MOMENT.test(value)) return null
  const time = Date.parse(value)
  return Number.isFinite(time) && time >= 0 ? value : null
}

// One event of Google's reply as a row, or null when it is not one to keep: a cancelled
// event, or one this code does not understand. `zone` is the calendar's own time zone.
export function toRow(event: unknown, zone: unknown): Row | null {
  if (!isObject(event)) return null
  const { id, status, start, end } = event
  if (typeof id !== 'string' || !ID.test(id)) return null
  if (status !== 'confirmed' && status !== 'tentative') return null
  // Google makes birthdays from the user's contacts: other people's names and days.
  if (event.eventType === 'birthday') return null
  if (!isObject(start) || !isObject(end)) return null

  const allDay = typeof start.date === 'string'
  let when: Pick<Row, 'starts_at' | 'ends_at' | 'start_date' | 'end_date'>
  if (allDay) {
    if (typeof end.date !== 'string' || !DAY.test(start.date as string) || !DAY.test(end.date)) return null
    if (end.date < (start.date as string)) return null
    when = { starts_at: null, ends_at: null, start_date: start.date as string, end_date: end.date }
  } else {
    const startsAt = moment(start.dateTime)
    const endsAt = moment(end.dateTime)
    if (!startsAt || !endsAt || Date.parse(endsAt) < Date.parse(startsAt)) return null
    when = { starts_at: startsAt, ends_at: endsAt, start_date: null, end_date: null }
  }

  const named = typeof start.timeZone === 'string' ? start.timeZone : zone
  const series = event.recurringEventId
  const attendees = Array.isArray(event.attendees) ? event.attendees.filter(isObject) : []
  const me = attendees.find((attendee) => attendee.self === true)
  const answer = me && typeof me.responseStatus === 'string' && ANSWERS.includes(me.responseStatus) ? me.responseStatus : null
  return {
    event_id: id,
    series_id: typeof series === 'string' && ID.test(series) ? series : null,
    status,
    title: text(event.summary),
    place: text(event.location),
    all_day: allDay,
    ...when,
    time_zone: typeof named === 'string' && ZONE.test(named) ? named : null,
    kind: typeof event.eventType === 'string' && KIND.test(event.eventType) ? event.eventType : 'default',
    // Google leaves transparency out for an event that blocks the time. An invitation
    // the user declined does not block theirs.
    busy: event.transparency !== 'transparent' && answer !== 'declined',
    mine: isObject(event.organizer) && event.organizer.self === true,
    // The other people on the invitation, as a number. A room is not a person.
    guests: attendees.filter((attendee) => attendee.self !== true && attendee.resource !== true).length,
    my_answer: answer,
    made_at: moment(event.created),
    changed_at: moment(event.updated),
  }
}

// One read of the user's own calendar. `access` is a fresh access token for the account,
// and `connection` names the connection it was made from (the id of its Vault secret):
// the database keeps the read only if the user's connection is still that one.
export async function readCalendar(deps: Deps, access: string, user: string, connection: string): Promise<ReadResult> {
  const now = (deps.now ? deps.now() : new Date()).getTime()
  const day = 24 * 60 * 60 * 1000
  const from = new Date(now - DAYS_BACK * day).toISOString()
  const to = new Date(now + DAYS_AHEAD * day).toISOString()

  const rows = new Map<string, Row>() // by id: an event Google lists twice is kept once
  let pageToken = ''
  let cutShort = false
  for (let page = 0; ; page++) {
    if (page === MAX_PAGES) {
      cutShort = true
      break
    }
    const query = new URLSearchParams({
      // Each meeting of a repeating series is an event of its own, in the order they start.
      singleEvents: 'true',
      orderBy: 'startTime',
      timeMin: from,
      timeMax: to,
      maxResults: String(PAGE_SIZE),
      fields: FIELDS,
    })
    if (pageToken) query.set('pageToken', pageToken)
    let body: unknown
    try {
      const response = await deps.fetch(`${EVENTS_URL}?${query.toString()}`, {
        method: 'GET',
        headers: { Authorization: `Bearer ${access}` },
      })
      if (!response.ok) return { ok: false, error: 'google_failed' }
      body = await response.json()
    } catch {
      return { ok: false, error: 'google_failed' }
    }
    if (!isObject(body)) return { ok: false, error: 'google_failed' }
    for (const event of Array.isArray(body.items) ? body.items : []) {
      const row = toRow(event, body.timeZone)
      if (row) rows.set(row.event_id, row)
    }
    if (typeof body.nextPageToken !== 'string' || body.nextPageToken === '') break
    pageToken = body.nextPageToken
  }

  const kept = await deps.rpc('google_calendar_replace', {
    p_user_id: user,
    p_token_secret: connection,
    p_from: from,
    p_to: to,
    p_events: [...rows.values()],
    p_cut_short: cutShort,
  })
  if (kept.error || !isObject(kept.data) || typeof kept.data.events !== 'number') return { ok: false, error: 'not_kept' }
  return { ok: true, events: kept.data.events, from, to, cutShort }
}
