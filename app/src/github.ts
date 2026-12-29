/** Connecting GitHub. The app opens the backend's start address in the system browser,
 * GitHub's own sign-in runs there, and the browser comes back to the app with a link code.
 * The app hands the code to the backend as the signed-in user, and only then is the account
 * connected. The app never sees the GitHub password and never holds a GitHub token. */

import { DoorError, GITHUB_RETURN_TO, type Door, type State } from './door';
import { readReturn, type AuthBrowser } from './google';

/** One GitHub sign-in, from the tap to the end. Gives the state the backend tells then: the
 * account is in it when the sign-in went well. A user who closed the browser, or said no at
 * GitHub, gets the state as it was. A sign-in that did not go through is a `github_failed`.
 * Errors of the door pass through as they are. */
export async function connectGithub(door: Door, browser: AuthBrowser, backend: string, returnTo: string): Promise<State> {
  if (!GITHUB_RETURN_TO.test(returnTo)) throw new DoorError('github_failed');
  const state = await door.githubBegin(returnTo);
  const ended = await browser(`${backend}/functions/v1/github/start?state=${state}`, returnTo);
  if (ended.type === 'success') {
    const back = readReturn(ended.url, returnTo, 'github');
    if (back.outcome === 'failed') throw new DoorError('github_failed');
    if (back.code !== null && !(await door.githubFinish(back.code))) throw new DoorError('github_failed');
  }
  return door.state();
}
