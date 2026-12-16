// Reading the mail of a connected Google account: the index (step AB).
//
// A read goes through the user's mail of the last year, one page a call, and keeps one
// row for a mail: when it came, the sender's domain and Gmail's own labels for it. No
// body is ever asked for: a mail is fetched with its headers only, the named ones, and
// the `fields` parameter leaves Gmail's snippet of the text out of the reply. An address
// and a person's name are dropped here, at once: only the domain behind the @ goes on.
//
// A subject line is what a shop or a venue wrote, never what a person wrote. This file
// offers one only for mail Gmail sorts under promotions or updates, and the database
// keeps it only for promotions and for what Gmail itself marks as a purchase or a
// reservation. A reply, a forward, an automatic answer and a bounce carry a person's own
// words: none is offered. A mail about signing in (a code, a password reset, a security
// notice) is kept as a time and a domain only, and a subject with a word for a code in
// it is not offered at all. Groups of digits are taken out of every subject that is.
//
// One call does one page of one stage:
//   purchases      the ids Gmail itself marks as a purchase, five hundred at a time
//   reservations   the same for a reservation
//   all            the mail of the window, a hundred at a time
// The marks come first, so that a page of mail can be judged against them when it is
// kept. The call that finds no mail left ends the read: rows it did not see go.
// The reply names a cursor, which the caller hands back for the next page, and holds
// counts. Never a mail.

import { type Fetch, plainLine, readOnly } from '../_shared/source_rules.ts'
import type { Deps } from './core.ts'

export const MAIL_SCOPE = 'https://www.googleapis.com/auth/gmail.readonly'
export const MESSAGES_URL = 'https://gmail.googleapis.com/gmail/v1/users/me/messages'
// The one host a read of the mail talks to.
export const MAIL_HOSTS = ['gmail.googleapis.com']
// The window of one read: a year back.
export const DAYS_BACK = 365
// Mails fetched in one call, and how many are asked for at the same time. Google gives
// a user about fifty of these a second.
export const PAGE_SIZE = 100
export const TOGETHER = 5
// Ids taken in one call of a flag stage. Google's most.
export const FLAG_PAGE_SIZE = 500
export const SUBJECT_LONGEST = 200
// The headers asked for. No other header of a mail reaches this function.
export const HEADERS = ['From', 'Subject', 'List-Unsubscribe', 'List-Id', 'Precedence', 'Auto-Submitted']
// Everything this function ever sees of a mail.
export const FIELDS = 'id,threadId,labelIds,internalDate,payload(headers(name,value))'
export const LIST_FIELDS = 'messages(id),nextPageToken'

const DAY = 24 * 60 * 60 * 1000
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
// An id as Gmail writes one. It goes into an address, so nothing else is let through.
const ID = /^[0-9A-Za-z_-]{1,64}$/
// Google's token for the next page: printable, with no blank.
const TOKEN = /^[!-~]{1,2048}$/
export const CURSOR = /^(all|purchases|reservations):([!-~]{0,2048})$/
const DOMAIN = /^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$/
const CATEGORIES: ReadonlyArray<readonly [string, string]> = [
  ['CATEGORY_PERSONAL', 'personal'],
  ['CATEGORY_SOCIAL', 'social'],
  ['CATEGORY_PROMOTIONS', 'promotions'],
  ['CATEGORY_UPDATES', 'updates'],
  ['CATEGORY_FORUMS', 'forums'],
]
// Mail that is never kept at all: not sent or received mail.
const NOT_MAIL = ['DRAFT', 'CHAT', 'SPAM', 'TRASH']
// Words of a mail about signing in. Wide on purpose: a subject lost is cheaper than a
// code kept.
const SIGN_IN = /\b(?:verification|verify|verifying|otp|passcode|password|passkey|2fa|mfa|two[- ]factor|two[- ]step|2[- ]step|one[- ]time|single[- ]use|magic link|security (?:alert|code|notice|warning)|sign[- ]?in|sign[- ]?on|log[- ]?in|log[- ]?on|authenticat\w*|access code|login code|confirmation code|confirm your (?:e-?mail|account|identity)|reset|recover\w*|new device)\b/i
// A word for a code, anywhere in a subject and in a few languages (code, Code, codigo,
// kode, PIN). A code is not always digits ("Q4X-9ZK"), so the word alone is enough: a
// subject that holds it is not kept.
const CODE_WORD = /code|c.digo|kode|\bpin\b/i
// Four digits or more, in a row or with single blanks, dots or dashes between them: a
// code is written "482913", "123 456" or "123-456". Digits of every script count.
const DIGIT_GROUP = /\p{Nd}(?:[\s.-]?\p{Nd}){3,}/u
const DIGIT_GROUPS = /\p{Nd}(?:[\s.-]?\p{Nd}){3,}/gu
// How a subject begins when a person's own words follow: a reply, a forward, an
// automatic answer, a bounce, a receipt of reading, an answer to an invitation.
const A_PERSONS = /^\s*(?:re|fw|fwd|aw|wg|sv|tr|automatic reply|auto[- ]?reply|out of office|undeliverable|undelivered|delivery status notification|read|accepted|declined|tentative|tentatively accepted|invitation|updated invitation|canceled|cancelled)\s*:/i
// A subject is looked through at this length before it is cut to the length kept.
const LOOKED_THROUGH = 2000
// A header that was not decoded for us (=?UTF-8?B?...?=): what it says cannot be judged.
const ENCODED = /=\?[^?\s]+\?[bq]\?[^?\s]*\?=/i

