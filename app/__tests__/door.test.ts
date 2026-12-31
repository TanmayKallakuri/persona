import { codeOf, DoorError, makeDoor, MAX_HISTORY, MAX_LOGINS, MAX_MESSAGE, parseState, signinCodeOf, type DoorFunction } from '../src/door';

const STATE = {
  sites: [
    { site: 'amazon', status: 'signed_in', paused: false },
    { site: 'ebay', status: 'needs_sign_in', paused: true },
  ],
  dream: { status: 'open', started_at: '2026-12-12T20:00:00+00:00', finished_at: null, sites: 2, sites_read: 1 },
};

function doorWith(answer: (name: DoorFunction, args?: Record<string, unknown>) => unknown) {
  const calls: [DoorFunction, Record<string, unknown> | undefined][] = [];
  const door = makeDoor(async (name, args) => {
    calls.push([name, args]);
    const reply = answer(name, args);
    if (reply instanceof Error) throw reply;
    return reply as { data: unknown; error: { message?: string; code?: string } | null; status?: number };
  });
  return { door, calls };
}

async function codeFrom(promise: Promise<unknown>): Promise<string> {
  try {
    await promise;
  } catch (error) {
    expect(error).toBeInstanceOf(DoorError);
    return (error as DoorError).code;
  }
  return 'no error';
}

describe('parseState', () => {
  test('reads the sites and the dream', () => {
    expect(parseState(STATE)).toEqual({
      sites: [
        { site: 'amazon', status: 'signed_in', paused: false },
        { site: 'ebay', status: 'needs_sign_in', paused: true },
      ],
      dream: { status: 'open', startedAt: '2026-12-12T20:00:00+00:00', finishedAt: null, sites: 2, sitesRead: 1, itemsKept: 0, reads: [], kept: null },
      name: null, google: { status: 'not_connected', email: null }, bank: { status: 'not_connected', name: null },
      testing: false,
    });
  });

  test('reads the bank by its name and nothing else', () => {
    const bank = (value: unknown) => parseState({ sites: [], bank: value }).bank;
    expect(bank({ status: 'connected', name: 'First Platypus Bank', access_token: 'x', item_id: 'y' })).toEqual({ status: 'connected', name: 'First Platypus Bank' });
    expect(bank({ status: 'not_connected' })).toEqual({ status: 'not_connected', name: null });
    expect(bank(undefined)).toEqual({ status: 'not_connected', name: null });
    expect(bank({ status: 'pending', name: 'x'.repeat(61) })).toEqual({ status: 'unknown', name: null });
  });

  test('reads the name a site showed and what the dream kept', () => {
    const state = parseState({
      sites: [],
      name: '  Jane \n  Doe ',
      dream: { status: 'finished', started_at: null, finished_at: null, sites: 1, sites_read: 1, items_kept: 12 },
    });
    expect(state.name).toBe('Jane Doe');
    expect(state.dream?.itemsKept).toBe(12);
  });

  test('what is not a short line of text is no name, and what is not a count is none kept', () => {
    for (const name of [undefined, null, 7, '', '   ', 'x'.repeat(61), 'Jane\u0007Doe', ['Jane'], { first: 'Jane' }]) {
      expect(parseState({ sites: [], name }).name).toBeNull();
    }
    expect(parseState({ sites: [], name: 'x'.repeat(60) }).name).toBe('x'.repeat(60));
    for (const kept of [undefined, null, -1, 1.5, '12', [12]]) {
      expect(parseState({ sites: [], dream: { status: 'finished', sites: 1, sites_read: 1, items_kept: kept } }).dream?.itemsKept).toBe(0);
    }
  });

  test('no dream is null', () => {
    expect(parseState({ sites: [], dream: null })).toEqual({ sites: [], dream: null, name: null, google: { status: 'not_connected', email: null }, bank: { status: 'not_connected', name: null }, testing: false });
    expect(parseState({ sites: [] })).toEqual({ sites: [], dream: null, name: null, google: { status: 'not_connected', email: null }, bank: { status: 'not_connected', name: null }, testing: false });
  });

  test('a status the app does not know is unknown, not an error', () => {
    const state = parseState({
      sites: [{ site: 'amazon', status: 'on_holiday', paused: 'yes' }],
      dream: { status: 'napping', started_at: 'soon', finished_at: 7, sites: -1, sites_read: 1.5 },
    });
    expect(state.sites).toEqual([{ site: 'amazon', status: 'unknown', paused: false }]);
    expect(state.dream).toEqual({ status: 'unknown', startedAt: null, finishedAt: null, sites: 0, sitesRead: 0, itemsKept: 0, reads: [], kept: null });
  });

  test('a time with more digits than a phone reads is cut, and more sites read than there are is not shown', () => {
    const state = parseState({
      sites: [],
      dream: { status: 'finished', started_at: '2026-12-12T20:00:00.123456+00:00', finished_at: '2026-12-13T08:00:00.9+00:00', sites: 2, sites_read: 9 },
    });
    expect(state.dream).toEqual({
      status: 'finished', startedAt: '2026-12-12T20:00:00.123+00:00', finishedAt: '2026-12-13T08:00:00.9+00:00', sites: 2, sitesRead: 2, itemsKept: 0,
      reads: [], kept: null,
    });
  });

  test('the reads of a dream come in the order given, and what the app does not know is left out', () => {
    const dreamOf = (dream: Record<string, unknown>) => parseState({ sites: [], dream: { status: 'open', sites: 0, sites_read: 0, ...dream } }).dream!;
    const told = dreamOf({
      reads: [
        { name: 'calendar', state: 'done' }, { name: 'mail', state: 'running' }, { name: 'bank', state: 'waiting' },
        { name: 'traits', state: 'waiting' },
      ],
      kept: { calendar_events: 224, mail_purchases: 7, bank_purchases: 0, site_items: 3, traits: null },
    });
    expect(told.reads).toEqual([
      { name: 'calendar', state: 'done' }, { name: 'mail', state: 'running' }, { name: 'bank', state: 'waiting' },
      { name: 'traits', state: 'waiting' },
    ]);
    expect(told.kept).toEqual({ calendarEvents: 224, mailPurchases: 7, bankPurchases: 0, siteItems: 3, traits: null });
    // A read or a state from a newer backend, a read named twice, and what is no read at all.
    const odd = dreamOf({
      reads: [
        { name: 'photos', state: 'done' }, { name: 'mail', state: 'paused' }, { name: 'bank', state: 'failed' },
        { name: 'bank', state: 'done' }, 'traits', null, { name: 'traits' }, { name: 'traits', state: 'skipped' },
      ],
    });
    expect(odd.reads).toEqual([{ name: 'bank', state: 'failed' }, { name: 'traits', state: 'skipped' }]);
    for (const reads of [undefined, null, 'calendar', {}, 7]) expect(dreamOf({ reads }).reads).toEqual([]);
    // A count that is no count is nothing, and never a number that was not sent.
    expect(dreamOf({ kept: { calendar_events: -1, mail_purchases: '7', bank_purchases: 1.5, traits: 29 } }).kept).toEqual({
      calendarEvents: null, mailPurchases: 0, bankPurchases: 0, siteItems: 0, traits: 29,
    });
    for (const kept of [undefined, null, 'x', 7]) expect(dreamOf({ kept }).kept).toBeNull();
  });

  test('every status the backend reports is known, and any other is read as unknown', () => {
    const known = ['not_connected', 'new', 'signin_retry', 'signin_failed', 'signed_in', 'needs_sign_in'];
    const state = parseState({ sites: [...known, 'signing_in', '', 7].map((status, at) => ({ site: `shop${at}`, status })) });
    expect(state.sites.map((entry) => entry.status)).toEqual([...known, 'unknown', 'unknown', 'unknown']);
  });

  test('an entry that is no site is left out', () => {
    const state = parseState({
      sites: [null, 'amazon', { status: 'signed_in' }, { site: 'Bad Key!' }, { site: '<b>x</b>' }, { site: 'ebay', status: 'new' }],
    });
    expect(state.sites).toEqual([{ site: 'ebay', status: 'new', paused: false }]);
  });

  test('a reply that is no state is an error', () => {
    for (const reply of [null, undefined, 'text', 7, [], {}, { sites: 'none' }]) {
      expect(() => parseState(reply)).toThrow(DoorError);
    }
  });
});

