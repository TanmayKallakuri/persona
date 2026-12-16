// Persona's code door, as one plain function with the database call handed in, so that
// core_test.ts can run it.
//
// POST /code, with the user's forwarding token as a bearer header and a JSON body with
// one field, {"text": "<the message>"}. JSON because the phone's "Get Contents of URL"
// action sends JSON, a form or a file and no plain text. Only `text` is read: a sender
// or anything else in the body is dropped here, so a sender's short code can never be
// taken for the code. The database function signin_code_put looks the user up by the
// token's hash, takes the code out of the text and keeps only the code.
//
// A POST is answered 204 whatever it carried: a wrong token, a body that is no such JSON,
// a text with no code, a body that is too long and a database that refused all look the
// same from outside. Nothing of the body, the token or the code is logged.

export const MAX_TEXT = 2000 // characters of the message that are passed on
const MAX_BODY = 8000 // a longer body is not read as JSON and nothing is passed on
const MIN_TOKEN = 32
const MAX_TOKEN = 200

export type Put = (token: string, text: string) => Promise<void>

export async function handle(req: Request, put: Put, log: (line: string) => void): Promise<Response> {
  if (req.method !== 'POST') return new Response(null, { status: 405 })
  const header = req.headers.get('authorization') ?? ''
  const token = header.toLowerCase().startsWith('bearer ') ? header.slice(7).trim() : ''
  try {
    const body = await req.text()
    if (token.length >= MIN_TOKEN && token.length <= MAX_TOKEN && body.length <= MAX_BODY) {
      const text = JSON.parse(body)?.text
      if (typeof text === 'string' && text) await put(token, text.slice(0, MAX_TEXT))
    }
  } catch {
    log('code: the message was not passed on') // a fixed line, nothing from the request
  }
  return new Response(null, { status: 204 })
}
