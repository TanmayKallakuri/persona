// Persona's chat door, as plain functions with everything from outside handed in, so that
// core_test.ts can run them.
//
// One door:
//   POST /chat  {message, history, model}   the app, with the signed-in user's own token.
//   POST /chat  {sites}                     the same: the names of the sites in the user's
//                                           password file, to be sorted by the model (step
//                                           CI). Domains and nothing else of the file. Told
//                                           back are those worth a sign-in. They are stored
//                                           nowhere and logged nowhere, and it takes a
//                                           connected Google account in place of a dream.
//
// What it does, in order:
//   1. The token is asked of Supabase Auth. No user, no chat.
//   2. The user may chat once a dream of theirs has started (chat_begin).
//   3. What Persona holds on the user is read (chat_context): how far the dream is, as
//      times and counts, and the user's traits. The app cannot hand this in: only what
//      the database gives for the user Auth named is passed on.
//   4. The message and that go to the pipeline's host with the shared INGEST_TOKEN. The
//      model is called there, where the private provider's client and the spend guard are.
//   5. The answer goes back to the app. The notes the model chose are stored
//      (chat_notes_put) and the app is told how many, never their words.
//
// Nothing of a message, an answer, a note or a trait is logged or put in an error. The
// conversation is not stored: the app sends it with each message. What Persona holds is
// never sent to the app, only to the model.

export type RpcResult = { data: unknown; error: { message: string } | null }
export type Deps = {
  env: (name: string) => string | undefined
  rpc: (fn: string, args: Record<string, unknown>) => Promise<RpcResult>
  // The id of the user a token belongs to, as Supabase Auth says, or null.
  userOf: (token: string) => Promise<string | null>
  fetch: (input: string, init?: RequestInit) => Promise<Response>
  // One line for the function's log.
  log: (line: string) => void
}

export const MAX_BODY = 400_000
export const MAX_MESSAGE = 4000
export const MAX_HISTORY = 60
// What Persona holds on a user, as it is passed on. Longer than this and it is left out.
export const MAX_CONTEXT = 20_000
export const MAX_SITES = 150
const DOMAIN = /^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}$/
const USER_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/
const MODEL = /^[a-z0-9][a-z0-9._-]{0,79}$/
// The pipeline's host is one of Modal's own addresses and no other. Modal puts a region
// between the name and its domain for some workspaces: name.us-east.modal.run.
const HOST = /^https:\/\/[a-z0-9-]+--[a-z0-9-]+(\.[a-z0-9-]+)?\.modal\.run$/

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' },
  })
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

/** The request as it is passed on, or null when it is not one. */
export function requestOf(value: unknown): Record<string, unknown> | null {
  if (!isObject(value)) return null
  const { message, history, model } = value
  if (typeof message !== 'string' || message.trim().length < 1 || message.length > MAX_MESSAGE) return null
  const turns = history === undefined ? [] : history
  if (!Array.isArray(turns) || turns.length > MAX_HISTORY) return null
  for (const turn of turns) {
    if (!isObject(turn) || (turn.role !== 'user' && turn.role !== 'assistant')) return null
    if (typeof turn.text !== 'string' || turn.text.length < 1 || turn.text.length > 2 * MAX_MESSAGE) return null
  }
  if (model !== undefined && model !== null && (typeof model !== 'string' || !MODEL.test(model))) return null
  const passed: Record<string, unknown> = {
    message,
    history: turns.map((turn) => ({ role: turn.role, text: turn.text })),
  }
  if (typeof model === 'string') passed.model = model
  return passed
}

/** The sites to sort, or null when this is no such request: 1 to 150 domains, each once. */
export function sitesOf(value: unknown): string[] | null {
  if (!isObject(value) || !Array.isArray(value.sites)) return null
  const sites = value.sites
  if (sites.length < 1 || sites.length > MAX_SITES || new Set(sites).size !== sites.length) return null
  return sites.every((site) => typeof site === 'string' && site.length <= 60 && DOMAIN.test(site)) ? sites : null
}

/** The notes of an answer that may be stored: three at most, each a line with a mark. */
function notesOf(value: unknown): { text: string; sensitive: boolean }[] {
  if (!Array.isArray(value)) return []
  const notes = []
  for (const note of value.slice(0, 3)) {
    if (!isObject(note) || typeof note.text !== 'string' || typeof note.sensitive !== 'boolean') continue
    // deno-lint-ignore no-control-regex
    if (note.text.length < 1 || note.text.length > 200 || /[\x00-\x1f\x7f]/.test(note.text)) continue
    notes.push({ text: note.text, sensitive: note.sensitive })
  }
  return notes
}