describe('codeOf', () => {
  test('knows each refusal of the backend', () => {
    expect(codeOf('sign in first')).toBe('sign_in_first');
    expect(codeOf('the site is not approved for a signed-in read')).toBe('not_approved');
    expect(codeOf('this site is stopped')).toBe('site_stopped');
    expect(codeOf('a dream was started less than a day ago')).toBe('one_dream_a_day');
    expect(codeOf('google is not connected')).toBe('google_first');
    // The backend's older refusal is no longer one the app names.
    expect(codeOf('no site is signed in')).toBe('unknown');
    expect(codeOf('TypeError: Network request failed')).toBe('offline');
  });

  test('knows a call that came with no usable sign-in by the status and the code of the reply', () => {
    // 401: no token, or one the backend did not take.
    expect(codeOf('permission denied for function app_state', '42501', 401)).toBe('sign_in_first');
    expect(codeOf('JWT expired', 'PGRST301', 401)).toBe('sign_in_first');
    expect(codeOf('text in some other wording', undefined, 401)).toBe('sign_in_first');
    for (const code of ['PGRST301', 'PGRST302', 'PGRST303']) {
      expect(codeOf('text in some other wording', code)).toBe('sign_in_first');
    }
    // A raised refusal has the code P0001 and is told apart by its words.
    expect(codeOf('google is not connected', 'P0001', 400)).toBe('google_first');
    expect(codeOf('something else', 'P0001', 400)).toBe('unknown');
  });

  test('a signed-in caller who lacks a privilege is our fault, not a sign-in that ended', () => {
    // 403: the token was taken, and the role may not do this.
    expect(codeOf('permission denied for function app_state', '42501', 403)).toBe('unknown');
    expect(codeOf('permission denied for table dreams', '42501', 403)).toBe('unknown');
    // Words alone do not make a refusal a sign-in matter.
    expect(codeOf('permission denied for function app_state', '42501')).toBe('unknown');
    expect(codeOf('JWT secret is missing', 'PGRST300', 500)).toBe('unknown');
    expect(codeOf('something else', 42501, '401')).toBe('unknown');
  });

  test('anything else is unknown', () => {
    for (const message of ['', 'insert or update on table violates foreign key constraint', undefined, 5, null]) {
      expect(codeOf(message)).toBe('unknown');
    }
  });
});

