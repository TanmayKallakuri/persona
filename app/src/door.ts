/** The app's door: the twenty backend functions a signed-in user may call, and the chat.
 * The app calls nothing else and reads no table. */

import type { FoundSite } from './logins';

/** What the backend says about a site. `new`: a sign-in was asked for and is on its way.
 * `signin_retry`: it never reported an end, and the user may ask again. `signin_failed`: it
 * ended and kept no session, and the app cannot ask again. `nothing_found`: it was good, and
 * the site showed no history to read. `needs_you`: only the user can go on, at a puzzle or a
 * code, in a sign-in that did not stop for them. */
export type SiteStatus =
  | 'not_connected'
  | 'new'
  | 'signin_retry'
  | 'signin_failed'
  | 'nothing_found'
  | 'needs_you'
  | 'signed_in'
  | 'needs_sign_in'
  | 'unknown';
/** `codeWanted`: the site asked for a code in the sign-in that is running, and the user
 * has not given one yet. `viewWanted`: the site's own sign-in page is open and waits for
 * the user to sign in there themselves. `loginSaved`: a login of the user's password file is
 * tied to the site, and the next sign-in uses it. */
export type Site = { site: string; status: SiteStatus; paused: boolean; codeWanted?: boolean; viewWanted?: boolean; loginSaved?: boolean };
/** The user's password file as the backend holds it, as counts: the logins stored, their
 * sites, and how many of those the model has not looked at yet. `givenUp`: it gave no answer
 * for them, and the user may have it look again. `unsaid`: the logins the user has not said
 * whose they are of. `next`: the sites the next dream signs in to by itself. `again`: those that were tried, did
 * not work, and may be tried once more when the user wants that. */
export type Stored = { saved: number; sites: number; waiting: number; givenUp: boolean; unsaid: number; next: number; again: number };
/** A username of the password file, and on how many sites it is. `own`: whether the user said
 * that it is theirs. Null: they did not say yet. */
export type Username = { username: string; sites: number; own: boolean | null };
/** A stored login the user can pick: by its id, and never with its password. `host`: where it
 * was saved. */
export type StoredLogin = { id: string; username: string; host: string | null };
/** A site of the password file that can be signed in to. `read`: the model found it worth
 * reading. */
export type PickSite = { site: string; read: boolean; logins: StoredLogin[] };
/** The most telling site first, and the username on the most sites. `putAside`: how many
 * sites are never signed in to. */
export type Picks = { sites: PickSite[]; usernames: Username[]; putAside: number };
export type DreamStatus = 'open' | 'finished' | 'stopped' | 'unknown';
/** One of the reads that follow a dream's sites, and how far it is. */
export type ReadName = 'calendar' | 'mail' | 'bank' | 'github' | 'traits';
export type ReadState = 'waiting' | 'running' | 'done' | 'failed' | 'skipped';
export type DreamRead = { name: ReadName; state: ReadState };
/** What a dream brought in, as numbers. Null: that read did not happen in this dream. */
export type DreamKept = {
  calendarEvents: number | null;
  mailPurchases: number;
  bankPurchases: number;
  /** Missing from a backend that does not read GitHub yet. */
  githubItems?: number;
  siteItems: number;
  traits: number | null;
};
export type Dream = {
  /** `open` until the reads that follow the sites have ended too. */
  status: DreamStatus;
  startedAt: string | null;
  finishedAt: string | null;
  sites: number;
  sitesRead: number;
  /** What the dream's reading kept, as a number. */
  itemsKept: number;
  /** In the order they run. None: the pipeline has not taken the dream yet, or the
   * backend is one from before it told. */
  reads: DreamRead[];
  kept: DreamKept | null;
};
/** The user's Google account, as the backend tells it: its status and its address. Never
 * a token. `needs_sign_in`: Google no longer takes what Persona holds, and the user
 * connects again. */
export type GoogleStatus = 'not_connected' | 'connected' | 'needs_sign_in' | 'unknown';
export type Google = { status: GoogleStatus; email: string | null };
/** `name`: what a signed-in site, or else Google, shows as the name of the user's account.
 * Null: not known. */
/** The bank the user connected through Plaid, as the backend tells it: whether there is
 * one, and the name Plaid gives it. Never a token and nothing of an account. */
