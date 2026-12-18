import type { Dream, Site } from '../src/door';
import {
  briefLabel, canStartDream, connectLabel, dreamEnds, dreamEndsSpoken, dreamLines, dreamProgress, errorLine, signingIn, siteName, statusLine,
  welcomeLines, when,
} from '../src/words';

const site = (status: Site['status'], paused = false): Site => ({ site: 'amazon', status, paused });
const dream = (more: Partial<Dream>): Dream => ({ status: 'open', startedAt: null, finishedAt: null, sites: 2, sitesRead: 1, itemsKept: 0, ...more });

test('a finished dream earns a greeting that says only what is true today', () => {
  const finished = dream({ status: 'finished', sites: 3, sitesRead: 2, itemsKept: 12 });
  expect(welcomeLines('Jane Doe', finished)).toEqual({
    title: 'Welcome, Jane',
    read: 'Persona finished a dream. It read 2 sites and kept 12 things from them.',
    next: ['Start another dream 24 hours after the last one began. It keeps what is new.', 'Connect more sites as they are added.'],
    note: 'Persona does not act for you yet.',
  });
  // A test account is not held to one dream a day, and is not told that it is.
  expect(welcomeLines('Jane Doe', finished, true)?.next).toEqual([
    'Start another dream when you like. It keeps what is new.',
    'Connect more sites as they are added.',
  ]);
  expect(welcomeLines('Jane Doe', finished, false)?.next[0]).toMatch(/^Start another dream 24 hours/);
  // One of each is said as one.
  expect(welcomeLines('Jane', dream({ status: 'finished', sitesRead: 1, itemsKept: 1 }))?.read).toBe(
    'Persona finished a dream. It read 1 site and kept 1 thing from it.',
  );
  // Nothing kept: nothing is said about it.
  expect(welcomeLines('Jane', dream({ status: 'finished', sitesRead: 1, itemsKept: 0 }))?.read).toBe('Persona finished a dream. It read 1 site.');
});

test('the greeting uses the first name, and none when none is known', () => {
  const finished = dream({ status: 'finished' });
  expect(welcomeLines('  Mary   Ann  Smith ', finished)?.title).toBe('Welcome, Mary');
  for (const name of [null, '', '   ']) expect(welcomeLines(name, finished)?.title).toBe('Welcome');
  // A title is not a first name. A name that is only a title is used as it is.
  expect(welcomeLines('Dr. Jane Doe', finished)?.title).toBe('Welcome, Jane');
  expect(welcomeLines('Dr.', finished)?.title).toBe('Welcome, Dr.');
});

test('there is no greeting without a finished dream that read something', () => {
  expect(welcomeLines('Jane', null)).toBeNull();
  for (const status of ['open', 'stopped', 'unknown'] as const) expect(welcomeLines('Jane', dream({ status }))).toBeNull();
  expect(welcomeLines('Jane', dream({ status: 'finished', sitesRead: 0 }))).toBeNull();
});

test('a site has a name people know, or its key with a capital', () => {
  expect(siteName('ebay')).toBe('eBay');
  expect(siteName('bestbuy')).toBe('Best Buy');
  expect(siteName('target')).toBe('Target');
});

const STATUSES = ['not_connected', 'new', 'signin_retry', 'signin_failed', 'signed_in', 'needs_sign_in', 'unknown'] as const;

test('every status has its own line, and a pause is said first', () => {
  const lines = STATUSES.map((s) => statusLine(site(s)));
  expect(new Set(lines).size).toBe(STATUSES.length);
  expect(statusLine(site('signed_in'))).toBe('Signed in');
  // Whatever the status under it, a paused site says that it is paused and who stopped.
  for (const status of STATUSES) {
    expect(statusLine(site(status, true))).toBe('Paused. Persona hit a problem on this site and stopped reading it.');
  }
  // A sign-in the app asked for: on its way, not finished, failed.
  expect(statusLine(site('new'))).toBe('Signing you in. This can take a few minutes.');
  expect(statusLine(site('signin_retry'))).toBe('The sign-in did not finish. You can try again.');
  expect(statusLine(site('signin_failed'))).toBe('Persona could not sign in to this site.');
  expect(statusLine(site('needs_sign_in'))).toBe('Persona was signed out of this site.');
});

