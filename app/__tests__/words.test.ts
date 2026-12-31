import type { Dream, Site, Stored } from '../src/door';
import {
  briefLabel, canStartDream, codeLines, codesWanted, connectLabel, dreamLines, dreamNow, dreamSteps, errorLine, importLabel, moreSitesLabel, needYou, nextLine, putAsideLine, sortingLine, storedLine, pageComingLine, pageLines, pagesWaiting, signingIn, siteName, statusLine,
  welcomeLines, when,
} from '../src/words';

const site = (status: Site['status'], paused = false): Site => ({ site: 'amazon', status, paused });
const dream = (more: Partial<Dream>): Dream => ({ status: 'open', startedAt: null, finishedAt: null, sites: 2, sitesRead: 1, itemsKept: 0, reads: [], kept: null, ...more });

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
  // A site out of a password file is its own domain, and needs no line in the app.
  expect(siteName('hulu.com')).toBe('hulu.com');
});

const told: Stored = { saved: 9, sites: 7, waiting: 0, givenUp: false, unsaid: 0, next: 0, again: 0 };

test('the password import says how many sites it signs in to, what more there is, and what it left alone', () => {
  expect([importLabel([]), importLabel(['hulu.com']), importLabel(['hulu.com', 'etsy.com'])]).toEqual([
    'Sign in', 'Sign in to hulu.com', 'Sign in to 2 sites',
  ]);
  expect([moreSitesLabel(1), moreSitesLabel(14)]).toEqual(['Show 1 more site', 'Show 14 more sites']);
  expect([putAsideLine(1), putAsideLine(12)]).toEqual([
    '1 other site is never signed in to, such as those of banks and mail.', '12 other sites are never signed in to, such as those of banks and mail.',
  ]);
  expect(storedLine(1, null)).toBe('1 login is stored, encrypted. Code types a login only on its own site.');
  expect(storedLine(212, 0)).not.toMatch(/left out/);
  expect(storedLine(212, 14)).toMatch(/^212 logins are stored, encrypted\. .* 14 rows of the file were left out: .*Google, YouTube and GitHub/);
  expect(sortingLine({ ...told, waiting: 3 })).toBe('The AI has looked through 4 of 7 sites.');
  expect(sortingLine({ ...told, waiting: 1, givenUp: true })).toBe('The AI gave no answer for 1 site.');
});

test('the card says what the next start signs in to', () => {
  expect(nextLine({ ...told, waiting: 3 })).toBe('You can start dreaming now. Persona signs in to the sites the AI finds worth reading.');
  expect(nextLine({ ...told, next: 1 })).toBe('When you start dreaming, Persona signs in to 1 new site by itself.');
  expect(nextLine({ ...told, waiting: 1, givenUp: true, next: 4 })).toBe('When you start dreaming, Persona signs in to 4 new sites by itself.');
  expect(nextLine(told)).toBe('Persona has tried every site worth reading that has a login of yours.');
});

test('a site that needs the user says so and takes one tap', () => {
  const site: Site = { site: 'hulu.com', status: 'needs_you', paused: false };
  expect(statusLine(site)).toBe('This site wants you: a puzzle, a code or a question. Sign in to finish.');
  expect(connectLabel(site)).toBe('Sign in to hulu.com');
  expect(needYou([site, { ...site, paused: true }, { ...site, status: 'signin_retry' }])).toEqual([site]);
});

test('a sign-in that found no history is no failure, and can be asked for again', () => {
  const site: Site = { site: 'hulu.com', status: 'nothing_found', paused: false };
  expect(statusLine(site)).toBe('Signed in, and found no history to read. Nothing was kept.');
  expect(connectLabel(site)).toBe('Try hulu.com again');
});