export type BankStatus = 'not_connected' | 'connected' | 'unknown';
export type Bank = { status: BankStatus; name: string | null };
/** The user's GitHub account: its status and the name it signs in with. Never a token.
 * `needs_sign_in`: GitHub no longer takes what Persona holds, and the user connects again. */
export type GithubStatus = GoogleStatus;
export type Github = { status: GithubStatus; login: string | null };
/** `testing`: the backend says this is a test account, one a founder marked. It may skip a dream.
 * `github`, `stored`: missing from a backend that does not know them yet, and then the app
 * offers neither. */
export type State = { sites: Site[]; dream: Dream | null; name: string | null; google: Google; bank: Bank; github?: Github; stored?: Stored; testing?: boolean };

export type DoorCode =
  | 'sign_in_first'
  | 'not_approved'
  | 'site_stopped'
  | 'one_dream_a_day'
  | 'google_first'
  | 'google_failed'
  | 'bank_failed'
  | 'github_failed'
  | 'no_dream_yet'
  | 'chat_cap_reached'
  | 'chat_failed'
  | 'code_not_taken'
  | 'signin_page_gone'
  | 'offline'
  | 'unknown';

export class DoorError extends Error {
  constructor(readonly code: DoorCode) {
    super(code);
    this.name = 'DoorError';
  }
}

export type DoorFunction = 'app_state' | 'app_connect' | 'app_start_dream' | 'app_delete_everything' | 'app_google_begin' | 'app_google_finish' | 'app_plaid_begin' | 'app_plaid_finish' | 'app_github_begin' | 'app_github_finish' | 'app_skip_dream' | 'app_signin_code' | 'app_signin_view' | 'app_signin_done' | 'app_logins_put' | 'app_logins' | 'app_logins_forget' | 'app_logins_sort' | 'app_logins_own' | 'app_signin_saved';

/** What the backend client gives the door: one call by name. */
export type RpcError = { message?: string; code?: string };
export type RpcReply = { data: unknown; error: RpcError | null; status?: number };
export type Rpc = (name: DoorFunction, args?: Record<string, unknown>) => PromiseLike<RpcReply>;

/** One line of a conversation. The conversation lives on the phone and nowhere else. */
export type ChatTurn = { role: 'user' | 'assistant'; text: string };
/** `noted`: how many things the backend kept from the message. Never their words. */
export type ChatReply = { reply: string; model: string; noted: number };
/** What the backend's chat function answered: the HTTP status and the body. Status 0: it
 * was not reached. */
export type AskReply = { status: number; data: unknown };
export type Ask = (body: { message: string; history: ChatTurn[]; model?: string }) => PromiseLike<AskReply>;

/** The longest message the chat takes, and how much of a conversation goes with one. */
export const MAX_MESSAGE = 4000;
export const MAX_HISTORY = 20;
/** How many logins the backend stores in one call. */
export const MAX_LOGINS = 200;
const MODEL = /^[a-z0-9][a-z0-9._-]{0,79}$/;

const SITE_STATUSES: readonly string[] = ['not_connected', 'new', 'signin_retry', 'signin_failed', 'nothing_found', 'needs_you', 'signed_in', 'needs_sign_in'];
const DREAM_STATUSES: readonly string[] = ['open', 'finished', 'stopped'];
const GOOGLE_STATUSES: readonly string[] = ['not_connected', 'connected', 'needs_sign_in'];
/** A state of a Google or GitHub sign-in or of a bank's try, and the link code that ends one: 64 hex characters. */
const HEX64 = /^[0-9a-f]{64}$/;
/** Where Google's sign-in comes back to: the app's own address, never a web page. */
export const RETURN_TO = /^(persona:\/\/google|exp:\/\/(127\.0\.0\.1|localhost):[0-9]{2,5}\/--\/google)$/;
/** Where Plaid's page comes back to: the app's own address, never a web page. */
export const BANK_RETURN_TO = /^(persona:\/\/bank|exp:\/\/(127\.0\.0\.1|localhost):[0-9]{2,5}\/--\/bank)$/;
/** Where GitHub's sign-in comes back to: the app's own address, never a web page. */
export const GITHUB_RETURN_TO = /^(persona:\/\/github|exp:\/\/(127\.0\.0\.1|localhost):[0-9]{2,5}\/--\/github)$/;
/** A GitHub account's name: letters, digits and single hyphens, 39 at most. An account a
 * company made may have an underscore. */