test('a sign-in can be asked for on a site that is not connected or whose sign-in did not finish', () => {
  expect(connectLabel(site('not_connected'))).toBe('Connect Amazon');
  expect(connectLabel(site('signin_retry'))).toBe('Try Amazon again');
  expect(connectLabel(site('needs_sign_in'))).toBe('Sign in to Amazon again');
  for (const status of ['new', 'signin_failed', 'signed_in', 'unknown'] as const) {
    expect(connectLabel(site(status))).toBeNull();
  }
  // A paused site waits for a founder: nothing can be asked for.
  for (const status of STATUSES) expect(connectLabel(site(status, true))).toBeNull();
});

test('a sign-in is on its way while a site is new and not paused', () => {
  expect(signingIn([site('signed_in'), site('new')])).toBe(true);
  expect(signingIn([site('new', true)])).toBe(false);
  expect(signingIn(STATUSES.filter((status) => status !== 'new').map((status) => site(status)))).toBe(false);
  expect(signingIn([])).toBe(false);
});

test('every refusal has its own sentence and none is a backend message', () => {
  const codes = ['sign_in_first', 'not_approved', 'site_stopped', 'one_dream_a_day', 'dream_needs_google', 'offline', 'unknown'] as const;
  const lines = codes.map(errorLine);
  expect(new Set(lines).size).toBe(codes.length);
  for (const line of lines) {
    expect(line).not.toMatch(/app_|jwt|permission|exception|_/i);
    expect(line.endsWith('.')).toBe(true);
  }
});

test('the two refusals about dreaming say what is so', () => {
  expect(errorLine('one_dream_a_day')).toBe('One dream a day. The next can start 24 hours after the last one began.');
  expect(errorLine('dream_needs_google')).toBe('Dreaming needs your Google account. Connect Google first.');
});

test('a moment is written in the phone\'s own time', () => {
  const local = new Date(2026, 11, 12, 21, 5); // 12 December 2026, 9:05 pm on this machine
  expect(when(local.toISOString())).toBe('12 Dec, 9:05 pm');
  expect(when(new Date(2026, 0, 3, 0, 30).toISOString())).toBe('3 Jan, 12:30 am');
  expect(when(new Date(2026, 0, 3, 12, 0).toISOString())).toBe('3 Jan, 12:00 pm');
  expect(when(null)).toBe('');
  expect(when('not a date')).toBe('');
});

test('the dream card says what is happening', () => {
  expect(dreamLines(null)).toEqual({
    title: 'No dream yet',
    detail: 'In a dream, Persona reads your sites to learn how you do things. It takes about a day.',
  });
  // An open dream has one sentence, the same one the dreaming screen shows.
  const running = dream({ startedAt: new Date(2026, 11, 12, 21, 5).toISOString() });
  expect(dreamLines(running)).toEqual({ title: 'Dreaming', detail: '1 of 2 sites read. You can close the app.' });
  expect(dreamLines(running).detail).toBe(dreamProgress(running));
  expect(dreamLines(dream({ sites: 1, sitesRead: 0 })).detail).toBe('0 of 1 site read. You can close the app.');
  const done = dreamLines(dream({ status: 'finished', finishedAt: new Date(2026, 11, 13, 8, 0).toISOString(), sitesRead: 2 }));
  expect(done).toEqual({ title: 'Last dream finished', detail: '13 Dec, 8:00 am. 2 of 2 sites read.' });
  expect(dreamLines(dream({ status: 'stopped' })).title).toBe('Last dream stopped early');
  expect(dreamLines(dream({ status: 'unknown' })).title).toBe('Dream status not known');
});

