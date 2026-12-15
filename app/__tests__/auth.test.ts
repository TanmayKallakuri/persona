import { makeAuth, type AuthClient, type Notes } from '../src/auth';

type Reply = { error: { message?: string; status?: number } | null } | Error;

const OFFLINE = 'No connection. Check the internet and try again.';

/** A made-up sign-in service and a made-up place for the phone's one mark. */
function setUp(reply: Reply = { error: null }, notesBroken = false) {
  const calls: unknown[] = [];
  const kept = new Map<string, string>();
  const answer = async (call: unknown[]) => {
    calls.push(call);
    if (reply instanceof Error) throw reply;
    return reply;
  };
  const client: AuthClient = {
    signInAnonymously: () => answer(['signInAnonymously']),
    signOut: async (args) => {
      // What the mark was when the session was ended.
      await answer(['signOut', args, kept.get('persona.account_made') ?? null]);
      return { error: null };
    },
  };
  const broken = () => {
    if (notesBroken) throw new Error('made-up storage failure');
  };
  const notes: Notes = {
    getItem: async (key) => (broken(), kept.get(key) ?? null),
    setItem: async (key, value) => (broken(), void kept.set(key, value)),
    removeItem: async (key) => (broken(), void kept.delete(key)),
  };
  return { auth: makeAuth(client, notes), calls, kept };
}

test('starting makes an account with nothing asked of the user, and marks the phone', async () => {
  const { auth, calls } = setUp();
  expect(await auth.hadAccount()).toBe(false);
  expect(await auth.start()).toBeNull();
  expect(calls).toEqual([['signInAnonymously']]);
  expect(await auth.hadAccount()).toBe(true);
});

test('a start that failed is a plain sentence, never the backend text, and leaves no mark', async () => {
  const backend = 'Anonymous sign-ins are disabled (made-up backend text)';
  const refused = setUp({ error: { message: backend, status: 422 } });
  expect(await refused.auth.start()).toBe('Persona could not start. Try again.');
  expect(await refused.auth.hadAccount()).toBe(false);
  const limited = setUp({ error: { message: backend, status: 429 } });
  expect(await limited.auth.start()).toBe('Persona cannot start right now. Try again later.');
  const unreachable = setUp({ error: { message: 'Network request failed', status: 0 } });
  expect(await unreachable.auth.start()).toBe(OFFLINE);
  const offline = setUp(new TypeError('Network request failed'));
  expect(await offline.auth.start()).toBe(OFFLINE);
  expect(await offline.auth.hadAccount()).toBe(false);
});

test('two starts at once make one account, and a later start is its own', async () => {
  let finish: (reply: { error: null }) => void = () => undefined;
  const signInAnonymously = jest.fn(() => new Promise<{ error: null }>((resolve) => (finish = resolve)));
  const notes: Notes = { getItem: async () => null, setItem: async () => undefined, removeItem: async () => undefined };
  const auth = makeAuth({ signInAnonymously, signOut: async () => ({ error: null }) }, notes);
  const first = auth.start();
  const second = auth.start();
  expect(signInAnonymously).toHaveBeenCalledTimes(1);
  finish({ error: null });
  expect(await Promise.all([first, second])).toEqual([null, null]);
  const third = auth.start();
  expect(signInAnonymously).toHaveBeenCalledTimes(2);
  finish({ error: null });
  expect(await third).toBeNull();
});

test('signing out is local, takes the mark away before the session ends, and never throws', async () => {
  const fine = setUp();
  await fine.auth.start();
  await fine.auth.signOut();
  expect(fine.calls).toEqual([['signInAnonymously'], ['signOut', { scope: 'local' }, null]]);
  expect(await fine.auth.hadAccount()).toBe(false);
  await expect(setUp(new Error('made-up failure')).auth.signOut()).resolves.toBeUndefined();
});

test('an account started while a sign-out still runs keeps its mark', async () => {
  let finish: (reply: { error: null }) => void = () => undefined;
  const kept = new Map<string, string>();
  const notes: Notes = {
    getItem: async (key) => kept.get(key) ?? null,
    setItem: async (key, value) => void kept.set(key, value),
    removeItem: async (key) => void kept.delete(key),
  };
  const auth = makeAuth(
    { signInAnonymously: async () => ({ error: null }), signOut: () => new Promise((resolve) => (finish = resolve)) },
    notes,
  );
  await auth.start();
  const leaving = auth.signOut();
  await Promise.resolve();
  await Promise.resolve();
  expect(await auth.start()).toBeNull();
  finish({ error: null });
  await leaving;
  expect(await auth.hadAccount()).toBe(true);
});

test('a session found with no mark can be given one', async () => {
  const { auth, calls } = setUp();
  await auth.remember();
  expect(await auth.hadAccount()).toBe(true);
  expect(calls).toEqual([]);
});

test('a mark that cannot be read is taken as set, and one that cannot be written stops nothing', async () => {
  const { auth, calls } = setUp({ error: null }, true);
  expect(await auth.hadAccount()).toBe(true);
  expect(await auth.start()).toBeNull();
  await expect(auth.remember()).resolves.toBeUndefined();
  await expect(auth.signOut()).resolves.toBeUndefined();
  expect(calls).toEqual([['signInAnonymously'], ['signOut', { scope: 'local' }, null]]);
});