const GITHUB_LOGIN = /^[A-Za-z0-9][A-Za-z0-9_-]{0,38}$/;
const LOGIN_ID = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const SITE_KEY = /^[a-z0-9][a-z0-9._-]{0,62}$/;
/** The address of a site's sign-in page as the backend hands it out: https, one line. */
const PAGE_ADDRESS = /^https:\/\/[^\s]{1,1990}$/;
/** A sign-in code as a site sends it: four to eight digits. */
const SIGNIN_CODE = /^[0-9]{4,8}$/;

/** What the user typed, as the digits of a code: a text shows "123 456" or "123-456". Null:
 * it is no code. */
export function signinCodeOf(typed: string): string | null {
  const digits = typed.replace(/[\s-]/g, '');
  return SIGNIN_CODE.test(digits) ? digits : null;
}

// The backend answers 401 to a call that came with no usable sign-in: no token, or one
// that is expired or not valid. These are its codes for a token it did not take. A
// signed-in caller who lacks a privilege gets 403: that is a fault on our side, and it is
// not read as the user's sign-in.
const UNAUTHORIZED = 401;
const TOKEN_NOT_TAKEN = ['PGRST301', 'PGRST302', 'PGRST303'];

/** Which refusal a backend reply is, from its HTTP status, its code and its message. None
 * of the three is ever shown. */
export function codeOf(message: unknown, code?: unknown, status?: unknown): DoorCode {
  const text = typeof message === 'string' ? message.toLowerCase() : '';
  if (status === UNAUTHORIZED) return 'sign_in_first';
  if (typeof code === 'string' && TOKEN_NOT_TAKEN.includes(code)) return 'sign_in_first';
  if (text.includes('sign in first')) return 'sign_in_first';
  if (text.includes('not approved')) return 'not_approved';
  if (text.includes('site is stopped')) return 'site_stopped';
  if (text.includes('less than a day ago')) return 'one_dream_a_day';
  if (text.includes('google is not connected')) return 'google_first';
  if (text.includes('network request failed') || text.includes('failed to fetch')) return 'offline';
  return 'unknown';
}

function count(value: unknown): number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 0 ? value : 0;
}

/** A moment the phone can read. Postgres writes six digits after the second and not
 * every phone reads more than three, so the rest are cut. */
function time(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const text = value.replace(/(\.\d{3})\d+/, '$1');
  return Number.isNaN(Date.parse(text)) ? null : text;
}

const MAX_NAME = 60;

/** A name as the app shows it: one short line. Anything else is no name. */
function nameOf(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const text = value.replace(/\s+/g, ' ').trim();
  // eslint-disable-next-line no-control-regex
  if (text.length < 1 || text.length > MAX_NAME || /[\u0000-\u001f\u007f]/.test(text)) return null;
  return text;
}

/** An address as the app shows it: one short line with an at sign. Anything else is none. */
function emailOf(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  // eslint-disable-next-line no-control-regex
  if (value.length < 3 || value.length > 320 || !value.includes('@') || /[\s\u0000-\u001f\u007f]/.test(value)) return null;
  return value;
}

/** What the backend says about Google. A reply without it, from a backend that does not
 * know Google yet, is read as not connected. */
function googleOf(value: unknown): Google {
  if (typeof value !== 'object' || value === null) return { status: 'not_connected', email: null };
  const { status, email } = value as Record<string, unknown>;
  return {
    status: typeof status === 'string' && GOOGLE_STATUSES.includes(status) ? (status as GoogleStatus) : 'unknown',
    email: emailOf(email),
  };
}

/** What the backend says about the bank. A reply without it, from a backend that does
 * not know banks yet, is read as not connected. */
function bankOf(value: unknown): Bank {
  if (typeof value !== 'object' || value === null) return { status: 'not_connected', name: null };
  const { status, name } = value as Record<string, unknown>;
  return {
    status: status === 'connected' || status === 'not_connected' ? status : 'unknown',
    name: nameOf(name),
  };
}