test('a dream can be started only with Google connected and no dream running', () => {
  expect(canStartDream(null, true)).toBe(true);
  expect(canStartDream(dream({ status: 'finished' }), true)).toBe(true);
  expect(canStartDream(dream({ status: 'stopped' }), true)).toBe(true);
  expect(canStartDream(dream({ status: 'open' }), true)).toBe(false);
  // Without Google there is no dream, whatever else is so.
  expect(canStartDream(null, false)).toBe(false);
  expect(canStartDream(dream({ status: 'finished' }), false)).toBe(false);
});

test('the time an open dream still has is counted as a day from its start', () => {
  const start = Date.UTC(2026, 11, 14, 20, 0, 0);
  const open = dream({ startedAt: new Date(start).toISOString() });
  const after = (ms: number) => dreamEnds(open, start + ms);
  const MIN = 60_000;
  const HOUR = 60 * MIN;
  expect(after(0)).toBe('Ends in about 24 h');
  expect(after(1)).toBe('Ends in about 24 h');
  expect(after(MIN)).toBe('Ends in about 23 h 59 min');
  expect(after(HOUR)).toBe('Ends in about 23 h');
  expect(after(23 * HOUR + 30 * MIN)).toBe('Ends in about 30 min');
  expect(after(24 * HOUR - 30_000)).toBe('Ends in about 1 min');
  expect(after(24 * HOUR - 1)).toBe('Ends in about 1 min');
  // Past the day it does not count below nothing, and does not say it is over.
  expect(after(24 * HOUR)).toBe('Taking longer than a day. Still dreaming.');
  expect(after(30 * HOUR)).toBe('Taking longer than a day. Still dreaming.');
  // A phone whose clock is behind the backend's never shows more than a day.
  expect(after(-2 * HOUR)).toBe('Ends in about 24 h');
});

test('a dream whose start is not known gives no time left', () => {
  expect(dreamEnds(dream({ startedAt: null }), Date.now())).toBe('This takes about a day.');
  expect(dreamEnds(dream({ startedAt: 'not a date' }), Date.now())).toBe('This takes about a day.');
});

test('what an open dream has read is said with the right word for one site', () => {
  expect(dreamProgress(dream({ sites: 1, sitesRead: 0 }))).toBe('0 of 1 site read. You can close the app.');
  expect(dreamProgress(dream({ sites: 3, sitesRead: 2 }))).toBe('2 of 3 sites read. You can close the app.');
  // A dream with no site reads the accounts: no count of sites is given, running or ended.
  expect(dreamProgress(dream({ sites: 0, sitesRead: 0 }))).toBe('Reading your accounts. You can close the app.');
  expect(dreamLines(dream({ status: 'finished', sites: 0, sitesRead: 0, finishedAt: '2026-12-13T08:00:00' }))).toEqual({
    title: 'Last dream finished', detail: '13 Dec, 8:00 am.',
  });
  expect(dreamLines(dream({ status: 'stopped', sites: 0, sitesRead: 0 }))).toEqual({ title: 'Last dream stopped early', detail: '' });
});

test('for a screen reader the time left is written out in words, one hour and one minute in the singular', () => {
  const start = Date.UTC(2026, 11, 14, 20, 0, 0);
  const open = dream({ startedAt: new Date(start).toISOString() });
  const MIN = 60_000;
  const HOUR = 60 * MIN;
  /** What is shown and what is said, with this much of the day left. */
  const left = (ms: number) => [dreamEnds(open, start + 24 * HOUR - ms), dreamEndsSpoken(open, start + 24 * HOUR - ms)];
  expect(left(24 * HOUR)).toEqual(['Ends in about 24 h', 'Ends in about 24 hours']);
  expect(left(23 * HOUR + 59 * MIN)).toEqual(['Ends in about 23 h 59 min', 'Ends in about 23 hours 59 minutes']);
  expect(left(21 * HOUR + 21 * MIN)).toEqual(['Ends in about 21 h 21 min', 'Ends in about 21 hours 21 minutes']);
  expect(left(11 * HOUR + MIN)).toEqual(['Ends in about 11 h 1 min', 'Ends in about 11 hours 1 minute']);
  expect(left(HOUR + 11 * MIN)).toEqual(['Ends in about 1 h 11 min', 'Ends in about 1 hour 11 minutes']);
  expect(left(HOUR + MIN)).toEqual(['Ends in about 1 h 1 min', 'Ends in about 1 hour 1 minute']);
  expect(left(HOUR)).toEqual(['Ends in about 1 h', 'Ends in about 1 hour']);
  expect(left(30 * MIN)).toEqual(['Ends in about 30 min', 'Ends in about 30 minutes']);
  expect(left(MIN)).toEqual(['Ends in about 1 min', 'Ends in about 1 minute']);
});