describe('the door', () => {
  test('state calls app_state with nothing', async () => {
    const { door, calls } = doorWith(() => ({ data: STATE, error: null }));
    expect((await door.state()).sites).toHaveLength(2);
    expect(calls).toEqual([['app_state', undefined]]);
  });

  test('connect sends the site and nothing else', async () => {
    const { door, calls } = doorWith(() => ({ data: { site: 'amazon', status: 'new' }, error: null }));
    await door.connect('amazon');
    expect(calls).toEqual([['app_connect', { p_site: 'amazon' }]]);
  });

  test('connect does not call the backend for something that is no site key', async () => {
    const { door, calls } = doorWith(() => ({ data: null, error: null }));
    for (const site of ['', 'Amazon', 'a b', "x'; drop table users", 'a'.repeat(80)]) {
      expect(await codeFrom(door.connect(site))).toBe('not_approved');
    }
    expect(calls).toEqual([]);
  });

  test('skipping a dream asks the backend and gives the new state', async () => {
    const { door, calls } = doorWith(() => ({ data: { ...STATE, testing: true }, error: null }));
    expect((await door.skipDream()).testing).toBe(true);
    expect(calls).toEqual([['app_skip_dream', undefined]]);
  });

  test('an account is a test account only when the backend says so outright', () => {
    expect(parseState(STATE).testing).toBe(false);
    for (const said of ['true', 1, {}, null]) expect(parseState({ ...STATE, testing: said }).testing).toBe(false);
    expect(parseState({ ...STATE, testing: true }).testing).toBe(true);
  });

  test('starting a dream gives the new state', async () => {
    const { door, calls } = doorWith(() => ({ data: STATE, error: null }));
    expect((await door.startDream()).dream?.status).toBe('open');
    await door.startDream(true);
    await door.startDream(false, true);
    await door.startDream(true, true);
    expect(calls).toEqual([
      ['app_start_dream', undefined], ['app_start_dream', { p_ask_me: true }], ['app_start_dream', { p_again: true }],
      ['app_start_dream', { p_ask_me: true, p_again: true }],
    ]);
  });

  test('deleting everything needs the backend to say it is deleted', async () => {
    const { door, calls } = doorWith(() => ({ data: { deleted: true }, error: null }));
    await door.deleteEverything();
    expect(calls).toEqual([['app_delete_everything', undefined]]);
    for (const data of [null, {}, { deleted: 'yes' }, { deleted: false }, 'ok']) {
      const other = doorWith(() => ({ data, error: null }));
      expect(await codeFrom(other.door.deleteEverything())).toBe('unknown');
    }
  });

  test('a reply to a call that was not signed in is that refusal, and one to a caller without the privilege is not', async () => {
    const error = { message: 'permission denied for function app_state', code: '42501' };
    const anon = doorWith(() => ({ data: null, error, status: 401 }));
    expect(await codeFrom(anon.door.state())).toBe('sign_in_first');
    const signedIn = doorWith(() => ({ data: null, error, status: 403 }));
    expect(await codeFrom(signedIn.door.state())).toBe('unknown');
  });

  test('a refusal comes back as its code and never as the backend text', async () => {
    const { door } = doorWith(() => ({ data: null, error: { message: 'a dream was started less than a day ago' } }));
    try {
      await door.startDream();
      throw new Error('no error');
    } catch (error) {
      expect((error as DoorError).code).toBe('one_dream_a_day');
      expect((error as DoorError).message).toBe('one_dream_a_day');
    }
  });

  test('a call that cannot reach the backend is offline', async () => {
    for (const thrown of [new TypeError('Network request failed'), new Error('socket hang up')]) {
      const { door } = doorWith(() => thrown);
      expect(await codeFrom(door.state())).toBe('offline');
    }
  });

  test('a reply that is no state is unknown', async () => {
    const { door } = doorWith(() => ({ data: 'nonsense', error: null }));
    expect(await codeFrom(door.state())).toBe('unknown');
  });
});

// -- Google (step Z) ---------------------------------------------------------------------

