/** What the app says. Plain sentences, and never a backend message. */

import type { DoorCode, Dream, Site } from './door';

const SITE_NAMES: Record<string, string> = {
  amazon: 'Amazon',
  ebay: 'eBay',
  walmart: 'Walmart',
  bestbuy: 'Best Buy',
  amc: 'AMC',
  fandango: 'Fandango',
  practicesoftwaretesting: 'Practice store',
};

export function siteName(key: string): string {
  return SITE_NAMES[key] ?? key.charAt(0).toUpperCase() + key.slice(1);
}

export function statusLine(site: Site): string {
  if (site.paused) return 'Paused. Something went wrong on this site, so we stopped.';
  switch (site.status) {
    case 'signed_in':
      return 'Signed in';
    case 'new':
      return 'Connected. Waiting for your sign-in.';
    case 'needs_sign_in':
      return 'Needs you to sign in again';
    case 'not_connected':
      return 'Not connected';
    default:
      return 'Status not known. Update the app.';
  }
}

export function errorLine(code: DoorCode): string {
  switch (code) {
    case 'sign_in_first':
      // The app says so by itself when the phone's session is really gone.
      return 'We could not confirm your account. Try again.';
    case 'not_approved':
      return 'This site is not available yet.';
    case 'site_stopped':
      return 'This site is paused.';
    case 'one_dream_a_day':
      return 'One dream a day. Try again tomorrow.';
    case 'no_site_signed_in':
      return 'Sign in to a site first.';
    case 'offline':
      return 'No connection. Check the internet and try again.';
    default:
      return 'That did not work. Try again.';
  }
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

/** A moment in the phone's own time zone: "12 Dec, 9:05 pm". Empty when it is not known. */
export function when(iso: string | null): string {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const hour = d.getHours() % 12 === 0 ? 12 : d.getHours() % 12;
  const minutes = String(d.getMinutes()).padStart(2, '0');
  return `${d.getDate()} ${MONTHS[d.getMonth()]}, ${hour}:${minutes} ${d.getHours() < 12 ? 'am' : 'pm'}`;
}

function sitesRead(dream: Dream): string {
  return `${dream.sitesRead} of ${dream.sites} ${dream.sites === 1 ? 'site' : 'sites'} read`;
}

export function dreamLines(dream: Dream | null): { title: string; detail: string } {
  if (!dream) {
    return {
      title: 'No dream yet',
      detail: 'Persona learns from your accounts while you are away. A dream takes about a day.',
    };
  }
  const started = when(dream.startedAt);
  if (dream.status === 'open') {
    return {
      title: 'Dreaming',
      detail:
        `${started ? `Started ${started}. ` : ''}${sitesRead(dream)} so far. ` +
        'This takes about a day. You can close the app.',
    };
  }
  const finished = when(dream.finishedAt);
  if (dream.status === 'finished') {
    return { title: 'Last dream finished', detail: `${finished ? `${finished}. ` : ''}${sitesRead(dream)}.` };
  }
  if (dream.status === 'stopped') {
    return { title: 'Last dream stopped early', detail: `${finished ? `${finished}. ` : ''}${sitesRead(dream)}.` };
  }
  return { title: 'Dream status not known', detail: 'Update the app.' };
}

// "About a day" is the app's own estimate. The backend sets no end for a dream.
const DREAM_MS = 24 * 60 * 60 * 1000;

/** How long an open dream still has, counted as a day from its start. */
export function dreamEnds(dream: Dream, now: number): string {
  const started = dream.startedAt ? new Date(dream.startedAt).getTime() : NaN;
  if (Number.isNaN(started)) return 'This takes about a day.';
  const left = Math.min(started + DREAM_MS - now, DREAM_MS);
  if (left <= 0) return 'Taking longer than a day. Still dreaming.';
  const minutes = Math.ceil(left / 60_000);
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  const span = hours === 0 ? `${rest} min` : rest === 0 ? `${hours} h` : `${hours} h ${rest} min`;
  return `Ends in about ${span}`;
}

/** What an open dream has read so far. */
export function dreamProgress(dream: Dream): string {
  return `${sitesRead(dream)} so far. You can close the app.`;
}

/** Whether a dream may be started from what the app can see. The backend decides. */
export function canStartDream(sites: Site[], dream: Dream | null): boolean {
  if (dream?.status === 'open') return false;
  return sites.some((site) => site.status === 'signed_in' && !site.paused);
}
