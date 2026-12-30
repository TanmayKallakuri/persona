// Persona dream endpoint: the orchestrator's only way to open a dream, start and finish
// its jobs, and read its state back.
//
// Same caller and same token as ingest: the orchestrator (never the model) sends the
// shared INGEST_TOKEN in the x-ingest-token header. Platform JWT checking is off for this
// function because it does its own check below. The database secret key never leaves
// this function.
//
// The rules live in the database functions (dream_open, job_start, job_finish,
// dream_finish, dream_state, connection_open, connection_signin_started, connection_signin,
// connection_account_name, signin_code_want, signin_code_take, signin_code_close,
// signin_view_put, signin_view_done, signin_view_close, signin_login_take, saved_sites_sort,
// connection_pages_put, pickup_claim, dream_read_start, dream_read_wanted, dream_read_end,
// mail_reads_known, mail_reads_add). This file only checks the token and passes the call on.

import { createClient } from 'npm:@supabase/supabase-js@2'

function reply(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

// Compares hashes byte by byte so response timing does not reveal the token.
async function sameToken(given: string, expected: string): Promise<boolean> {
  const encoder = new TextEncoder()
  const [a, b] = await Promise.all([
    crypto.subtle.digest('SHA-256', encoder.encode(given)),
    crypto.subtle.digest('SHA-256', encoder.encode(expected)),
  ])
  const x = new Uint8Array(a)
  const y = new Uint8Array(b)
  let difference = 0
  for (let i = 0; i < x.length; i++) difference |= x[i] ^ y[i]
  return difference === 0
}

function databaseSecretKey(): string {
  const named = Deno.env.get('SUPABASE_SECRET_KEYS')
  if (named) {
    const keys = JSON.parse(named)
    if (typeof keys.default === 'string') return keys.default
  }
  // No fallback to the legacy service_role key: Supabase ends the legacy keys with 2026.
  throw new Error('no database secret key named default is available to this function')
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

Deno.serve(async (req: Request) => {
  if (req.method !== 'POST') return reply(405, { error: 'POST only' })

  const expected = Deno.env.get('INGEST_TOKEN')
  if (!expected) return reply(503, { error: 'INGEST_TOKEN is not set for this function' })

  const given = req.headers.get('x-ingest-token') ?? ''
  if (!(await sameToken(given, expected))) return reply(401, { error: 'invalid token' })

  let body: unknown
  try {
    body = await req.json()
  } catch {
    return reply(400, { error: 'body must be JSON' })
  }
  if (!isObject(body)) return reply(400, { error: 'body must be a JSON object' })

  const sent = body
  const value = (name: string): unknown => (sent[name] === undefined ? null : sent[name])

  let fn: string
  let args: Record<string, unknown>
  switch (sent.op) {
    case 'open':
      fn = 'dream_open'
      args = {
        p_dream_id: value('dream_id'),
        p_user_id: value('user_id'),
        p_sites: value('sites'),
        p_max_jobs: value('max_jobs'),
      }
      break
    case 'start_job':
      fn = 'job_start'
      args = {
        p_dream_id: value('dream_id'),
        p_role: value('role'),
        p_site: value('site'),
        p_chosen_by: value('chosen_by'),
        p_fallback: value('fallback') === true,
      }
      break
    case 'finish_job':
      fn = 'job_finish'
      args = {
        p_job_id: value('job_id'),
        p_state: value('state'),
        p_reason_code: value('reason_code'),
        p_counts: value('counts'),
        p_trace_steps: value('trace_steps'),
        p_danger: value('danger'),
        p_site_record: value('site_record'),
        p_events: value('events'),
      }
      break
    case 'finish':
      fn = 'dream_finish'
      args = { p_dream_id: value('dream_id'), p_status: value('status') }
      break
    case 'state':
      fn = 'dream_state'
      args = { p_dream_id: value('dream_id') }
      break
    case 'clear_stop':
      // Only a person clears a stop. The pipeline's own code never sends this.
      fn = 'site_stop_clear'
      args = {
        p_user_id: value('user_id'),
        p_site: value('site'),
        p_cleared_by: value('cleared_by'),
      }
      break
    case 'connection_open':
      fn = 'connection_open'
      args = { p_user_id: value('user_id'), p_site: value('site') }
      break
    case 'connection_signin_started':
      // Sent by the welcome only, before it types anything. Refused while the site is
      // stopped or another welcome is at work on the connection. A pickup's welcome names
      // the claim it was handed, and is refused when that is no longer the current one.
      fn = 'connection_signin_started'
      args = { p_connection_id: value('connection_id'), p_claim: value('claim') }
      break
    case 'connection_signin':
      // Sent by the welcome only, after its one sign-in pass.
      fn = 'connection_signin'
      args = {
        p_connection_id: value('connection_id'),
        p_run_id: value('run_id'),
        p_outcome: value('outcome'),
        p_trace_steps: value('trace_steps'),
      }
      break
    case 'connection_account_name':
      // Sent by the welcome only, after a sign-in the site confirmed: the name the site
      // shows for the account, read from the page. Never a value of the login.
      fn = 'connection_account_name'
      args = { p_connection_id: value('connection_id'), p_name: value('name') }
      break
    case 'signin_code_want':
      // Sent by the welcome only, when the site shows its one field for a code: the app
      // then asks the user for it. Once a sign-in.
      fn = 'signin_code_want'
      args = { p_connection_id: value('connection_id') }
      break
    case 'signin_code_take':
      // Sent by the welcome only, while it waits: the code the user typed into the app for
      // this sign-in, or null. It is handed out once and is in no log.
      fn = 'signin_code_take'
      args = { p_connection_id: value('connection_id') }
      break
    case 'signin_code_close':
      // Sent by the welcome only, when its code step has ended: nothing of a code is left.
      fn = 'signin_code_close'
      args = { p_connection_id: value('connection_id') }
      break
    case 'signin_view_put':
      // Sent by the welcome only, for a site the person signs in to themselves: the address
      // at which its browser can be used for a few minutes. The app hands it to that
      // person only. It is in no log.
      fn = 'signin_view_put'
      args = { p_connection_id: value('connection_id'), p_url: value('url') }
      break
    case 'signin_view_done':
      // Sent by the welcome only, while it waits: whether the person said they were done.
      fn = 'signin_view_done'
      args = { p_connection_id: value('connection_id') }
      break
    case 'signin_view_close':
      // Sent by the welcome only, when its wait has ended: the address is wiped.
      fn = 'signin_view_close'
      args = { p_connection_id: value('connection_id') }
      break
    case 'signin_login_take':
      // Sent by the welcome only, once its sign-in has started: the login of the person's
      // password file that is tied to it, or null. It is handed out once for each sign-in the
      // person asks for and is in no log.
      fn = 'signin_login_take'
      args = { p_connection_id: value('connection_id') }
      break
    case 'saved_sites_sort':
      // Sent by the pickup's sorting only: what the model made of the sites it was shown,
      // and the next ones of that user's password file to show it. Names of sites and nothing
      // of a login.
      fn = 'saved_sites_sort'
      args = {
        p_user_id: value('user_id'),
        p_shown: value('shown'),
        p_read: value('read'),
        p_other: value('other'),
      }
      break
    case 'connection_pages_put':
      // Sent by the welcome only, before it records a sign-in with a person's own login: the
      // pages of their history it found on the site, and the hosts those need.
      fn = 'connection_pages_put'
      args = { p_connection_id: value('connection_id'), p_pages: value('pages'), p_hosts: value('hosts') }
      break
    case 'kept_sessions_pending':
      // Sent by the runner: the Kernel profiles to delete for users who deleted everything.
      fn = 'kept_sessions_pending'
      args = { p_after: value('after') }
      break
    case 'kept_session_done':
      fn = 'kept_session_done'
      args = { p_id: value('id') }
      break
    case 'claim':
      // Sent by a pickup: one piece of work the app asked for, marked as taken. A sign-in
      // is handed out only for a site the pickup names.
      fn = 'pickup_claim'
      args = { p_signin_sites: value('signin_sites') }
      break
    case 'read_start':
      // Sent by a pickup before each read that follows a dream. The answer says whether
      // to run it: not once the person skipped the dream.
      fn = 'dream_read_start'
      args = { p_dream_id: value('dream_id'), p_name: value('name') }
      break
    case 'read_wanted':
      // Sent by a pickup while a read runs: whether it is still wanted.
      fn = 'dream_read_wanted'
      args = { p_dream_id: value('dream_id'), p_name: value('name') }
      break
    case 'read_end':
      fn = 'dream_read_end'
      args = { p_dream_id: value('dream_id'), p_name: value('name'), p_ok: value('ok') }
      break
    case 'mail_known':
      // Sent by the mail read before it opens a mail: the ids it has already dealt with.
      fn = 'mail_reads_known'
      args = { p_user_id: value('user_id'), p_maker: value('maker') }
      break
    case 'mail_read':
      // Sent by the mail read for the mails it has now dealt with: ids and nothing else.
      fn = 'mail_reads_add'
      args = { p_user_id: value('user_id'), p_maker: value('maker'), p_ids: value('ids') }
      break
    default:
      return reply(400, {
        error:
          'op must be one of open, start_job, finish_job, finish, state, clear_stop, ' +
          'connection_open, connection_signin_started, connection_signin, ' +
          'connection_account_name, signin_code_want, signin_code_take, signin_code_close, ' +
          'signin_view_put, signin_view_done, signin_view_close, ' +
          'signin_login_take, saved_sites_sort, connection_pages_put, kept_sessions_pending, ' +
          'kept_session_done, claim, read_start, read_wanted, read_end, mail_known, mail_read',
      })
  }

  const admin = createClient(Deno.env.get('SUPABASE_URL')!, databaseSecretKey(), {
    auth: { persistSession: false, autoRefreshToken: false },
  })

  // One database call, one transaction: if any part is refused, nothing is written.
  const { data, error } = await admin.rpc(fn, args)
  if (error) return reply(400, { error: error.message })
  if (data === null) return reply(404, { error: 'not found' })
  return reply(200, data)
})