export type MailRow = {
  message_id: string
  thread_id: string
  sent_at: string
  from_domain: string | null
  mine: boolean
  bulk: boolean
  category: string | null
  inbox: boolean
  unread: boolean
  starred: boolean
  important: boolean
  kind: 'mail' | 'auth'
  subject: string | null
}

export type Asked = { readId: string | null; next: string | null }

export type PageResult =
  | { ok: true; readId: string; kept: number; next: string | null; from: string; to: string; cutShort: boolean }
  | { ok: false; error: 'google_failed' | 'not_kept' | 'replaced' | 'bad_request' }

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function header(headers: unknown, name: string): string | null {
  if (!Array.isArray(headers)) return null
  const wanted = name.toLowerCase()
  for (const entry of headers) {
    if (isObject(entry) && typeof entry.name === 'string' && entry.name.toLowerCase() === wanted && typeof entry.value === 'string') {
      return entry.value
    }
  }
  return null
}

// The domain a mail came from, out of its From header. The name and the part before the
// @ are not looked at again.
export function domainOf(from: string | null): string | null {
  if (from === null) return null
  const open = from.lastIndexOf('<')
  const close = from.lastIndexOf('>')
  const address = open !== -1 && close > open ? from.slice(open + 1, close) : from
  const at = address.lastIndexOf('@')
  if (at === -1) return null
  const found = /^[A-Za-z0-9.-]+/.exec(address.slice(at + 1))
  if (!found) return null
  const domain = found[0].toLowerCase().replace(/\.+$/, '')
  return DOMAIN.test(domain) ? domain : null
}

// The domains named in GMAIL_SKIP_DOMAINS: senders whose mail is never kept.
export function skipList(setting: string | undefined): string[] {
  return (setting ?? '')
    .split(',')
    .map((entry) => entry.trim().toLowerCase())
    .filter((entry) => DOMAIN.test(entry))
}

function skipped(domain: string | null, skip: readonly string[]): boolean {
  return domain !== null && skip.some((entry) => domain === entry || domain.endsWith(`.${entry}`))
}

export function isSignIn(subject: string): boolean {
  return SIGN_IN.test(subject) || (CODE_WORD.test(subject) && DIGIT_GROUP.test(subject))
}

// A subject as it is offered to the database: plain words, with every group of digits
// taken out, or nothing when digits are still left standing together after that.
export function subjectLine(said: string): string | null {
  let line = plainLine(said, LOOKED_THROUGH)
  // Taking a group out can bring two short runs side by side: look again, a few times.
  for (let round = 0; line !== null && round < 5 && DIGIT_GROUP.test(line); round++) {
    line = plainLine(line.replace(DIGIT_GROUPS, ' '), LOOKED_THROUGH)
  }
  if (line === null || DIGIT_GROUP.test(line)) return null
  return plainLine(line, SUBJECT_LONGEST)
}