/** What the backend says about GitHub. A reply without it is from a backend that does not
 * know GitHub yet: there is nothing to say or to offer. */
function githubOf(value: unknown): Github | undefined {
  if (typeof value !== 'object' || value === null) return undefined;
  const { status, login } = value as Record<string, unknown>;
  return {
    status: typeof status === 'string' && GOOGLE_STATUSES.includes(status) ? (status as GithubStatus) : 'unknown',
    login: typeof login === 'string' && GITHUB_LOGIN.test(login) ? login : null,
  };
}

const READ_NAMES: readonly string[] = ['calendar', 'mail', 'bank', 'github', 'traits'];
const READ_STATES: readonly string[] = ['waiting', 'running', 'done', 'failed', 'skipped'];

/** What the backend says about the password file. A reply without it is from a backend that
 * does not store one yet: there is nothing to offer. */
function storedOf(value: unknown): Stored | undefined {
  if (typeof value !== 'object' || value === null) return undefined;
  const { saved, sites, waiting, given_up, unsaid, next, again } = value as Record<string, unknown>;
  return {
    saved: count(saved), sites: count(sites), waiting: Math.min(count(waiting), count(sites)), givenUp: given_up === true,
    unsaid: Math.min(count(unsaid), count(saved)), next: Math.min(count(next), count(sites)), again: Math.min(count(again), count(sites)),
  };
}

/** The stored logins the user can pick from. Anything the app cannot use is left out. */
function picksOf(value: unknown): Picks {
  const { sites, usernames, put_aside } = (typeof value === 'object' && value !== null ? value : {}) as Record<string, unknown>;
  if (!Array.isArray(sites)) throw new DoorError('unknown');
  const picks = sites.flatMap((entry): PickSite[] => {
    const { site, pick, logins } = (typeof entry === 'object' && entry !== null ? entry : {}) as Record<string, unknown>;
    if (typeof site !== 'string' || !SITE_KEY.test(site) || !Array.isArray(logins)) return [];
    const usable = logins.flatMap((login): StoredLogin[] => {
      const { id, username, host } = (typeof login === 'object' && login !== null ? login : {}) as Record<string, unknown>;
      if (typeof id !== 'string' || !LOGIN_ID.test(id) || typeof username !== 'string') return [];
      return [{ id, username, host: typeof host === 'string' ? host : null }];
    });
    return usable.length > 0 ? [{ site, read: pick === 'read', logins: usable }] : [];
  });
  const names = (Array.isArray(usernames) ? usernames : []).flatMap((entry): Username[] => {
    const { username, sites: many, own } = (typeof entry === 'object' && entry !== null ? entry : {}) as Record<string, unknown>;
    return typeof username === 'string' && username !== '' ? [{ username, sites: count(many), own: typeof own === 'boolean' ? own : null }] : [];
  });
  return { sites: picks, usernames: names, putAside: count(put_aside) };
}

/** The reads of a dream. One the app does not know, by its name or its state, is left out. */
function readsOf(value: unknown): DreamRead[] {
  if (!Array.isArray(value)) return [];
  const reads: DreamRead[] = [];
  for (const entry of value) {
    if (typeof entry !== 'object' || entry === null) continue;
    const { name, state } = entry as Record<string, unknown>;
    if (typeof name !== 'string' || !READ_NAMES.includes(name)) continue;
    if (typeof state !== 'string' || !READ_STATES.includes(state)) continue;
    if (reads.some((read) => read.name === name)) continue;
    reads.push({ name: name as ReadName, state: state as ReadState });
  }
  return reads;
}

/** A count that may be missing: null when it is not a whole number of zero or more. */
function countOrNull(value: unknown): number | null {
  return typeof value === 'number' && Number.isInteger(value) && value >= 0 ? value : null;
}

function keptOf(value: unknown): DreamKept | null {
  if (typeof value !== 'object' || value === null) return null;
  const kept = value as Record<string, unknown>;
  return {
    calendarEvents: countOrNull(kept.calendar_events),
    mailPurchases: count(kept.mail_purchases),
    bankPurchases: count(kept.bank_purchases),
    ...(kept.github_items === undefined ? {} : { githubItems: count(kept.github_items) }),
    siteItems: count(kept.site_items),
    traits: countOrNull(kept.traits),
  };
}