/** Have the sites sorted. The app is told those the model put in one of the two groups that
 * may be used, and only names it sent. Of the rest it is told nothing. */
async function sorted(sites: string[], user: string, post: () => Promise<Response>, deps: Deps): Promise<Response> {
  const allowed = await deps.rpc('own_logins_are_for', { p_user_id: user })
  if (allowed.error) return json(502, { error: 'chat_failed' })
  if (allowed.data !== true) return json(409, { error: 'google_not_connected' })
  let status = 0
  let body: unknown = null
  try {
    const answered = await post()
    status = answered.status
    body = await answered.json()
  } catch (_error) {
    body = null
  }
  if (status === 429) return json(429, { error: 'chat_cap_reached' })
  if (status !== 200 || !isObject(body) || !Array.isArray(body.read) || !Array.isArray(body.other)) {
    deps.log(`chat: the host sorted no sites and answered ${status}`)
    return json(502, { error: 'chat_failed' })
  }
  const { read, other } = body
  return json(200, {
    read: read.filter((site) => sites.includes(site)),
    other: other.filter((site) => sites.includes(site) && !read.includes(site)),
  })
}

export async function handle(req: Request, deps: Deps): Promise<Response> {
  if (req.method !== 'POST') return json(405, { error: 'POST only' })
  const sent = req.headers.get('Authorization') ?? ''
  const token = sent.startsWith('Bearer ') ? sent.slice(7).trim() : ''
  if (!token || token.length > 5000) return json(401, { error: 'sign in first' })

  const raw = await req.text()
  if (raw.length > MAX_BODY) return json(413, { error: 'too long' })

  const user = await deps.userOf(token)
  if (!user || !USER_ID.test(user)) return json(401, { error: 'sign in first' })

  let given: unknown
  try {
    given = JSON.parse(raw)
  } catch (_error) {
    given = null
  }
  const sites = sitesOf(given)
  const request = sites === null ? requestOf(given) : { sites }
  if (request === null) return json(400, { error: 'not a chat request' })

  const address = deps.env('CHAT_URL') ?? ''
  const shared = deps.env('INGEST_TOKEN') ?? ''
  if (!HOST.test(address) || !shared) {
    deps.log('chat: the function is not set up')
    return json(503, { error: 'chat_not_set_up' })
  }

  const post = () =>
    deps.fetch(address, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${shared}` },
      body: JSON.stringify(request),
    })
  if (sites !== null) return await sorted(sites, user, post, deps)

  const allowed = await deps.rpc('chat_begin', { p_user_id: user })
  if (allowed.error) return json(502, { error: 'chat_failed' })
  if (allowed.data !== true) return json(409, { error: 'no_dream_yet' })

  // An answer can be given without it: a read that fails is one log line and the chat goes on.
  const known = await deps.rpc('chat_context', { p_user_id: user })
  if (known.error || !isObject(known.data)) deps.log('chat: what is held on the user was not read')
  else if (JSON.stringify(known.data).length > MAX_CONTEXT) deps.log('chat: what is held on the user is too long')
  else request.context = known.data

  let answered: Response
  try {
    answered = await post()
  } catch (_error) {
    deps.log('chat: the host did not answer')
    return json(502, { error: 'chat_failed' })
  }
  if (answered.status === 429) return json(429, { error: 'chat_cap_reached' })
  let body: unknown = null
  try {
    body = await answered.json()
  } catch (_error) {
    body = null
  }
  if (answered.status !== 200 || !isObject(body) || typeof body.reply !== 'string' || !body.reply) {
    deps.log(`chat: the host answered ${answered.status}`)
    return json(502, { error: 'chat_failed' })
  }
  const model = typeof body.model === 'string' && MODEL.test(body.model) ? body.model : 'unknown'

  // The answer stands whether or not its notes could be stored.
  let noted = 0
  const notes = notesOf(body.notes)
  if (notes.length > 0) {
    const stored = await deps.rpc('chat_notes_put', { p_user_id: user, p_model: model, p_notes: notes })
    if (stored.error) deps.log('chat: the notes were not stored')
    else if (typeof stored.data === 'number') noted = stored.data
  }
  return json(200, { reply: body.reply, model, noted })
}
