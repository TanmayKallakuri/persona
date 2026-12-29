/** Connecting Google. The app opens the backend's start address in the system browser,
 * Google's own sign-in runs there, and the browser comes back to the app with a link code.
 * The app hands the code to the backend as the signed-in user, and only then is the account
 * connected. The app never sees the Google password and never holds a Google token. */

import { RETURN_TO, type Door } from './door';

export type GoogleOutcome = 'connected' | 'cancelled' | 'failed';

/** What opens the system browser for a sign-in and gives back where it ended. */
export type AuthBrowser = (url: string, returnTo: string) => Promise<{ type: string; url?: string }>;

const CODE = /^[0-9a-f]{64}$/;

/** What the browser came back with: how the sign-in ended at the backend, and the link
 * code when it went well. Anything that is not the app's own return address is a failure.
 * `name`: the word the backend puts before how it ended (`?google=ok`). */
export function readReturn(url: string | undefined, returnTo: string, name = 'google'): { outcome: 'ok' | 'cancelled' | 'failed'; code: string | null } {
  const failed = { outcome: 'failed' as const, code: null };
  if (typeof url !== 'string' || !url.startsWith(`${returnTo}?`)) return failed;
  const query = url.slice(returnTo.length + 1).split('#')[0];
  const values = new Map<string, string>();
  for (const pair of query.split('&')) {
    const at = pair.indexOf('=');
    if (at > 0) values.set(pair.slice(0, at), pair.slice(at + 1));
  }
  const outcome = values.get(name);
  if (outcome === 'cancelled') return { outcome: 'cancelled', code: null };
  const code = values.get('code') ?? '';
  if (outcome !== 'ok' || !CODE.test(code)) return failed;
  return { outcome: 'ok', code };
}

/** One Google sign-in, from the tap to the end. `backend` is the backend's address from
 * the build's config. Errors of the door pass through as they are. */
export async function connectGoogle(door: Door, browser: AuthBrowser, backend: string, returnTo: string): Promise<GoogleOutcome> {
  if (!RETURN_TO.test(returnTo)) return 'failed';
  const state = await door.googleBegin(returnTo);
  const ended = await browser(`${backend}/functions/v1/google/start?state=${state}`, returnTo);
  // The user closed the browser, or the phone did.
  if (ended.type !== 'success') return 'cancelled';
  const back = readReturn(ended.url, returnTo);
  if (back.outcome === 'cancelled') return 'cancelled';
  if (back.outcome !== 'ok' || back.code === null) return 'failed';
  return (await door.googleFinish(back.code)) ? 'connected' : 'failed';
}
