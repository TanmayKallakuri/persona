import { cleanCode, cleanEmail, makeAuth, type AuthClient } from '../src/auth';

function clientWith(reply: { error: { message?: string; status?: number } | null } | Error) {
  const calls: unknown[] = [];
  const answer = async (name: string, args: unknown) => {
    calls.push([name, args]);
    if (reply instanceof Error) throw reply;
    return reply;
  };
  const client: AuthClient = {
    signInWithOtp: (args) => answer('signInWithOtp', args),
    verifyOtp: (args) => answer('verifyOtp', args),
    signOut: async (args) => {
      calls.push(['signOut', args]);
      if (reply instanceof Error) throw reply;
      return { error: null };
    },
  };
  return { auth: makeAuth(client), calls };
}

test('an email is trimmed and lowercased, or it is not one', () => {
  expect(cleanEmail('  Sam@Example.COM ')).toBe('sam@example.com');
  for (const text of ['', 'sam', 'sam@', '@example.com', 'sam@example', 'a b@example.com', `${'a'.repeat(250)}@x.co`]) {
    expect(cleanEmail(text)).toBeNull();
  }
});

test('a code is six to eight digits, spaces aside', () => {
  expect(cleanCode(' 123 456 ')).toBe('123456');
  expect(cleanCode('12345678')).toBe('12345678');
  for (const text of ['', '12345', '123456789', '12a456', 'abcdef']) expect(cleanCode(text)).toBeNull();
});

test('sending a code asks for one and may make the account', async () => {
  const { auth, calls } = clientWith({ error: null });
  expect(await auth.sendCode('sam@example.com')).toBeNull();
  expect(calls).toEqual([['signInWithOtp', { email: 'sam@example.com', options: { shouldCreateUser: true } }]]);
});

test('verifying sends the email and the code as an email code', async () => {
  const { auth, calls } = clientWith({ error: null });
  expect(await auth.verify('sam@example.com', '123456')).toBeNull();
  expect(calls).toEqual([['verifyOtp', { email: 'sam@example.com', token: '123456', type: 'email' }]]);
});

test('a failure is a plain sentence and never the backend text', async () => {
  const backend = 'Token has expired or is invalid (made-up backend text)';
  const wrong = clientWith({ error: { message: backend, status: 403 } });
  expect(await wrong.auth.verify('sam@example.com', '123456')).toBe('That code is not right, or it is too old. Ask for a new one.');
  expect(await wrong.auth.sendCode('sam@example.com')).toBe('The code could not be sent. Try again.');
  const limited = clientWith({ error: { message: backend, status: 429 } });
  expect(await limited.auth.sendCode('sam@example.com')).toBe('Too many tries. Wait a minute and try again.');
  const offline = clientWith(new TypeError('Network request failed'));
  expect(await offline.auth.sendCode('sam@example.com')).toBe('No connection. Check the internet and try again.');
  expect(await offline.auth.verify('sam@example.com', '123456')).toBe('No connection. Check the internet and try again.');
});

test('signing out is local and never throws', async () => {
  const fine = clientWith({ error: null });
  await fine.auth.signOut();
  expect(fine.calls).toEqual([['signOut', { scope: 'local' }]]);
  await expect(clientWith(new Error('made-up failure')).auth.signOut()).resolves.toBeUndefined();
});