// One mail of Google's reply as a row, or null when it is not one to keep: a draft, a
// chat, a mail from before the window, a sender on the skip list, or one this code does
// not understand.
export function toMessage(message: unknown, fromMs: number, nowMs: number, skip: readonly string[]): MailRow | null {
  if (!isObject(message)) return null
  const { id, threadId, internalDate } = message
  if (typeof id !== 'string' || !ID.test(id)) return null
  if (typeof threadId !== 'string' || !ID.test(threadId)) return null
  if (typeof internalDate !== 'string' || !/^\d{1,16}$/.test(internalDate)) return null
  const sent = Number(internalDate)
  if (!Number.isSafeInteger(sent) || sent < fromMs || sent > nowMs + DAY) return null
  const labels = Array.isArray(message.labelIds) ? message.labelIds.filter((label): label is string => typeof label === 'string') : []
  if (NOT_MAIL.some((label) => labels.includes(label))) return null

  const headers = isObject(message.payload) ? message.payload.headers : null
  const domain = domainOf(header(headers, 'From'))
  if (skipped(domain, skip)) return null

  const mine = labels.includes('SENT')
  const precedence = (header(headers, 'Precedence') ?? '').trim().toLowerCase()
  const automatic = (header(headers, 'Auto-Submitted') ?? '').trim().toLowerCase()
  const bulk = header(headers, 'List-Unsubscribe') !== null || header(headers, 'List-Id') !== null ||
    ['bulk', 'list', 'junk'].includes(precedence) || (automatic !== '' && automatic !== 'no')
  const category = CATEGORIES.find(([label]) => labels.includes(label))?.[1] ?? null

  const said = header(headers, 'Subject')
  const readable = said !== null && !ENCODED.test(said)
  const signIn = !mine && readable && isSignIn(said)
  // A subject is offered only for what Gmail sorts as a company's mail, and never when it
  // begins like a person's own words or holds a word for a code. The database keeps it
  // only for promotions and for what Gmail marks as a purchase or a reservation.
  const company = category === 'promotions' || category === 'updates'
  const offers = readable && !mine && !signIn && company && !CODE_WORD.test(said) && !A_PERSONS.test(said)
  return {
    message_id: id,
    thread_id: threadId,
    sent_at: new Date(sent).toISOString(),
    from_domain: domain,
    mine,
    bulk,
    category,
    inbox: labels.includes('INBOX'),
    unread: labels.includes('UNREAD'),
    starred: labels.includes('STARRED'),
    important: labels.includes('IMPORTANT'),
    kind: signIn ? 'auth' : 'mail',
    subject: offers ? subjectLine(said) : null,
  }
}

// The day Gmail's search is asked for, one day early: Gmail reads a date in its own
// time zone, and a row from before the window is dropped here anyway.
function searchDay(fromMs: number): string {
  const day = new Date(fromMs - DAY)
  const two = (value: number) => String(value).padStart(2, '0')
  return `${day.getUTCFullYear()}/${two(day.getUTCMonth() + 1)}/${two(day.getUTCDate())}`
}

type Listed = { ids: string[]; next: string }

async function list(get: Fetch, access: string, q: string, size: number, token: string): Promise<Listed | null> {
  const query = new URLSearchParams({ q, maxResults: String(size), includeSpamTrash: 'false', fields: LIST_FIELDS })
  if (token) query.set('pageToken', token)
  try {
    const response = await get(`${MESSAGES_URL}?${query.toString()}`, { headers: { Authorization: `Bearer ${access}` } })
    if (!response.ok) {
      await response.body?.cancel()
      return null
    }
    const body: unknown = await response.json()
    if (!isObject(body)) return null
    const ids: string[] = []
    for (const entry of Array.isArray(body.messages) ? body.messages : []) {
      if (isObject(entry) && typeof entry.id === 'string' && ID.test(entry.id)) ids.push(entry.id)
    }
    const next = typeof body.nextPageToken === 'string' ? body.nextPageToken : ''
    if (next !== '' && !TOKEN.test(next)) return null
    return { ids, next }
  } catch {
    return null
  }
}

// One mail, headers only. 'gone' when it was deleted since it was listed, null when
// Google did not give it.
async function one(get: Fetch, access: string, id: string): Promise<unknown | 'gone' | null> {
  const query = new URLSearchParams({ format: 'metadata', fields: FIELDS })
  for (const name of HEADERS) query.append('metadataHeaders', name)
  try {
    const response = await get(`${MESSAGES_URL}/${id}?${query.toString()}`, { headers: { Authorization: `Bearer ${access}` } })
    if (response.status === 404) {
      await response.body?.cancel()
      return 'gone'
    }
    if (!response.ok) {
      await response.body?.cancel()
      return null
    }
    const body: unknown = await response.json()
    return isObject(body) ? body : null
  } catch {
    return null
  }
}

type Opened = { readId: string; from: string; to: string; messages: number; full: boolean; done: boolean }

function opened(data: unknown): Opened | null {
  if (!isObject(data)) return null
  const { read_id: readId, from, to, messages, cut_short: full, done } = data
  if (typeof readId !== 'string' || !UUID.test(readId)) return null
  if (typeof from !== 'string' || typeof to !== 'string') return null
  if (!Number.isFinite(Date.parse(from)) || !Number.isFinite(Date.parse(to))) return null
  if (typeof messages !== 'number' || !Number.isInteger(messages) || messages < 0 || typeof full !== 'boolean') return null
  if (typeof done !== 'boolean') return null
  return { readId, from, to, messages, full, done }
}

