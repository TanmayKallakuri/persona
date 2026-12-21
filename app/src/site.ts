/** Signing in to a site yourself. For a real site the backend opens the site's own sign-in
 * page in its browser and hands the app an address at which that page can be used for a few
 * minutes. The app opens it in the system browser, the user signs in there the way they
 * always do, and when they close the page the app tells the backend. The backend then looks
 * whether the site shows them signed in. The app never sees what is typed there, and the
 * address is opened and never kept. */

import { DoorError, type Door, type State } from './door';

/** What opens a page in the system browser and ends when the user closes it. */
export type PageBrowser = (url: string) => Promise<unknown>;

/** One sign-in by the user, from the tap to the closed page. Gives the state the backend
 * tells then. A page that no longer waits is a `signin_page_gone`. Errors of the door pass
 * through as they are. */
export async function signInOnSite(door: Door, browser: PageBrowser, site: string): Promise<State> {
  const url = await door.signinView(site);
  if (url === null) throw new DoorError('signin_page_gone');
  await browser(url);
  // Whatever happened on the page, the backend is told that the user is back: it is the
  // site that says whether they are signed in.
  await door.signinDone(site);
  return door.state();
}