/** The state as the app uses it. Anything the app does not know is read as unknown, and a
 * reply that is not a state at all is an error. */
export function parseState(value: unknown): State {
  if (typeof value !== 'object' || value === null || !Array.isArray((value as { sites?: unknown }).sites)) {
    throw new DoorError('unknown');
  }
  const reply = value as { sites: unknown[]; dream?: unknown; name?: unknown; google?: unknown; bank?: unknown; github?: unknown; logins?: unknown; testing?: unknown };
  const sites: Site[] = [];
  for (const entry of reply.sites) {
    if (typeof entry !== 'object' || entry === null) continue;
    const { site, status, paused, code_wanted, view_wanted, login_saved } = entry as Record<string, unknown>;
    if (typeof site !== 'string' || !SITE_KEY.test(site)) continue;
    sites.push({
      site,
      status: typeof status === 'string' && SITE_STATUSES.includes(status) ? (status as SiteStatus) : 'unknown',
      paused: paused === true,
      ...(code_wanted === true ? { codeWanted: true } : {}),
      ...(view_wanted === true ? { viewWanted: true } : {}),
      ...(login_saved === true ? { loginSaved: true } : {}),
    });
  }
  let dream: Dream | null = null;
  if (typeof reply.dream === 'object' && reply.dream !== null) {
    const d = reply.dream as Record<string, unknown>;
    dream = {
      status: typeof d.status === 'string' && DREAM_STATUSES.includes(d.status) ? (d.status as DreamStatus) : 'unknown',
      startedAt: time(d.started_at),
      finishedAt: time(d.finished_at),
      sites: count(d.sites),
      sitesRead: Math.min(count(d.sites_read), count(d.sites)),
      itemsKept: count(d.items_kept),
      reads: readsOf(d.reads),
      kept: keptOf(d.kept),
    };
  }
  const github = githubOf(reply.github);
  const stored = storedOf(reply.logins);
  return {
    sites, dream, name: nameOf(reply.name), google: googleOf(reply.google), bank: bankOf(reply.bank),
    ...(github ? { github } : {}),
    ...(stored ? { stored } : {}),
    testing: reply.testing === true,
  };
}

export type Door = {
  state(): Promise<State>;
  /** Ask for a sign-in to a site that is on Home already. A stored login that is tied to it is
   * used. */
  connect(site: string): Promise<void>;
  /** Store the logins of the user's password file, encrypted, before anything else is done with
   * them. Gives how many the backend left out. Stored again, a login gets the new password. */
  putLogins(found: FoundSite[]): Promise<number>;
  /** The stored logins the user can pick from, by the names of the sites and the usernames. */
  logins(): Promise<Picks>;
  /** Take the stored logins of a site out, or with no site all of them. */
  forgetLogins(site?: string): Promise<void>;
  /** Say which usernames of the file are the user's own. Every other one is then marked as
   * somebody else's, and no dream signs in with it. */
  ownLogins(usernames: string[]): Promise<void>;
  /** Have the model look again at the sites it gave no answer for. */
  sortAgain(): Promise<void>;
  /** Ask for a sign-in with a stored login. It is used for the site from then on. */
  signinSaved(login: string): Promise<void>;
  /** Give the code a site sent the user, for the sign-in that is waiting for it. True: it
   * was taken. One code a sign-in: what is no code is never sent. */
  signinCode(site: string, typed: string): Promise<boolean>;
  /** The address of the site's own sign-in page, open and waiting for the user. Null: none
   * waits. It lets its holder use that page for a few minutes: it is opened and never kept. */
  signinView(site: string): Promise<string | null>;
  /** The user is back from that page. The backend then looks whether the site shows them
   * signed in. */
  signinDone(site: string): Promise<void>;
  /** Before it reads, a dream signs in to the sites of the file it was not signed in to yet.
   * `askMe`: when one of them needs the user, wait for them. If not, it goes on, and what
   * needs them is listed. `again`: it also tries the sites once more that did not work. */
  startDream(askMe?: boolean, again?: boolean): Promise<State>;
  /** End the dream that is running. For a test account only: the backend refuses any other. */
  skipDream(): Promise<State>;
  deleteEverything(): Promise<void>;
  /** Begin a Google sign-in. Gives the state that names it: the app opens the backend's
   * start address with it. `returnTo` is where the browser comes back to. */
  googleBegin(returnTo: string): Promise<string>;
  /** End a Google sign-in with the link code the browser came back with. True: the
   * account is connected. One try: a wrong code ends the sign-in. */
  googleFinish(code: string): Promise<boolean>;
  /** Begin connecting a bank. Gives the state that names the try: the app opens the
   * backend's start address with it. `returnTo` is where the browser comes back to. */
  bankBegin(returnTo: string): Promise<string>;
  /** End a try with the link code the browser came back with. True: the bank is
   * connected. One try: a wrong code ends it. */
  bankFinish(code: string): Promise<boolean>;
  /** Begin a GitHub sign-in. Gives the state that names it: the app opens the backend's
   * start address with it. `returnTo` is where the browser comes back to. */
  githubBegin(returnTo: string): Promise<string>;
  /** End a GitHub sign-in with the link code the browser came back with. True: the
   * account is connected. One try: a wrong code ends the sign-in. */
  githubFinish(code: string): Promise<boolean>;
  /** Say one thing in the chat and get the answer. `history` is the conversation so far,
   * oldest first: the last twenty lines go with the message. */
  chat(message: string, history: ChatTurn[], model?: string): Promise<ChatReply>;
};