describe('Google', () => {
  const STATE = 'ab'.repeat(32);
  const BACK = 'exp://127.0.0.1:8081/--/google';

  test('the state tells the account by its status and its address, and nothing else', () => {
    const google = (value: unknown) => parseState({ sites: [], google: value }).google;
    expect(google({ status: 'connected', email: 'ada@example.com', token: 'x', scopes: ['a'] })).toEqual({
      status: 'connected',
      email: 'ada@example.com',
    });
    expect(google({ status: 'needs_sign_in', email: null })).toEqual({ status: 'needs_sign_in', email: null });
    expect(google({ status: 'not_connected' })).toEqual({ status: 'not_connected', email: null });
    // A backend that does not know Google yet says nothing about it.
    expect(google(undefined)).toEqual({ status: 'not_connected', email: null });
    expect(google(null)).toEqual({ status: 'not_connected', email: null });
    // A status the app does not know, and an address that is none.
    expect(google({ status: 'pending', email: 'ada@example.com' }).status).toBe('unknown');
    for (const email of ['no at sign', 'a@b.co\nsecond line', 'a @b.co', 'x'.repeat(321) + '@b.co', 7, '']) {
      expect(google({ status: 'connected', email }).email).toBeNull();
    }
  });

  test('beginning sends the app\u2019s return address and gives back the state', async () => {
    const rpc = jest.fn(async () => ({ data: { state: STATE }, error: null }));
    await expect(makeDoor(rpc).googleBegin(BACK)).resolves.toBe(STATE);
    expect(rpc).toHaveBeenCalledWith('app_google_begin', { p_return_to: BACK });
  });

  test('a return address that is not the app\u2019s own is never sent', async () => {
    const rpc = jest.fn(async () => ({ data: { state: STATE }, error: null }));
    for (const back of [
      'https://evil.test/', `${BACK}?x=1`, 'exp://127.0.0.1:8081/a b', '', 'exp://127.0.0.1:8081/--/other',
      // A host somebody else could run an app on.
      'exp://evil.test:8081/--/google', 'exp://8.8.8.8:8081/--/google', 'exp://172.32.0.1:8081/--/google',
      'exp://127.0.0.1.evil.test:8081/--/google', 'persona://other', 'persona://google/more',
      'https://evil.test/persona://google', 'xpersona://google', 'aexp://127.0.0.1:8081/--/google',
      // An address on the network: on shared Wi-Fi that can be somebody else's laptop.
      'exp://192.168.1.20:8081/--/google', 'exp://10.0.0.7:8081/--/google', 'exp://172.20.1.1:8081/--/google',
    ]) {
      await expect(makeDoor(rpc).googleBegin(back)).rejects.toMatchObject({ code: 'google_failed' });
    }
    expect(rpc).not.toHaveBeenCalled();
  });

  test('the built app\u2019s address, and Expo Go\u2019s on the machine it runs on, are sent', async () => {
    for (const back of ['persona://google', 'exp://localhost:19000/--/google', 'exp://127.0.0.1:8081/--/google']) {
      const rpc = jest.fn(async () => ({ data: { state: STATE }, error: null }));
      await expect(makeDoor(rpc).googleBegin(back)).resolves.toBe(STATE);
      expect(rpc).toHaveBeenCalledWith('app_google_begin', { p_return_to: back });
    }
  });

  test('a reply that holds no state is a failure', async () => {
    for (const data of [null, {}, { state: 'short' }, { state: STATE.toUpperCase() }, 'x']) {
      const rpc = jest.fn(async () => ({ data, error: null }));
      await expect(makeDoor(rpc).googleBegin(BACK)).rejects.toMatchObject({ code: 'google_failed' });
    }
  });

  test('finishing sends the link code once and says whether the account is connected', async () => {
    const yes = jest.fn(async () => ({ data: { connected: true }, error: null }));
    await expect(makeDoor(yes).googleFinish(STATE)).resolves.toBe(true);
    expect(yes).toHaveBeenCalledWith('app_google_finish', { p_code: STATE });
    for (const data of [{ connected: false }, { connected: 'true' }, null, {}]) {
      const no = jest.fn(async () => ({ data, error: null }));
      await expect(makeDoor(no).googleFinish(STATE)).resolves.toBe(false);
    }
  });

  test('something that is no link code is not sent: a sign-in has one try', async () => {
    const rpc = jest.fn(async () => ({ data: { connected: true }, error: null }));
    for (const code of ['', 'short', STATE.toUpperCase(), `${STATE}0`]) {
      await expect(makeDoor(rpc).googleFinish(code)).resolves.toBe(false);
    }
    expect(rpc).not.toHaveBeenCalled();
  });

  test('a refusal of the backend keeps its own code', async () => {
    const rpc = jest.fn(async () => ({ data: null, error: { message: 'sign in first' }, status: 400 }));
    await expect(makeDoor(rpc).googleBegin(BACK)).rejects.toMatchObject({ code: 'sign_in_first' });
    await expect(makeDoor(rpc).googleFinish(STATE)).rejects.toMatchObject({ code: 'sign_in_first' });
  });
});

