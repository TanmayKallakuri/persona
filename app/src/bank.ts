/** Connecting a bank. The app opens the backend's start address in the system browser, the
 * backend sends the browser on to a page Plaid makes, and the user picks the bank and signs
 * in there. The app never sees a bank password and never holds a token of Plaid's. When the
 * user closes the browser, the app asks the backend what it knows now. */

import type { Door, State } from './door';
import type { AuthBrowser } from './google';

/** Plaid tells the backend a few seconds after its page is finished: the app looks this
 * often, this many times (half a minute in all). */
export const LOOKS = 10;
export const WAIT_MS = 3000;

const pause = (ms: number) => new Promise<void>((done) => setTimeout(done, ms));

/** One try, from the tap to the closed browser. Gives the state the backend tells then:
 * the bank is in it once Plaid has told the backend. A user who closed the page without
 * connecting gets the state as it was. Errors of the door pass through as they are. */
export async function connectBank(door: Door, browser: AuthBrowser, backend: string, returnTo: string, wait: (ms: number) => Promise<void> = pause): Promise<State> {
  const state = await door.bankBegin();
  await browser(`${backend}/functions/v1/plaid/start?state=${state}`, returnTo);
  let seen = await door.state();
  for (let look = 1; look < LOOKS && seen.bank.status !== 'connected'; look++) {
    await wait(WAIT_MS);
    seen = await door.state();
  }
  return seen;
}