export function makeDoor(rpc: Rpc, ask?: Ask): Door {
  async function call(name: DoorFunction, args?: Record<string, unknown>): Promise<unknown> {
    let reply: RpcReply;
    try {
      reply = await rpc(name, args);
    } catch (error) {
      const code = codeOf(error instanceof Error ? error.message : '');
      throw new DoorError(code === 'unknown' ? 'offline' : code);
    }
    if (reply.error) throw new DoorError(codeOf(reply.error.message, reply.error.code, reply.status));
    return reply.data;
  }
  async function tell(body: Parameters<Ask>[0]): Promise<Record<string, unknown>> {
    if (!ask) throw new DoorError('chat_failed');
    let answered: AskReply;
    try {
      answered = await ask(body);
    } catch {
      throw new DoorError('offline');
    }
    if (answered.status === 0) throw new DoorError('offline');
    if (answered.status === 401) throw new DoorError('sign_in_first');
    if (answered.status === 409) throw new DoorError('no_dream_yet');
    if (answered.status === 429) throw new DoorError('chat_cap_reached');
    if (answered.status !== 200) throw new DoorError('chat_failed');
    return typeof answered.data === 'object' && answered.data !== null ? (answered.data as Record<string, unknown>) : {};
  }
  return {
    async state() {
      return parseState(await call('app_state'));
    },
    async connect(site) {
      if (!SITE_KEY.test(site)) throw new DoorError('not_approved');
      await call('app_connect', { p_site: site });
    },
    async putLogins(found) {
      const logins = found.flatMap(({ site, logins: these }) =>
        these.map(({ username, password, address }) => ({ site, username, password, address })));
      let leftOut = 0;
      for (let at = 0; at < logins.length; at += MAX_LOGINS) {
        const reply = await call('app_logins_put', { p_logins: logins.slice(at, at + MAX_LOGINS) });
        leftOut += count(typeof reply === 'object' && reply !== null ? (reply as { left_out?: unknown }).left_out : 0);
      }
      return leftOut;
    },
    async logins() {
      return picksOf(await call('app_logins'));
    },
    async forgetLogins(site) {
      if (site !== undefined && !SITE_KEY.test(site)) throw new DoorError('unknown');
      await call('app_logins_forget', site === undefined ? undefined : { p_site: site });
    },
    async ownLogins(usernames) {
      await call('app_logins_own', { p_usernames: usernames });
    },
    async sortAgain() {
      await call('app_logins_sort');
    },
    async signinSaved(login) {
      if (!LOGIN_ID.test(login)) throw new DoorError('unknown');
      await call('app_signin_saved', { p_login: login });
    },
    async signinCode(site, typed) {
      const code = signinCodeOf(typed);
      if (!SITE_KEY.test(site) || code === null) return false;
      const reply = await call('app_signin_code', { p_site: site, p_code: code });
      return typeof reply === 'object' && reply !== null && (reply as { taken?: unknown }).taken === true;
    },
    async signinView(site) {
      if (!SITE_KEY.test(site)) return null;
      const reply = await call('app_signin_view', { p_site: site });
      const url = typeof reply === 'object' && reply !== null ? (reply as { url?: unknown }).url : null;
      return typeof url === 'string' && PAGE_ADDRESS.test(url) ? url : null;
    },
    async signinDone(site) {
      if (!SITE_KEY.test(site)) return;
      await call('app_signin_done', { p_site: site });
    },
    async startDream(askMe = false, again = false) {
      const wanted = { ...(askMe ? { p_ask_me: true } : {}), ...(again ? { p_again: true } : {}) };
      return parseState(await call('app_start_dream', askMe || again ? wanted : undefined));
    },
    async skipDream() {
      return parseState(await call('app_skip_dream'));
    },
    async deleteEverything() {
      const reply = await call('app_delete_everything');
      if (typeof reply !== 'object' || reply === null || (reply as { deleted?: unknown }).deleted !== true) {
        throw new DoorError('unknown');
      }
    },
    async googleBegin(returnTo) {
      if (!RETURN_TO.test(returnTo)) throw new DoorError('google_failed');
      const reply = await call('app_google_begin', { p_return_to: returnTo });
      const state = typeof reply === 'object' && reply !== null ? (reply as { state?: unknown }).state : null;
      if (typeof state !== 'string' || !HEX64.test(state)) throw new DoorError('google_failed');
      return state;
    },
    async googleFinish(code) {
      // Checked here, so that something that is no link code is never sent: one try is all a sign-in has.
      if (!HEX64.test(code)) return false;
      const reply = await call('app_google_finish', { p_code: code });
      return typeof reply === 'object' && reply !== null && (reply as { connected?: unknown }).connected === true;
    },
    async bankBegin(returnTo) {
      if (!BANK_RETURN_TO.test(returnTo)) throw new DoorError('bank_failed');
      const reply = await call('app_plaid_begin', { p_return_to: returnTo });
      const state = typeof reply === 'object' && reply !== null ? (reply as { state?: unknown }).state : null;
      if (typeof state !== 'string' || !HEX64.test(state)) throw new DoorError('bank_failed');
      return state;
    },
    async bankFinish(code) {
      // Checked here, so that something that is no link code is never sent: one try is all a bank has.
      if (!HEX64.test(code)) return false;
      const reply = await call('app_plaid_finish', { p_code: code });
      return typeof reply === 'object' && reply !== null && (reply as { connected?: unknown }).connected === true;
    },
    async githubBegin(returnTo) {
      if (!GITHUB_RETURN_TO.test(returnTo)) throw new DoorError('github_failed');
      const reply = await call('app_github_begin', { p_return_to: returnTo });
      const state = typeof reply === 'object' && reply !== null ? (reply as { state?: unknown }).state : null;
      if (typeof state !== 'string' || !HEX64.test(state)) throw new DoorError('github_failed');
      return state;
    },
    async githubFinish(code) {
      // Checked here, so that something that is no link code is never sent: one try is all a sign-in has.
      if (!HEX64.test(code)) return false;
      const reply = await call('app_github_finish', { p_code: code });
      return typeof reply === 'object' && reply !== null && (reply as { connected?: unknown }).connected === true;
    },
    async chat(message, history, model) {
      const text = message.trim();
      if (text.length < 1 || text.length > MAX_MESSAGE) throw new DoorError('chat_failed');
      if (model !== undefined && !MODEL.test(model)) throw new DoorError('chat_failed');
      const turns = history.slice(-MAX_HISTORY).map((turn) => ({ role: turn.role, text: turn.text }));
      const data = await tell(model === undefined ? { message: text, history: turns } : { message: text, history: turns, model });
      if (typeof data.reply !== 'string' || data.reply.trim().length < 1) throw new DoorError('chat_failed');
      return {
        reply: data.reply,
        model: typeof data.model === 'string' && MODEL.test(data.model) ? data.model : 'unknown',
        noted: count(data.noted),
      };
    },
  };
}
