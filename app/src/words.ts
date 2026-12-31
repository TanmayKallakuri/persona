/** What the app says. Plain sentences, and never a backend message. */

import type { Bank, DoorCode, Dream, DreamRead, Github, Google, ReadName, Site, Stored } from './door';

const SITE_NAMES: Record<string, string> = {
  amazon: 'Amazon',
  ebay: 'eBay',
  walmart: 'Walmart',
  bestbuy: 'Best Buy',
  amc: 'AMC',
  fandango: 'Fandango',
  primevideo: 'Prime Video',
  practicesoftwaretesting: 'Practice store',
};

/** A site out of the user's password file is its own domain, and is shown as it is. */
export function siteName(key: string): string {
  return SITE_NAMES[key] ?? (key.includes('.') ? key : key.charAt(0).toUpperCase() + key.slice(1));
}

/** What the card for the password file says, from the first tap to the end. */
export const IMPORT = {
  title: 'Import your passwords',
  detail:
    'Choose the password file (CSV) you exported from your browser or password manager. Persona stores its logins first, encrypted on its server. Then the AI picks the sites worth reading by their names. It never sees a username or a password.',
  needsGoogle: 'Connect Google first.',
  button: 'Choose password file',
  found: 'Sites to sign in to',
  whose: 'Which of these are yours?',
  whoseDetail: 'A password file can hold logins of other people too. Persona signs in by itself only with yours.',
  mine: 'These are mine',
  noneMine: 'None of these are mine',
  pickMine: 'Pick those of mine',
  byHand: 'Choose sites myself',
  changeMine: 'Change which are mine',
  notAPasswordFile: 'That is not a password file. Choose the CSV file your browser or password manager exported.',
  notRead: 'That file could not be read. Try again.',
  noneFound: 'That file has no login for a site Persona can use.',
  notStored: 'Your logins could not all be stored just now. Choose the file again: nothing is stored twice.',
  deleteFile: 'Now delete the exported file: anyone who opens it can read your passwords.',
  looking: 'This can take a few minutes. You can close the app.',
};

/** What is stored. `leftOut`: the rows of the file that were not, or null when no file was
 * read since the screen opened. */
export function storedLine(saved: number, leftOut: number | null): string {
  const line = `${many(saved, 'login is', 'logins are')} stored, encrypted. Code types a login only on its own site.`;
  if (!leftOut) return line;
  return `${line} ${many(leftOut, 'row of the file was', 'rows of the file were')} left out: logins of apps with no website, rows with no username, and Google, YouTube and GitHub, which you connect on their own pages.`;
}

/** How far the AI is with the sites of the file. */
export function sortingLine(stored: Stored): string {
  if (stored.givenUp) return `The AI gave no answer for ${many(stored.waiting, 'site', 'sites')}.`;
  return `The AI has looked through ${stored.sites - stored.waiting} of ${many(stored.sites, 'site', 'sites')}.`;
}

/** What happens with the stored logins next. `next` counts the sites the next dream signs in
 * to by itself. */
export function nextLine(stored: Stored): string {
  if (stored.waiting > 0 && !stored.givenUp) return 'You can start dreaming now. Persona signs in to the sites the AI finds worth reading.';
  if (stored.next === 0) return 'Persona has tried every site worth reading that has a login of yours.';
  return `When you start dreaming, Persona signs in to ${many(stored.next, 'new site', 'new sites')} by itself.`;
}

/** The sites the AI did not pick and the user still may. */
export function moreSitesLabel(more: number): string {
  return `Show ${many(more, 'more site', 'more sites')}`;
}

/** How often a username stands in the file. */
export function usernameLine(sites: number): string {
  return many(sites, 'site', 'sites');
}

/** The usernames that are not shown yet. */
export function moreUsernamesLabel(more: number): string {
  return `Show ${many(more, 'more username', 'more usernames')}`;
}

/** The sites that are on no list. */
export function putAsideLine(count: number): string {
  return `${many(count, 'other site is', 'other sites are')} never signed in to, such as those of banks and mail.`;
}

/** What the button under the logins says. */
export function importLabel(sites: string[]): string {
  if (sites.length === 0) return 'Sign in';
  return sites.length === 1 ? `Sign in to ${siteName(sites[0])}` : `Sign in to ${sites.length} sites`;
}

