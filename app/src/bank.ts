/** Connecting a bank. The app opens the backend's start address in the system browser, the
 * backend sends the browser on to a page Plaid makes, and the user picks the bank and signs
 * in there. When the page ends the browser comes back to the app with a link code. The app
 * hands the code to the backend as the signed-in user, and only then is the bank connected.
 * The app never sees a bank password and never holds a token of Plaid's. */

import { BANK_RETURN_TO, DoorError, type Door, type State } from './door';
import type { AuthBrowser } from './google';

const CODE = /^[0-9a-f]{64}$/;

/** What the browser came back with: how the try ended at the backend, and the link code
 * when it went well. Anything that is not the app's own return address is a failure. */
export function readReturn(url: string | undefined, returnTo: string): { outcome: 'ok' | 'cancelled' | 'failed'; code: string | null } {
  const failed = { outcome: 'failed' as const, code: null };
  if (typeof url !== 'string' || !url.startsWith(`${returnTo}?`)) return failed;
  const query = url.slice(returnTo.length + 1).split('#')[0];
  const values = new Map<string, string>();
  for (const pair of query.split('&')) {
    const at = pair.indexOf('=');
    if (at > 0) values.set(pair.slice(0, at), pair.slice(at + 1));
  }
  const outcome = values.get('bank');
  if (outcome === 'cancelled') return { outcome: 'cancelled', code: null };
  const code = values.get('code') ?? '';
  if (outcome !== 'ok' || !CODE.test(code)) return failed;
  return { outcome: 'ok', code };
}

/** One try, from the tap to the end. Gives the state the backend tells then: the bank is
 * in it when the try went well. A user who closed the browser, or left Plaid's page
 * without connecting, gets the state as it was. A try that did not go through is a
 * `bank_failed`. Errors of the door pass through as they are. */
export async function connectBank(door: Door, browser: AuthBrowser, backend: string, returnTo: string): Promise<State> {
  if (!BANK_RETURN_TO.test(returnTo)) throw new DoorError('bank_failed');
  const state = await door.bankBegin(returnTo);
  const ended = await browser(`${backend}/functions/v1/plaid/start?state=${state}`, returnTo);
  if (ended.type === 'success') {
    const back = readReturn(ended.url, returnTo);
    if (back.outcome === 'failed') throw new DoorError('bank_failed');
    if (back.code !== null && !(await door.bankFinish(back.code))) throw new DoorError('bank_failed');
  }
  return door.state();
}