describe('a sign-in code', () => {
  test('the state says which site waits for one, and says nothing where none is wanted', () => {
    const state = parseState({
      sites: [
        { site: 'bestbuy', status: 'new', paused: false, code_wanted: true },
        { site: 'ebay', status: 'new', paused: false, code_wanted: false },
        { site: 'target', status: 'new', paused: false, code_wanted: 'true' },
        { site: 'walmart', status: 'signed_in', paused: false },
      ],
      dream: null,
    });
    expect(state.sites.map((site) => site.codeWanted)).toEqual([true, undefined, undefined, undefined]);
  });

  test('the digits are sent once for the site, and the answer says whether it was taken', async () => {
    for (const typed of ['482913', '482 913', '482-913', ' 482913 ']) {
      const yes = jest.fn(async () => ({ data: { taken: true }, error: null }));
      await expect(makeDoor(yes).signinCode('bestbuy', typed)).resolves.toBe(true);
      expect(yes).toHaveBeenCalledTimes(1);
      expect(yes).toHaveBeenCalledWith('app_signin_code', { p_site: 'bestbuy', p_code: '482913' });
    }
    for (const data of [{ taken: false }, { taken: 'true' }, null, {}]) {
      const no = jest.fn(async () => ({ data, error: null }));
      await expect(makeDoor(no).signinCode('bestbuy', '482913')).resolves.toBe(false);
    }
  });

  test('what is no code, or no site, is not sent: a sign-in takes one code', async () => {
    const rpc = jest.fn(async () => ({ data: { taken: true }, error: null }));
    for (const typed of ['', '123', '123456789', 'abcdef', '12ab56', '４８２９１３']) {
      await expect(makeDoor(rpc).signinCode('bestbuy', typed)).resolves.toBe(false);
      expect(signinCodeOf(typed)).toBeNull();
    }
    await expect(makeDoor(rpc).signinCode('Best Buy', '482913')).resolves.toBe(false);
    expect(rpc).not.toHaveBeenCalled();
    expect(signinCodeOf('4829')).toBe('4829');
    expect(signinCodeOf('48291300')).toBe('48291300');
  });

  test('a refusal of the backend keeps its own code', async () => {
    const rpc = jest.fn(async () => ({ data: null, error: { message: 'sign in first' }, status: 400 }));
    await expect(makeDoor(rpc).signinCode('bestbuy', '482913')).rejects.toMatchObject({ code: 'sign_in_first' });
  });
});

describe('the password file', () => {
  const ADA = { username: 'ada@example.com', password: ' made up, "quoted" ', address: 'https://www.hulu.com/login' };
  const ID = '6b0f7f0e-27c5-4a53-8f3c-0c5a1a0c6a11';

  test('its logins go as they are, two hundred in a call, and what the backend left out is counted', async () => {
    const rpc = jest.fn(async (_name: DoorFunction, _args?: Record<string, unknown>) => ({ data: { stored: 1, left_out: 1 }, error: null }));
    const many = Array.from({ length: MAX_LOGINS }, (_, n) => ({ ...ADA, username: `user-${n}`, address: null }));
    expect(await makeDoor(rpc).putLogins([{ site: 'hulu.com', logins: [ADA] }, { site: 'etsy.com', logins: many }])).toBe(2);
    const sent = rpc.mock.calls.map(([name, args]) => [name, (args as { p_logins: unknown[] }).p_logins] as const);
    expect(sent.map(([name, logins]) => [name, logins.length])).toEqual([['app_logins_put', MAX_LOGINS], ['app_logins_put', 1]]);
    expect(sent[0][1].slice(0, 2)).toEqual([{ site: 'hulu.com', ...ADA }, { site: 'etsy.com', username: 'user-0', password: ADA.password, address: null }]);
  });

  test('an error holds nothing of a login', async () => {
    const rpc = jest.fn(async () => ({ data: null, error: { message: `made-up text with ${ADA.password}` }, status: 400 }));
    const error = await makeDoor(rpc).putLogins([{ site: 'hulu.com', logins: [ADA] }]).catch((caught: Error) => caught);
    expect([String(error), JSON.stringify(error)].join()).not.toContain('made up');
  });

  test('what can be picked comes in the backend\u2019s order, and what cannot be used is left out', async () => {
    const reply = {
      sites: [
        { site: 'hulu.com', pick: 'read', logins: [{ id: ID, username: 'ada', host: 'www.hulu.com', password: 'made-up' }, { id: 'x', username: 'bob' }] },
        { site: 'reddit.com', pick: 'other', logins: [{ id: ID, username: 'ada', host: null }] },
        { site: 'No Site', pick: 'read', logins: [{ id: ID, username: 'ada' }] }, { site: 'etsy.com', pick: 'read', logins: [] }, null, 5,
      ],
      usernames: [{ username: 'ada', sites: 2, own: null }, { username: 'bob', sites: 1, own: true }, { username: 7 }, null],
      waiting: 0, put_aside: 3,
    };
    const { door, calls } = doorWith((name) => ({ data: name === 'app_logins' ? reply : null, error: null }));
    expect(await door.logins()).toEqual({
      sites: [
        { site: 'hulu.com', read: true, logins: [{ id: ID, username: 'ada', host: 'www.hulu.com' }] },
        { site: 'reddit.com', read: false, logins: [{ id: ID, username: 'ada', host: null }] },
      ],
      usernames: [{ username: 'ada', sites: 2, own: null }, { username: 'bob', sites: 1, own: true }],
      putAside: 3,
    });
    await door.signinSaved(ID);
    await door.forgetLogins('hulu.com');
    await door.forgetLogins();
    await door.sortAgain();
    await door.ownLogins(['ada']);
    expect(calls.slice(1)).toEqual([
      ['app_signin_saved', { p_login: ID }], ['app_logins_forget', { p_site: 'hulu.com' }], ['app_logins_forget', undefined], ['app_logins_sort', undefined], ['app_logins_own', { p_usernames: ['ada'] }],
    ]);
    // What is no id and no site is sent nowhere: with no site everything would go.
    await expect(door.signinSaved('x')).rejects.toMatchObject({ code: 'unknown' });
    await expect(door.forgetLogins('')).rejects.toMatchObject({ code: 'unknown' });
    expect(calls).toHaveLength(6);
    for (const data of [null, 'x', {}, { sites: 'x' }]) {
      await expect(makeDoor(async () => ({ data, error: null })).logins()).rejects.toMatchObject({ code: 'unknown' });
    }
  });

  test('the state says how much is stored and how far the model is, and nothing from a backend that stores none', () => {
    const logins = { saved: 9, sites: 7, waiting: 3, given_up: false, unsaid: 4, next: 2, again: 5 };
    const site = { site: 'hulu.com', status: 'new', paused: false, login_saved: true };
    const state = parseState({ sites: [site], dream: null, logins });
    expect(state.stored).toEqual({ saved: 9, sites: 7, waiting: 3, givenUp: false, unsaid: 4, next: 2, again: 5 });
    expect(state.sites[0].loginSaved).toBe(true);
    expect(parseState({ sites: [], dream: null, logins: { saved: 'x', sites: 2, waiting: 5, given_up: true, next: 9, again: 9 } }).stored).toEqual({ saved: 0, sites: 2, waiting: 2, givenUp: true, unsaid: 0, next: 2, again: 2 });
    expect('stored' in parseState({ sites: [], dream: null })).toBe(false);
  });
});

