// Persona's code door, as one plain function with the database call handed in, so that
// core_test.ts can run it.
//
// POST /code, with the user's forwarding token as a bearer header and the text of the
// message as the body. The database function signin_code_put looks the user up by the
// token's hash, takes the code out of the text and keeps only the code.
//
// A POST is answered 204 whatever it carried: a wrong token, a text with no code, a body
// that is too long and a database that refused all look the same from outside. Nothing
// of the body, the token or the code is logged.

export const MAX_BODY = 2000 // characters of the message that are passed on
const MAX_TOKEN = 200

export type Put = (token: string, text: string) => Promise<void>

export async function handle(req: Request, put: Put, log: (line: string) => void): Promise<Response> {
  if (req.method !== 'POST') return new Response(null, { status: 405 })
  const header = req.headers.get('authorization') ?? ''
  const token = header.toLowerCase().startsWith('bearer ') ? header.slice(7).trim() : ''
  try {
    const text = (await req.text()).slice(0, MAX_BODY)
    if (token && token.length <= MAX_TOKEN && text) await put(token, text)
  } catch {
    log('code: the message was not passed on') // a fixed line, nothing from the request
  }
  return new Response(null, { status: 204 })
}
