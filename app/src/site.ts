/** Signing in to a site yourself. For a real site the backend opens the site's own sign-in
 * page in its browser and hands the app an address at which that page can be used for a few
 * minutes. The app opens it in the system browser and the user signs in there the way they
 * always do. Closing the page says nothing to the backend: it goes on waiting, so the user
 * can fetch a code and open the page again where they left it. They say themselves that they
 * are signed in (Home). The app never sees what is typed there, and the address is opened
 * and never kept. */

import { DoorError, type Door, type State } from './door';

/** What opens a page in the system browser and ends when the user closes it. */
export type PageBrowser = (url: string) => Promise<unknown>;

/** The page, from its opening until the user closes it. Gives the state the backend tells
 * then. A page that no longer waits is a `signin_page_gone`. Errors of the door pass
 * through as they are. */
export async function signInOnSite(door: Door, browser: PageBrowser, site: string): Promise<State> {
  const url = await door.signinView(site);
  if (url === null) throw new DoorError('signin_page_gone');
  await browser(url);
  return door.state();
}