describe('a sign-in the user does themselves', () => {
  const PAGE = 'https://kernel.invalid/live/view?token=made-up';

  test('the state says which site\u2019s page waits, and says nothing where none does', () => {
    const state = parseState({
      sites: [
        { site: 'bestbuy', status: 'new', paused: false, view_wanted: true },
        { site: 'ebay', status: 'new', paused: false, view_wanted: false },
        { site: 'target', status: 'new', paused: false, view_wanted: 1 },
      ],
      dream: null,
    });
    expect(state.sites.map((site) => site.viewWanted)).toEqual([true, undefined, undefined]);
  });

  test('the address is asked for by site and given only when it is an https address on one line', async () => {
    const rpc = jest.fn(async () => ({ data: { url: PAGE }, error: null }));
    await expect(makeDoor(rpc).signinView('bestbuy')).resolves.toBe(PAGE);
    expect(rpc).toHaveBeenCalledWith('app_signin_view', { p_site: 'bestbuy' });
    for (const url of [null, '', 'http://kernel.invalid/live', 'javascript:alert(1)', `${PAGE}\nhttps://other.invalid/`, 5, `https://${'a'.repeat(2000)}`]) {
      const other = jest.fn(async () => ({ data: { url }, error: null }));
      await expect(makeDoor(other).signinView('bestbuy')).resolves.toBeNull();
    }
    for (const data of [null, {}, 'https://kernel.invalid/live']) {
      const other = jest.fn(async () => ({ data, error: null }));
      await expect(makeDoor(other).signinView('bestbuy')).resolves.toBeNull();
    }
  });

  test('being back is said by site, and what is no site is sent nowhere', async () => {
    const rpc = jest.fn(async () => ({ data: { done: true }, error: null }));
    await makeDoor(rpc).signinDone('bestbuy');
    expect(rpc).toHaveBeenCalledWith('app_signin_done', { p_site: 'bestbuy' });
    const none = jest.fn(async () => ({ data: null, error: null }));
    await makeDoor(none).signinDone('Best Buy');
    await expect(makeDoor(none).signinView('Best Buy')).resolves.toBeNull();
    expect(none).not.toHaveBeenCalled();
  });

  test('a refusal of the backend keeps its own code', async () => {
    const rpc = jest.fn(async () => ({ data: null, error: { message: 'sign in first' }, status: 400 }));
    await expect(makeDoor(rpc).signinView('bestbuy')).rejects.toMatchObject({ code: 'sign_in_first' });
    await expect(makeDoor(rpc).signinDone('bestbuy')).rejects.toMatchObject({ code: 'sign_in_first' });
  });
});