test('while several sign-ins are on their way the user is told how long that takes, and not every name', () => {
  const [one, two]: Site[] = ['hulu.com', 'etsy.com'].map((site) => ({ site, status: 'new', paused: false }));
  expect(pageComingLine([one])).toMatch(/^If hulu\.com's own sign-in page opens, finish signing in there\./);
  expect(pageComingLine([one, two])).toMatch(/^Persona signs in to 2 sites, one after another\. That takes a few minutes for each\./);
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
  const codes = ['sign_in_first', 'not_approved', 'site_stopped', 'one_dream_a_day', 'google_first', 'code_not_taken', 'signin_page_gone', 'offline', 'unknown'] as const;
  const lines = codes.map(errorLine);
  expect(new Set(lines).size).toBe(codes.length);
  for (const line of lines) {
    expect(line).not.toMatch(/app_|jwt|permission|exception|_/i);
    expect(line.endsWith('.')).toBe(true);
  }
});

test('a site that waits for a code says so, and only while its sign-in runs', () => {
  const waiting: Site = { site: 'bestbuy', status: 'new', paused: false, codeWanted: true };
  expect(statusLine(waiting)).toBe('Best Buy sent you a code. Enter it above.');
  expect(codeLines(waiting)).toEqual({
    title: 'Best Buy sent you a code',
    detail: 'Enter it within three minutes. Persona types it once to finish signing in to Best Buy.',
    field: 'Code from Best Buy',
  });
  expect(statusLine({ ...waiting, codeWanted: false })).toBe('Signing you in. This can take a few minutes.');
  // A paused site, and one whose sign-in is over, ask for nothing.
  const sites: Site[] = [waiting, { ...waiting, site: 'ebay', paused: true }, { ...waiting, site: 'target', status: 'signed_in' }, site('new')];
  expect(codesWanted(sites)).toEqual([waiting]);
  expect(statusLine(sites[1])).toMatch(/^Paused\./);
  expect(statusLine(sites[2])).toBe('Signed in');
});

test('a site whose own sign-in page waits says so, and says what Persona does not keep', () => {
  const waiting: Site = { site: 'bestbuy', status: 'new', paused: false, viewWanted: true };
  expect(statusLine(waiting)).toBe('Waiting for you to sign in to Best Buy. Use the button above.');
  expect(pageLines(waiting)).toEqual({
    title: 'Sign in to Best Buy',
    detail: "Best Buy's own sign-in page waits for you for seven minutes. Sign in there, or finish what it still asks. If the keyboard does not come up when you tap a field, close the page and open it again. Nothing is lost. You can also close it to get a code. When Best Buy shows you signed in, close it and tap \"I'm signed in\". If Best Buy mails you a code, Persona fills it in from your connected Google mail and you send it. A code sent to your phone is yours to type. Persona keeps nothing you type there.",
    button: 'Open Best Buy',
  });
  const sites: Site[] = [waiting, { ...waiting, site: 'ebay', paused: true }, { ...waiting, site: 'target', status: 'signed_in' }, site('new')];
  expect(pagesWaiting(sites)).toEqual([waiting]);
  // A sign-in that did not finish is the user's to ask again.
  expect(connectLabel({ site: 'bestbuy', status: 'signin_retry', paused: false })).toBe('Try Best Buy again');
});

test('the two refusals about dreaming say what is so', () => {
  expect(errorLine('one_dream_a_day')).toBe('One dream a day. The next can start 24 hours after the last one began.');
  expect(errorLine('google_first')).toBe('Connect Google first.');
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
    detail: 'In a dream, Persona reads your calendar, your receipts and your accounts to learn how you do things. You do nothing.',
  });
  // An open dream has one sentence, the same one the dreaming screen shows.
  const running = dream({ startedAt: new Date(2026, 11, 12, 21, 5).toISOString() });
  expect(dreamLines(running)).toEqual({ title: 'Dreaming', detail: 'Reading your sites.' });
  expect(dreamLines(running).detail).toBe(dreamNow(running));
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

const READS = (calendar: string, mail: string, bank: string, traits: string) =>
  [['calendar', calendar], ['mail', mail], ['bank', bank], ['traits', traits]].map(([name, state]) => ({ name, state })) as Dream['reads'];

test('an open dream says in one sentence what it is doing now', () => {
  // Nobody has taken it yet: the pipeline looks every two minutes.
  expect(dreamNow(dream({ sites: 1, sitesRead: 0 }))).toBe('Starting in a minute or two.');
  expect(dreamNow(dream({ sites: 0, sitesRead: 0 }))).toBe('Starting in a minute or two.');
  // Taken, with sites still to read.
  expect(dreamNow(dream({ sites: 2, sitesRead: 1 }))).toBe('Reading your sites.');
  expect(dreamNow(dream({ sites: 2, sitesRead: 0, reads: READS('waiting', 'waiting', 'waiting', 'waiting') }))).toBe('Reading your sites.');
  // Each read has its own sentence, and the one that runs is the one said.
  expect(dreamNow(dream({ reads: READS('running', 'waiting', 'waiting', 'waiting') }))).toBe('Reading your calendar.');
  expect(dreamNow(dream({ reads: READS('done', 'running', 'waiting', 'waiting') }))).toBe('Reading the receipts in your mail.');
  expect(dreamNow(dream({ reads: READS('done', 'done', 'running', 'waiting') }))).toBe('Reading what you bought through your bank.');
  expect(dreamNow(dream({ reads: READS('done', 'done', 'failed', 'running') }))).toBe('Working out what it learned.');
  // Between two reads, and after the last.
  expect(dreamNow(dream({ sites: 1, sitesRead: 1, reads: READS('done', 'waiting', 'waiting', 'waiting') }))).toBe('Reading your accounts.');
  expect(dreamNow(dream({ sites: 0, sitesRead: 0, reads: READS('done', 'done', 'done', 'done') }))).toBe('Finishing.');
});

test('the steps of a dream come in the order they run, each with where it stands', () => {
  const kept = { calendarEvents: 224, mailPurchases: 7, bankPurchases: 1, siteItems: 3, traits: 29 };
  const all = dream({ status: 'finished', sites: 2, sitesRead: 2, reads: READS('done', 'done', 'done', 'done'), kept });
  expect(dreamSteps(all, true)).toEqual([
    { key: 'sites', label: 'Your sites', state: 'done', detail: '2 of 2 read' },
    { key: 'calendar', label: 'Calendar', state: 'done', detail: '224 events' },
    { key: 'mail', label: 'Mail receipts', state: 'done', detail: '7 new' },
    { key: 'bank', label: 'Bank', state: 'done', detail: '1 new' },
    { key: 'traits', label: 'What it learned', state: 'done', detail: '29 traits' },
  ]);
  // One of a thing is said in the singular, and a count that is missing is not made up.
  const one = dream({ sites: 0, sitesRead: 0, reads: READS('done', 'done', 'done', 'done'), kept: { ...kept, calendarEvents: 1, traits: 1 } });
  expect(dreamSteps(one, true).map((step) => step.detail)).toEqual(['1 event', '7 new', '1 new', '1 trait']);
  const none = dream({ sites: 0, sitesRead: 0, reads: READS('done', 'done', 'done', 'done'), kept: { ...kept, calendarEvents: null, traits: null } });
  expect(dreamSteps(none, true).map((step) => step.detail)).toEqual(['Done', '7 new', '1 new', 'Done']);
  expect(dreamSteps(dream({ sites: 0, sitesRead: 0, reads: READS('done', 'done', 'done', 'done') }), true).map((step) => step.detail)).toEqual(['Done', 'Done', 'Done', 'Done']);
  // A step that has not ended well says so in words, and gives no number.
  const mixed = dream({ sites: 0, sitesRead: 0, reads: READS('running', 'waiting', 'failed', 'skipped'), kept });
  expect(dreamSteps(mixed, true).map((step) => `${step.label}: ${step.detail}`)).toEqual([
    'Calendar: Reading now', 'Mail receipts: Waiting', 'Bank: Could not be read', 'What it learned: Skipped',
  ]);
});

test('the bank is no step for someone with no bank, and a dream with no site has no step for sites', () => {
  const reads = READS('done', 'done', 'failed', 'done');
  expect(dreamSteps(dream({ sites: 0, sitesRead: 0, reads }), false).map((step) => step.key)).toEqual(['calendar', 'mail', 'traits']);
  expect(dreamSteps(dream({ sites: 0, sitesRead: 0, reads }), true).map((step) => step.key)).toEqual(['calendar', 'mail', 'bank', 'traits']);
  // The sites are over once a read has begun. One that was not read by then wears no
  // tick: the step says how many were read and is marked as not read through.
  const early = dream({ status: 'stopped', sites: 2, sitesRead: 1, reads });
  expect(dreamSteps(early, false)[0]).toEqual({ key: 'sites', label: 'Your sites', state: 'failed', detail: '1 of 2 read' });
  expect(dreamSteps(dream({ sites: 1, sitesRead: 0, reads: READS('running', 'waiting', 'waiting', 'waiting') }), false)[0].state).toBe('failed');
  expect(dreamSteps(dream({ sites: 2, sitesRead: 2, reads }), false)[0].state).toBe('done');
  const reading = dream({ sites: 2, sitesRead: 1, reads: READS('waiting', 'waiting', 'waiting', 'waiting') });
  expect(dreamSteps(reading, false)[0]).toEqual({ key: 'sites', label: 'Your sites', state: 'running', detail: '1 of 2 read' });
  // Before the pipeline has taken a dream, and for a dream from before its reads were
  // told, there is no step to show.
  expect(dreamSteps(dream({ sites: 2, sitesRead: 1 }), true)).toEqual([]);
  expect(dreamSteps(dream({ sites: 2, sitesRead: 0 }), true)).toEqual([]);
  expect(dreamSteps(dream({ sites: 0, sitesRead: 0 }), true)).toEqual([]);
});

test('a dream that ended says when, and its count of sites only when it has no steps to say it', () => {
  expect(dreamLines(dream({ status: 'finished', sites: 0, sitesRead: 0, finishedAt: '2026-12-13T08:00:00' }))).toEqual({
    title: 'Last dream finished', detail: '13 Dec, 8:00 am.',
  });
  expect(dreamLines(dream({ status: 'stopped', sites: 0, sitesRead: 0 }))).toEqual({ title: 'Last dream stopped early', detail: '' });
  const told = dream({ status: 'finished', sites: 2, sitesRead: 2, finishedAt: '2026-12-13T08:00:00', reads: READS('done', 'done', 'done', 'done') });
  expect(dreamLines(told).detail).toBe('13 Dec, 8:00 am.');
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

test('what is said about GitHub is what is true today', () => {
  const { githubLabel, githubLine } = jest.requireActual('../src/words') as typeof import('../src/words');
  expect(githubLine({ status: 'not_connected', login: null })).toBe(
    'Not connected. You sign in on GitHub\u2019s own page. Persona reads your public projects and stars, and cannot change anything.',
  );
  expect(githubLine({ status: 'connected', login: 'made-up-login' })).toBe('Connected as made-up-login.');
  expect(githubLine({ status: 'connected', login: null })).toBe('Connected.');
  expect(githubLine({ status: 'needs_sign_in', login: 'made-up-login' })).toContain('Connect again');
  expect(githubLine({ status: 'unknown', login: null })).toBe('Status not known. Update the app.');
  expect(githubLabel({ status: 'not_connected', login: null })).toBe('Connect GitHub');
  expect(githubLabel({ status: 'needs_sign_in', login: null })).toBe('Connect GitHub again');
  expect(githubLabel({ status: 'connected', login: null })).toBeNull();
  expect(githubLabel({ status: 'unknown', login: null })).toBeNull();
  expect(errorLine('github_failed')).toBe('GitHub did not connect. Try again.');
});

test('GitHub is a step of a dream for someone who connected it, and no step for anyone else', () => {
  const reads: Dream['reads'] = [{ name: 'calendar', state: 'done' }, { name: 'github', state: 'done' }, { name: 'traits', state: 'waiting' }];
  const kept = { calendarEvents: 2, mailPurchases: 0, bankPurchases: 0, githubItems: 46, siteItems: 0, traits: null };
  const read = dream({ sites: 0, sitesRead: 0, reads, kept });
  expect(dreamSteps(read, false, true)[1]).toEqual({ key: 'github', label: 'GitHub', state: 'done', detail: '46 new' });
  expect(dreamSteps(read, false).map((step) => step.key)).toEqual(['calendar', 'traits']);
  expect(dreamSteps(dream({ ...read, kept: { ...kept, githubItems: undefined } }), false, true)[1].detail).toBe('Done');
  expect(dreamNow(dream({ reads: [{ name: 'github', state: 'running' }] }))).toBe('Reading your projects and stars on GitHub.');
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
