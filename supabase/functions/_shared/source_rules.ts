// The rules every source is read under, whoever provides it: Google today, a bought
// service tomorrow. A source's own code decides what it asks for. What it may do, and
// what a line of text looks like when it is kept, is decided here once.
//
// 1. A source is only read. readOnly() gives a source the one fetch it may use: GET,
//    over https, to the hosts the source names, and no redirect is followed. Anything
//    else is refused before a request is made.
// 2. A line of text that is kept is plain words. plainLine() takes out links, mail
//    addresses and characters that cannot be shown: people paste join links with their
//    passcodes into titles, and a sender writes a tracking link into a subject.

export type Fetch = (input: string, init?: RequestInit) => Promise<Response>

export function readOnly(fetch: Fetch, hosts: readonly string[]): Fetch {
  return (input, init) => {
    let url: URL
    try {
      url = new URL(input)
    } catch {
      return Promise.reject(new Error('a source is read from an address'))
    }
    const method = (init?.method ?? 'GET').toUpperCase()
    if (method !== 'GET' || (init?.body !== undefined && init?.body !== null)) {
      return Promise.reject(new Error('a source is only read'))
    }
    if (url.protocol !== 'https:' || url.port !== '' || url.username !== '' || url.password !== '' || !hosts.includes(url.hostname)) {
      return Promise.reject(new Error('a source is read from its own hosts only'))
    }
    // A redirect could lead to another host: it is an error, not followed.
    return fetch(input, { ...init, method: 'GET', redirect: 'error' })
  }
}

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
// Only escapes of characters that cannot be typed stand in this pattern.
const UNPRINTABLE = /[\u0000-\u001f\u007f-\u009f]|[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/g
// The line and the paragraph separator (U+2028, U+2029), named by their numbers: written
// out, either one would end this line of code.
const SEPARATORS = new RegExp(`[${String.fromCharCode(0x2028, 0x2029)}]`, 'g')

// A line of text as it is kept: plain words with no link in it, single blanks, at most
// `longest` characters, or nothing.
export function plainLine(value: unknown, longest: number): string | null {
  if (typeof value !== 'string') return null
  const plain = Array.from(value).slice(0, LONGEST).join('')
    .replace(UNPRINTABLE, ' ')
    .replace(SEPARATORS, ' ')
    .replace(LINK, ' ')
    .replace(BARE_LINK, ' ')
    .replace(ADDRESS, ' ')
    .replace(/:\/\//g, ' ') // whatever is left of a link the pattern did not take whole
    .replace(/\s+/g, ' ')
    .trim()
  const cut = Array.from(plain).slice(0, longest).join('').trim()
  return cut === '' ? null : cut
}