describe('a bank', () => {
  const STATE = 'c'.repeat(64);
  const BACK = 'exp://127.0.0.1:8081/--/bank';

  test('begins at the backend with the app\u2019s own return address and gives the state of the try', async () => {
    for (const back of ['persona://bank', 'exp://localhost:19000/--/bank', BACK]) {
      const rpc = jest.fn(async () => ({ data: { state: STATE }, error: null }));
      await expect(makeDoor(rpc).bankBegin(back)).resolves.toBe(STATE);
      expect(rpc).toHaveBeenCalledWith('app_plaid_begin', { p_return_to: back });
    }
  });

  test('a return address that is not the app\u2019s own is not sent', async () => {
    const rpc = jest.fn(async () => ({ data: { state: STATE }, error: null }));
    for (const back of [
      'https://evil.test/', `${BACK}?x=1`, '', 'persona://google', 'exp://127.0.0.1:8081/--/google', 'persona://bank/more',
      'https://evil.test/persona://bank', 'xpersona://bank',
      // A host somebody else could run an app on, or an address on the network.
      'exp://evil.test:8081/--/bank', 'exp://127.0.0.1.evil.test:8081/--/bank', 'exp://192.168.1.20:8081/--/bank',
    ]) {
      await expect(makeDoor(rpc).bankBegin(back)).rejects.toMatchObject({ code: 'bank_failed' });
    }
    expect(rpc).not.toHaveBeenCalled();
  });

  test('a reply that is no state is a failure, and a refusal passes through', async () => {
    for (const data of [null, {}, { state: 'short' }, { state: STATE.toUpperCase() }, 'text']) {
      const rpc = jest.fn(async () => ({ data, error: null }));
      await expect(makeDoor(rpc).bankBegin(BACK)).rejects.toMatchObject({ code: 'bank_failed' });
    }
    const refused = jest.fn(async () => ({ data: null, error: { message: 'sign in first' } }));
    await expect(makeDoor(refused).bankBegin(BACK)).rejects.toMatchObject({ code: 'sign_in_first' });
    await expect(makeDoor(refused).bankFinish(STATE)).rejects.toMatchObject({ code: 'sign_in_first' });
  });

  test('finishing sends the link code once and says whether the bank is connected', async () => {
    const yes = jest.fn(async () => ({ data: { connected: true }, error: null }));
    await expect(makeDoor(yes).bankFinish(STATE)).resolves.toBe(true);
    expect(yes).toHaveBeenCalledWith('app_plaid_finish', { p_code: STATE });
    for (const data of [{ connected: false }, { connected: 'true' }, null, {}]) {
      const no = jest.fn(async () => ({ data, error: null }));
      await expect(makeDoor(no).bankFinish(STATE)).resolves.toBe(false);
    }
  });

  test('something that is no link code is not sent: a try has one go', async () => {
    const rpc = jest.fn(async () => ({ data: { connected: true }, error: null }));
    for (const code of ['', 'short', STATE.toUpperCase(), `${STATE}0`]) {
      await expect(makeDoor(rpc).bankFinish(code)).resolves.toBe(false);
    }
    expect(rpc).not.toHaveBeenCalled();
  });
});

describe('the chat', () => {
  const HISTORY = [
    { role: 'user' as const, text: 'hello' },
    { role: 'assistant' as const, text: 'Hi.' },
  ];

  function chatDoor(answer: (body: unknown) => { status: number; data: unknown } | Error) {
    const asked: unknown[] = [];
    const door = makeDoor(
      async () => ({ data: null, error: null }),
      async (body) => {
        asked.push(body);
        const reply = answer(body);
        if (reply instanceof Error) throw reply;
        return reply;
      },
    );
    return { door, asked };
  }

  test('a message goes with the conversation and the answer comes back', async () => {
    const { door, asked } = chatDoor(() => ({ status: 200, data: { reply: 'Good habit.', model: 'made-up-model', noted: 2, extra: 'x' } }));
    expect(await door.chat('  I run every morning  ', HISTORY, 'made-up-model')).toEqual({ reply: 'Good habit.', model: 'made-up-model', noted: 2 });
    expect(asked).toEqual([{ message: 'I run every morning', history: HISTORY, model: 'made-up-model' }]);
    // The app names no model, so none is sent: the backend has its own.
    await door.chat('hi', []);
    expect(asked[1]).toEqual({ message: 'hi', history: [] });
  });

  test('only the last twenty lines go with a message, and nothing but a role and a text', async () => {
    const { door, asked } = chatDoor(() => ({ status: 200, data: { reply: 'ok' } }));
    const long = Array.from({ length: 30 }, (_, n) => ({ role: 'user' as const, text: `line ${n}`, noted: true }));
    const answer = await door.chat('hi', long);
    const sent = (asked[0] as { history: unknown[] }).history;
    expect(sent).toHaveLength(MAX_HISTORY);
    expect(sent[0]).toEqual({ role: 'user', text: 'line 10' });
    // A reply that names no model or count is still an answer.
    expect(answer).toEqual({ reply: 'ok', model: 'unknown', noted: 0 });
  });

  test('each refusal has its code, and what is not a message is never sent', async () => {
    const cases: [{ status: number; data: unknown } | Error, string][] = [
      [{ status: 0, data: null }, 'offline'],
      [new Error('Network request failed'), 'offline'],
      [{ status: 401, data: null }, 'sign_in_first'],
      [{ status: 409, data: { error: 'no_dream_yet' } }, 'no_dream_yet'],
      [{ status: 429, data: { error: 'chat_cap_reached' } }, 'chat_cap_reached'],
      [{ status: 502, data: { error: 'chat_failed' } }, 'chat_failed'],
      [{ status: 200, data: { reply: '   ' } }, 'chat_failed'],
      [{ status: 200, data: 'text' }, 'chat_failed'],
    ];
    for (const [reply, code] of cases) {
      expect(await codeFrom(chatDoor(() => reply).door.chat('hi', []))).toBe(code);
    }
    const { door, asked } = chatDoor(() => ({ status: 200, data: { reply: 'ok' } }));
    for (const message of ['', '   ', 'x'.repeat(MAX_MESSAGE + 1)]) expect(await codeFrom(door.chat(message, []))).toBe('chat_failed');
    expect(await codeFrom(door.chat('hi', [], 'Not A Model'))).toBe('chat_failed');
    expect(asked).toEqual([]);
    // A door made with no chat has none.
    expect(await codeFrom(makeDoor(async () => ({ data: null, error: null })).chat('hi', []))).toBe('chat_failed');
  });
});