test('a sentence with no time in it is said as it is shown', () => {
  const start = Date.UTC(2026, 11, 14, 20, 0, 0);
  const late = dream({ startedAt: new Date(start).toISOString() });
  expect(dreamEndsSpoken(late, start + 30 * 60 * 60_000)).toBe('Taking longer than a day. Still dreaming.');
  expect(dreamEndsSpoken(dream({ startedAt: null }), Date.now())).toBe('This takes about a day.');
  expect(dreamEndsSpoken(dream({ startedAt: 'not a date' }), Date.now())).toBe('This takes about a day.');
});

// -- Google (step Z) ---------------------------------------------------------------------

test('what is said about Google is what is true today', () => {
  const { errorLine, googleLabel, googleLine } = jest.requireActual('../src/words') as typeof import('../src/words');
  expect(googleLine({ status: 'not_connected', email: null })).toBe(
    'Not connected. Google will ask to let Persona read your calendar and your mail.',
  );
  expect(googleLine({ status: 'connected', email: 'ada@example.com' })).toBe('Connected as ada@example.com.');
  expect(googleLine({ status: 'connected', email: null })).toBe('Connected.');
  expect(googleLine({ status: 'needs_sign_in', email: 'ada@example.com' })).toContain('Connect again');
  expect(googleLine({ status: 'unknown', email: null })).toBe('Status not known. Update the app.');
  expect(googleLabel({ status: 'not_connected', email: null })).toBe('Connect Google');
  expect(googleLabel({ status: 'needs_sign_in', email: null })).toBe('Connect Google again');
  expect(googleLabel({ status: 'connected', email: 'ada@example.com' })).toBeNull();
  expect(googleLabel({ status: 'unknown', email: null })).toBeNull();
  expect(errorLine('google_failed')).toBe('Google did not connect. Try again.');
});

test('what is said about the bank is what is true today', () => {
  const { bankLabel, bankLine, errorLine } = jest.requireActual('../src/words') as typeof import('../src/words');
  expect(bankLine({ status: 'not_connected', name: null })).toBe(
    'Not connected. You pick your bank and sign in on a page made by Plaid. Persona reads what you bought and never sees your password.',
  );
  expect(bankLine({ status: 'connected', name: 'First Platypus Bank' })).toBe('Connected to First Platypus Bank.');
  expect(bankLine({ status: 'connected', name: null })).toBe('Connected.');
  expect(bankLine({ status: 'unknown', name: null })).toBe('Status not known. Update the app.');
  expect(bankLabel({ status: 'not_connected', name: null })).toBe('Connect a bank');
  expect(bankLabel({ status: 'connected', name: null })).toBeNull();
  expect(bankLabel({ status: 'unknown', name: null })).toBeNull();
  expect(errorLine('bank_failed')).toBe('The bank did not connect. Try again.');
});

test('a button at the end of a row shows the few words the row does not already say', () => {
  expect(briefLabel('Connect Google')).toBe('Connect');
  expect(briefLabel('Connect a bank')).toBe('Connect');
  expect(briefLabel('Connect Google again')).toBe('Connect again');
  expect(briefLabel('Connect Practice store')).toBe('Connect');
  expect(briefLabel('Sign in to Practice store again')).toBe('Sign in again');
  expect(briefLabel('Try Amazon again')).toBe('Try again');
  // Anything else is shown as it is.
  expect(briefLabel('Start dreaming')).toBe('Start dreaming');
});