export function statusLine(site: Site): string {
  if (site.paused) return 'Paused. Persona hit a problem on this site and stopped reading it.';
  switch (site.status) {
    case 'signed_in':
      return 'Signed in';
    case 'new':
      if (site.viewWanted) return `Waiting for you to sign in to ${siteName(site.site)}. Use the button above.`;
      if (site.codeWanted) return `${siteName(site.site)} sent you a code. Enter it above.`;
      return 'Signing you in. This can take a few minutes.';
    case 'signin_retry':
      return 'The sign-in did not finish. You can try again.';
    case 'signin_failed':
      return 'Persona could not sign in to this site.';
    case 'nothing_found':
      return 'Signed in, and found no history to read. Nothing was kept.';
    case 'needs_you':
      return 'This site wants you: a puzzle, a code or a question. Sign in to finish.';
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
    case 'google_first':
      return IMPORT.needsGoogle;
    case 'google_failed':
      return 'Google did not connect. Try again.';
    case 'bank_failed':
      return 'The bank did not connect. Try again.';
    case 'github_failed':
      return 'GitHub did not connect. Try again.';
    case 'no_dream_yet':
      return 'The chat opens when your first dream starts.';
    case 'chat_cap_reached':
      return 'That is all the chat can do today. It opens again tomorrow.';
    case 'chat_failed':
      return 'Persona could not answer just now. Try again.';
    case 'code_not_taken':
      return 'That code was not taken. The sign-in may have run out of time.';
    case 'signin_page_gone':
      return 'That sign-in page is no longer open. Ask for the sign-in again.';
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

/** What the app says about the user's GitHub account. */
export function githubLine(github: Github): string {
  switch (github.status) {
    case 'connected':
      return `${github.login ? `Connected as ${github.login}` : 'Connected'}.`;
    case 'needs_sign_in':
      return 'GitHub no longer accepts Persona\u2019s access. Connect again.';
    case 'not_connected':
      return 'Not connected. You sign in on GitHub\u2019s own page. Persona reads your public projects and stars, and cannot change anything.';
    default:
      return 'Status not known. Update the app.';
  }
}

/** What GitHub's button says, or null when there is nothing to ask for. */
export function githubLabel(github: Github): string | null {
  if (github.status === 'not_connected') return 'Connect GitHub';
  if (github.status === 'needs_sign_in') return 'Connect GitHub again';
  return null;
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

export function dreamLines(dream: Dream | null, signing = false): { title: string; detail: string } {
  if (!dream) {
    return {
      title: 'No dream yet',
      detail: 'In a dream, Persona reads your calendar, your receipts and your accounts to learn how you do things. You do nothing.',
    };
  }
  if (dream.status === 'open') return { title: 'Dreaming', detail: dreamNow(dream, signing) };
  const finished = when(dream.finishedAt);
  // A dream with no site read the person's accounts: there is no count of sites to give.
  // One whose reads are told says what it did in its steps, below, and not here.
  const sites = dream.sites === 0 || dream.reads.length > 0 ? '' : sitesRead(dream);
  const detail = [finished, sites].filter((part) => part).map((part) => `${part}.`).join(' ');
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

const READ_LABELS: Record<ReadName, string> = { calendar: 'Calendar', mail: 'Mail receipts', bank: 'Bank', github: 'GitHub', traits: 'What it learned' };
const READ_NOW: Record<ReadName, string> = {
  calendar: 'Reading your calendar.',
  mail: 'Reading the receipts in your mail.',
  bank: 'Reading what you bought through your bank.',
  github: 'Reading your projects and stars on GitHub.',
  traits: 'Working out what it learned.',
};

/** What an open dream is doing right now, in one sentence. */
export function dreamNow(dream: Dream, signing = false): string {
  const running = dream.reads.find((read) => read.state === 'running');
  if (running) return READ_NOW[running.name];
  // The pipeline takes the sign-ins first, and looks for new dreams every two minutes.
  if (dream.reads.length === 0 && dream.sitesRead === 0 && signing) return 'Starting once your sign-ins are done.';
  if (dream.reads.length === 0 && dream.sitesRead === 0) return 'Starting in a minute or two.';
  if (dream.sitesRead < dream.sites) return 'Reading your sites.';
  if (dream.reads.some((read) => read.state === 'waiting')) return 'Reading your accounts.';
  return 'Finishing.';
}

export type DreamStep = { key: string; label: string; state: DreamRead['state']; detail: string };

const STEP_WORDS: Record<DreamRead['state'], string> = {
  waiting: 'Waiting',
  running: 'Reading now',
  done: 'Done',
  failed: 'Could not be read',
  skipped: 'Skipped',
};

function many(n: number, one: string, more: string): string {
  return `${n} ${n === 1 ? one : more}`;
}

/** What one finished read brought in, in a few words. Empty: there is no number to give. */
function readKept(name: ReadName, dream: Dream): string {
  const kept = dream.kept;
  if (!kept) return '';
  if (name === 'calendar') return kept.calendarEvents === null ? '' : many(kept.calendarEvents, 'event', 'events');
  if (name === 'mail') return `${kept.mailPurchases} new`;
  if (name === 'bank') return `${kept.bankPurchases} new`;
  if (name === 'github') return kept.githubItems === undefined ? '' : `${kept.githubItems} new`;
  return kept.traits === null ? '' : many(kept.traits, 'trait', 'traits');
}

/** The steps of a dream, in the order they run, each with where it stands. `bank` and
 * `github`: whether there is one connected. With none, its read has nothing to read and is
 * left out. Empty: the pipeline has not taken the dream yet, or the dream is one from
 * before its reads were told. */
export function dreamSteps(dream: Dream, bank: boolean, github = false): DreamStep[] {
  const steps: DreamStep[] = [];
  if (dream.reads.length === 0) return steps;
  if (dream.sites > 0) {
    // The sites come first: once a read has begun they are over. A site that was not
    // read by then was not read, and the step says so and wears no tick.
    const over = dream.reads.some((read) => read.state !== 'waiting');
    const state = dream.sitesRead >= dream.sites ? 'done' : over ? 'failed' : 'running';
    steps.push({ key: 'sites', label: 'Your sites', state, detail: `${dream.sitesRead} of ${dream.sites} read` });
  }
  for (const read of dream.reads) {
    if ((read.name === 'bank' && !bank) || (read.name === 'github' && !github)) continue;
    const kept = read.state === 'done' ? readKept(read.name, dream) : '';
    steps.push({ key: read.name, label: READ_LABELS[read.name], state: read.state, detail: kept || STEP_WORDS[read.state] });
  }
  return steps;
}

/** Whether a dream may be started from what the app can see. The backend decides. */
/** Whether the app may ask for a sign-in to this site, and what the button says. Null:
 * there is nothing to ask for. */
export function connectLabel(site: Site): string | null {
  if (site.paused) return null;
  if (site.status === 'not_connected') return `Connect ${siteName(site.site)}`;
  if (site.status === 'signin_retry' || site.status === 'nothing_found') return `Try ${siteName(site.site)} again`;
  // Persona was signed out: only the user asking starts a new sign-in.
  if (site.status === 'needs_sign_in') return `Sign in to ${siteName(site.site)} again`;
  if (site.status === 'needs_you') return `Sign in to ${siteName(site.site)}`;
  return null;
}

/** The sites where only the user can go on. They are listed together, first on the screen. */
export function needYou(sites: Site[]): Site[] {
  return sites.filter((site) => site.status === 'needs_you' && !site.paused);
}

/** Said with the choice a dream that signs in by itself gives the user. */
export const ASK_ME = {
  label: 'Ask me when a site needs me',
  on: 'Persona waits up to seven minutes for you at a puzzle or a code.',
  off: 'Persona goes on without you and lists those sites at the end.',
};

/** Said with the choice to have the sites tried again that did not work before. */
export function tryAgain(stored: Stored): { label: string; on: string; off: string } {
  return {
    label: `Try ${many(stored.again, 'site', 'sites')} again`,
    on: 'Persona signs in there once more, with the login you stored.',
    off: 'Persona tried before and got nothing there.',
  };
}

/** The sites whose own sign-in page is open and waits for the user, in the order the
 * backend gives them. */
export function pagesWaiting(sites: Site[]): Site[] {
  return sites.filter((site) => site.viewWanted && site.status === 'new' && !site.paused);
}

/** The page is a picture of a browser. In the simulator the phone's keyboard never came up
 * when it was opened for the first time, and always did once it was opened again. */
const TYPING = 'If the keyboard does not come up when you tap a field, close the page and open it again. Nothing is lost.';

/** What is said while sign-ins are on their way: a site's page opens by itself, so before it does. */
export function pageComingLine(sites: Site[]): string {
  const [first, ...more] = sites.map((site) => siteName(site.site));
  if (more.length === 0) return `If ${first}'s own sign-in page opens, finish signing in there. ${TYPING}`;
  return `Persona signs in to ${sites.length} sites, one after another. That takes a few minutes for each. If a site's own sign-in page opens, finish signing in there. ${TYPING}`;
}

/** What the card for such a site says: what to do, and what Persona does not do. */
export function pageLines(site: Site): { title: string; detail: string; button: string } {
  const name = siteName(site.site);
  return {
    title: `Sign in to ${name}`,
    detail: `${name}'s own sign-in page waits for you for seven minutes. Sign in there, or finish what it still asks. ${TYPING} You can also close it to get a code. When ${name} shows you signed in, close it and tap "I'm signed in". If ${name} mails you a code, Persona fills it in from your connected Google mail and you send it. A code sent to your phone is yours to type. Persona keeps nothing you type there.`,
    button: `Open ${name}`,
  };
}

/** The sites that wait for a code the user was sent, in the order the backend gives them. */
export function codesWanted(sites: Site[]): Site[] {
  return sites.filter((site) => site.codeWanted && site.status === 'new' && !site.paused);
}

/** What the code box says: whose code it is, and what happens to it. */
export function codeLines(site: Site): { title: string; detail: string; field: string } {
  const name = siteName(site.site);
  return {
    title: `${name} sent you a code`,
    detail: `Enter it within three minutes. Persona types it once to finish signing in to ${name}.`,
    field: `Code from ${name}`,
  };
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