describe('GitHub', () => {
  const STATE = 'e'.repeat(64);
  const BACK = 'exp://127.0.0.1:8081/--/github';

  test('is read by its status and its name and nothing else, and is missing when the backend does not tell it', () => {
    const github = (value: unknown) => parseState({ sites: [], github: value }).github;
    expect(github({ status: 'connected', login: 'made-up-login', access_token: 'x' })).toEqual({ status: 'connected', login: 'made-up-login' });
    expect(github({ status: 'needs_sign_in', login: 'made_up' })).toEqual({ status: 'needs_sign_in', login: 'made_up' });
    for (const login of [undefined, 7, '', '-x', 'a b', 'x'.repeat(40), 'a/b']) {
      expect(github({ status: 'not_connected', login })).toEqual({ status: 'not_connected', login: null });
    }
    expect(github({ status: 'paused' })).toEqual({ status: 'unknown', login: null });
    for (const value of [undefined, null, 'connected']) expect(parseState({ sites: [], github: value })).not.toHaveProperty('github');
  });

  test('its read and its count are told, and the count is missing when the backend does not send it', () => {
    const dreamOf = (kept: Record<string, unknown>) =>
      parseState({ sites: [], dream: { status: 'open', reads: [{ name: 'github', state: 'done' }], kept } }).dream!;
    expect(dreamOf({ github_items: 46 }).reads).toEqual([{ name: 'github', state: 'done' }]);
    expect(dreamOf({ github_items: 46 }).kept?.githubItems).toBe(46);
    expect(dreamOf({ github_items: '46' }).kept?.githubItems).toBe(0);
    expect(dreamOf({}).kept).not.toHaveProperty('githubItems');
  });

  test('begins at the backend with the app\u2019s own return address and gives the state of the sign-in', async () => {
    for (const back of ['persona://github', 'exp://localhost:19000/--/github', BACK]) {
      const rpc = jest.fn(async () => ({ data: { state: STATE }, error: null }));
      await expect(makeDoor(rpc).githubBegin(back)).resolves.toBe(STATE);
      expect(rpc).toHaveBeenCalledWith('app_github_begin', { p_return_to: back });
    }
    const rpc = jest.fn(async () => ({ data: { state: STATE }, error: null }));
    for (const back of ['https://evil.test/', `${BACK}?x=1`, '', 'persona://google', 'persona://github/more', 'xpersona://github', 'exp://evil.test:8081/--/github', 'exp://192.168.1.20:8081/--/github']) {
      await expect(makeDoor(rpc).githubBegin(back)).rejects.toMatchObject({ code: 'github_failed' });
    }
    expect(rpc).not.toHaveBeenCalled();
    for (const data of [null, {}, { state: 'short' }, { state: STATE.toUpperCase() }, 'text']) {
      await expect(makeDoor(jest.fn(async () => ({ data, error: null }))).githubBegin(BACK)).rejects.toMatchObject({ code: 'github_failed' });
    }
  });

  test('finishing sends a good link code once and says whether the account is connected', async () => {
    const yes = jest.fn(async () => ({ data: { connected: true }, error: null }));
    await expect(makeDoor(yes).githubFinish(STATE)).resolves.toBe(true);
    expect(yes).toHaveBeenCalledWith('app_github_finish', { p_code: STATE });
    for (const data of [{ connected: false }, { connected: 'true' }, null, {}]) {
      await expect(makeDoor(jest.fn(async () => ({ data, error: null }))).githubFinish(STATE)).resolves.toBe(false);
    }
    for (const code of ['', 'short', STATE.toUpperCase(), `${STATE}0`]) await expect(makeDoor(yes).githubFinish(code)).resolves.toBe(false);
    expect(yes).toHaveBeenCalledTimes(1);
    const refused = jest.fn(async () => ({ data: null, error: { message: 'sign in first' } }));
    await expect(makeDoor(refused).githubBegin(BACK)).rejects.toMatchObject({ code: 'sign_in_first' });
    await expect(makeDoor(refused).githubFinish(STATE)).rejects.toMatchObject({ code: 'sign_in_first' });
  });
});
