/** What the app says. Plain sentences, and never a backend message. */

import type { Bank, DoorCode, Dream, Google, Site } from './door';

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
  if (site.paused) return 'Paused. Persona hit a problem on this site and stopped reading it.';
  switch (site.status) {
    case 'signed_in':
      return 'Signed in';
    case 'new':
      return 'Signing you in. This can take a few minutes.';
    case 'signin_retry':
      return 'The sign-in did not finish. You can try again.';
    case 'signin_failed':
      return 'Persona could not sign in to this site.';
    case 'needs_sign_in':
      return 'Persona was signed out of this site.';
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
      return 'Persona could not confirm your account. Try again.';
    case 'not_approved':
      return 'This site is not available yet.';
    case 'site_stopped':
      return 'This site is paused.';
    case 'one_dream_a_day':
      return 'One dream a day. The next can start 24 hours after the last one began.';
    case 'dream_needs_google':
      return DREAM_NEEDS;
    case 'google_failed':
      return 'Google did not connect. Try again.';
    case 'bank_failed':
      return 'The bank did not connect. Try again.';
    case 'no_dream_yet':
      return 'The chat opens when your first dream starts.';
    case 'chat_cap_reached':
      return 'That is all the chat can do today. It opens again tomorrow.';
    case 'chat_failed':
      return 'Persona could not answer just now. Try again.';
    case 'offline':
      return 'No connection. Check the internet and try again.';
    default:
      return 'That did not work. Try again.';
  }
}

/** What the app says about the user's Google account. */
export function googleLine(google: Google): string {
  switch (google.status) {
    case 'connected':
      return `${google.email ? `Connected as ${google.email}` : 'Connected'}.`;
    case 'needs_sign_in':
      return 'Google no longer accepts Persona\u2019s access. Connect again.';
    case 'not_connected':
      return 'Not connected. Google will ask to let Persona read your calendar and your mail.';
    default:
      return 'Status not known. Update the app.';
  }
}

/** What the app says about the user's bank. */
export function bankLine(bank: Bank): string {
  switch (bank.status) {
    case 'connected':
      return bank.name ? `Connected to ${bank.name}.` : 'Connected.';
    case 'not_connected':
      return 'Not connected. You pick your bank and sign in on a page made by Plaid. Persona reads what you bought and never sees your password.';
    default:
      return 'Status not known. Update the app.';
  }
}

/** What the bank's button says, or null when there is nothing to ask for. */
export function bankLabel(bank: Bank): string | null {
  return bank.status === 'not_connected' ? 'Connect a bank' : null;
}