// One page of a read of the user's mail. `access` is a fresh access token for the
// account, and `connection` names the connection it was made from (the id of its Vault
// secret): the database keeps a page only if the user's connection is still that one.
export async function readMailPage(
  deps: Deps, access: string, user: string, connection: string, asked: Asked, skip: readonly string[],
): Promise<PageResult> {
  // The first call names neither a read nor a cursor. Every later call names both.
  if ((asked.readId === null) !== (asked.next === null)) return { ok: false, error: 'bad_request' }
  if (asked.readId !== null && !UUID.test(asked.readId)) return { ok: false, error: 'bad_request' }
  const cursor = asked.next === null ? ['', 'purchases', ''] : CURSOR.exec(asked.next)
  if (!cursor) return { ok: false, error: 'bad_request' }
  const stage = cursor[1] as 'all' | 'purchases' | 'reservations'
  const token = cursor[2]

  const now = (deps.now ? deps.now() : new Date()).getTime()
  // Asked for before Google is: the database says whether this connection may be read,
  // and which read this page belongs to. A new read gets the window given here.
  const begun = await deps.rpc('gmail_read_open', {
    p_user_id: user,
    p_token_secret: connection,
    p_read_id: asked.readId,
    p_from: new Date(now - DAYS_BACK * DAY).toISOString(),
    p_to: new Date(now).toISOString(),
  })
  if (begun.error) {
    return { ok: false, error: begun.error.message.includes('not the read in progress') ? 'replaced' : 'not_kept' }
  }
  const read = opened(begun.data)
  if (!read) return { ok: false, error: 'not_kept' }
  const fromMs = Date.parse(read.from)
  const answer = (kept: number, next: string | null, cutShort: boolean): PageResult => (
    { ok: true, readId: read.readId, kept, next, from: read.from, to: read.to, cutShort }
  )
  // The mail is only read: GET, to Gmail's host, nothing else.
  const get = readOnly(deps.fetch, MAIL_HOSTS)
  const window = `after:${searchDay(fromMs)}`

  // The read ended, and the caller did not hear it (the reply was lost): it hears it now.
  if (read.done) return answer(read.messages, null, read.full)

  if (stage !== 'all') {
    // The marks: the ids Gmail itself marks, and nothing else of those mails.
    const listed = await list(get, access, `category:${stage} ${window}`, FLAG_PAGE_SIZE, token)
    if (!listed) return { ok: false, error: 'google_failed' }
    const marked = await deps.rpc('gmail_read_mark', {
      p_user_id: user,
      p_token_secret: connection,
      p_read_id: read.readId,
      p_flag: stage === 'purchases' ? 'purchase' : 'reservation',
      p_ids: listed.ids,
    })
    if (marked.error) {
      return { ok: false, error: marked.error.message.includes('not the read in progress') ? 'replaced' : 'not_kept' }
    }
    if (listed.next !== '') return answer(read.messages, `${stage}:${listed.next}`, read.full)
    return answer(read.messages, stage === 'purchases' ? 'reservations:' : 'all:', read.full)
  }

  // The mail. A read that already holds all it takes asks Google for no more.
  let kept = read.messages
  let full = read.full
  let next = ''
  if (!full) {
    const listed = await list(get, access, `${window} -in:chats -in:drafts`, PAGE_SIZE, token)
    if (!listed) return { ok: false, error: 'google_failed' }
    const rows = new Map<string, MailRow>() // by id: a mail Google lists twice is kept once
    for (let at = 0; at < listed.ids.length; at += TOGETHER) {
      const mails = await Promise.all(listed.ids.slice(at, at + TOGETHER).map((id) => one(get, access, id)))
      // One mail Google did not give fails the page: the caller asks for the page again.
      if (mails.some((mail) => mail === null)) return { ok: false, error: 'google_failed' }
      for (const mail of mails) {
        const row = mail === 'gone' ? null : toMessage(mail, fromMs, now, skip)
        if (row) rows.set(row.message_id, row)
      }
    }
    const page = await deps.rpc('gmail_read_keep', {
      p_user_id: user,
      p_token_secret: connection,
      p_read_id: read.readId,
      p_messages: [...rows.values()],
    })
    if (page.error) {
      return { ok: false, error: page.error.message.includes('not the read in progress') ? 'replaced' : 'not_kept' }
    }
    if (!isObject(page.data) || typeof page.data.messages !== 'number' || typeof page.data.full !== 'boolean') {
      return { ok: false, error: 'not_kept' }
    }
    kept = page.data.messages
    full = page.data.full
    next = listed.next
  }
  if (next !== '' && !full) return answer(kept, `all:${next}`, false)

  // Nothing is left to ask for: the read ends, and rows it did not see go.
  const ended = await deps.rpc('gmail_read_finish', { p_user_id: user, p_token_secret: connection, p_read_id: read.readId })
  if (ended.error) {
    return { ok: false, error: ended.error.message.includes('not the read in progress') ? 'replaced' : 'not_kept' }
  }
  if (!isObject(ended.data) || typeof ended.data.messages !== 'number' || typeof ended.data.cut_short !== 'boolean') {
    return { ok: false, error: 'not_kept' }
  }
  return answer(ended.data.messages, null, ended.data.cut_short)
}