/** What the button says, or null when there is nothing to ask for. */
export function googleLabel(google: Google): string | null {
  if (google.status === 'not_connected') return 'Connect Google';
  if (google.status === 'needs_sign_in') return 'Connect Google again';
  return null;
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

/** Said when nothing a dream could read is connected. */
export const DREAM_NEEDS = 'Dreaming needs your Google account. Connect Google first.';

function sitesRead(dream: Dream): string {
  return `${dream.sitesRead} of ${dream.sites} ${dream.sites === 1 ? 'site' : 'sites'} read`;
}

export function dreamLines(dream: Dream | null): { title: string; detail: string } {
  if (!dream) {
    return {
      title: 'No dream yet',
      detail: 'In a dream, Persona reads your sites to learn how you do things. It takes about a day.',
    };
  }
  if (dream.status === 'open') return { title: 'Dreaming', detail: dreamProgress(dream) };
  const finished = when(dream.finishedAt);
  // A dream with no site read the person's accounts: there is no count of sites to give.
  const detail = [finished, dream.sites === 0 ? '' : sitesRead(dream)].filter((part) => part).map((part) => `${part}.`).join(' ');
  if (dream.status === 'finished') return { title: 'Last dream finished', detail };
  if (dream.status === 'stopped') return { title: 'Last dream stopped early', detail };
  return { title: 'Dream status not known', detail: 'Update the app.' };
}

export type Welcome = { title: string; read: string; next: string[]; note: string };

/** The greeting a finished dream earns: who, what was read, and what there is to do now.
 * Everything in it is true today. Nothing is promised, and nothing of what was read is
 * shown. Null: there is nothing to greet for. */
/** `testing`: a test account, which is not held to one dream a day. */
export function welcomeLines(name: string | null, dream: Dream | null, testing = false): Welcome | null {
  if (dream?.status !== 'finished' || dream.sitesRead === 0) return null;
  // The first word that is not a title such as "Dr.".
  const words = (name ?? '').trim().split(/\s+/).filter((word) => word.length > 0);
  const first = words.find((word) => !word.endsWith('.')) ?? words[0];
  const sites = `${dream.sitesRead} ${dream.sitesRead === 1 ? 'site' : 'sites'}`;
  const kept =
    dream.itemsKept === 0
      ? ''
      : ` and kept ${dream.itemsKept} ${dream.itemsKept === 1 ? 'thing' : 'things'} from ${dream.sitesRead === 1 ? 'it' : 'them'}`;
  return {
    title: first ? `Welcome, ${first}` : 'Welcome',
    read: `Persona finished a dream. It read ${sites}${kept}.`,
    // A dream reads the same sites again and keeps only what it has not kept before.
    next: [
      testing
        ? 'Start another dream when you like. It keeps what is new.'
        : 'Start another dream 24 hours after the last one began. It keeps what is new.',
      'Connect more sites as they are added.',
    ],
    note: 'Persona does not act for you yet.',
  };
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

/** The same sentence for a screen reader, with "h" and "min" as the words they stand for. */
export function dreamEndsSpoken(dream: Dream, now: number): string {
  return dreamEnds(dream, now)
    .replace(/(\d+) h\b/, (_, hours: string) => `${hours} ${hours === '1' ? 'hour' : 'hours'}`)
    .replace(/(\d+) min\b/, (_, minutes: string) => `${minutes} ${minutes === '1' ? 'minute' : 'minutes'}`);
}

/** What an open dream has read so far. */
export function dreamProgress(dream: Dream): string {
  if (dream.sites === 0) return 'Reading your accounts. You can close the app.';
  return `${sitesRead(dream)}. You can close the app.`;
}

/** Whether a dream may be started from what the app can see. The backend decides. */
/** Whether the app may ask for a sign-in to this site, and what the button says. Null:
 * there is nothing to ask for. */
export function connectLabel(site: Site): string | null {
  if (site.paused) return null;
  if (site.status === 'not_connected') return `Connect ${siteName(site.site)}`;
  if (site.status === 'signin_retry') return `Try ${siteName(site.site)} again`;
  // Persona was signed out: only the user asking starts a new sign-in.
  if (site.status === 'needs_sign_in') return `Sign in to ${siteName(site.site)} again`;
  return null;
}

/** The few words a button shows at the end of a row that already names the thing: the
 * row says "Google", the button says "Connect". A screen reader still hears the whole label. */
export function briefLabel(label: string): string {
  const again = label.endsWith(' again');
  if (label.startsWith('Connect ')) return again ? 'Connect again' : 'Connect';
  if (label.startsWith('Sign in ')) return again ? 'Sign in again' : 'Sign in';
  if (label.startsWith('Try ')) return 'Try again';
  return label;
}

/** A sign-in is on its way for one of the sites, so the state is worth another look soon. */
export function signingIn(sites: Site[]): boolean {
  return sites.some((site) => site.status === 'new' && !site.paused);
}

/** A dream needs Google connected (a founder's word of 18 December 2026). A bank or a
 * signed-in site alone starts none. One dream at a time. */
export function canStartDream(dream: Dream | null, google: boolean): boolean {
  return google && dream?.status !== 'open';
}

/** The chat's first line, before the person has said anything. */
export const CHAT_GREETING = "While I'm learning about you, let's talk. Ask me anything.";
export const CHAT_LOCKED = 'The chat opens when your first dream starts.';
export const CHAT_NOTED = 'Kept a note from this.';

/** The models a person may pick for the chat, the first one unless they pick. The choice
 * changes the chat only: a dream uses its own. */
export const CHAT_MODELS: readonly { id: string; name: string }[] = [
  { id: 'deepseek-v4-1-flash', name: 'DeepSeek' },
  { id: 'kimi-k3-1-pro', name: 'Kimi' },
  { id: 'glm-5-3', name: 'GLM' },
];
