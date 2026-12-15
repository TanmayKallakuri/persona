import AsyncStorage from '@react-native-async-storage/async-storage';
import { act, fireEvent, render, screen } from '@testing-library/react-native';

import App from '../App';
import { configFromBuild } from '../src/config';
import { makeClient } from '../src/supabase';

jest.mock('../src/Pulse', () => ({ Pulse: () => null }));
jest.mock('../src/Orb', () => ({ Orb: () => null }));
jest.mock('../src/supabase', () => ({ makeClient: jest.fn() }));
jest.mock('../src/config', () => ({ configFromBuild: jest.fn() }));
jest.mock('react-native-safe-area-context', () => jest.requireActual('react-native-safe-area-context/jest/mock').default);
// The phone's plain storage, made up. It holds the one mark that an account was made here.
jest.mock('@react-native-async-storage/async-storage', () => {
  const kept = new Map<string, string>();
  return {
    __esModule: true,
    default: {
      getItem: jest.fn(async (key: string) => kept.get(key) ?? null),
      setItem: jest.fn(async (key: string, value: string) => void kept.set(key, value)),
      removeItem: jest.fn(async (key: string) => void kept.delete(key)),
      clear: jest.fn(async () => kept.clear()),
    },
  };
});

const SESSION = { user: { id: 'made-up' } };
const STATE = { sites: [{ site: 'ebay', status: 'not_connected', paused: false }], dream: null };
const NOT_SIGNED_IN = { data: null, error: { message: 'permission denied for function app_state', code: '42501' }, status: 401 };
const NONE_STORED = { data: { session: null }, error: null };
const ACCOUNT_DOUBTED = 'We could not confirm your account. Try again.';
const OUT_OF_REACH = 'The account on this phone can no longer be reached. You can start a new one.';
const NOT_READ = 'Persona could not open your account just now. Check the internet and try again.';
const MARK = 'persona.account_made';

type Reply = { data: unknown; error: unknown; status?: number };

/** A made-up backend client: what the phone holds, and what the backend answers. */
function setUp(held: Reply | Error = { data: { session: SESSION }, error: null }) {
  let tell: (event: string, session: unknown) => void = () => undefined;
  let stored = held;
  let made = 0;
  const unsubscribe = jest.fn();
  const client = {
    rpc: jest.fn(async (_name: string, _args: unknown): Promise<Reply> => ({ data: STATE, error: null })),
    auth: {
      getSession: jest.fn(async (): Promise<Reply> => {
        if (stored instanceof Error) throw stored;
        return stored;
      }),
      onAuthStateChange: jest.fn((listener: typeof tell) => {
        tell = listener;
        return { data: { subscription: { unsubscribe } } };
      }),
      refreshSession: jest.fn(async (): Promise<Reply> => ({ data: { session: SESSION }, error: null })),
      // As the real client does: a new account is a new id, it is stored, and it is announced
      // to whoever listens. A sign-out takes the session off the phone and is announced too.
      signInAnonymously: jest.fn(async (): Promise<{ error: unknown }> => {
        const session = { user: { id: `made-up-${++made}` } };
        stored = { data: { session }, error: null };
        tell('SIGNED_IN', session);
        return { error: null };
      }),
      signOut: jest.fn(async (_args: unknown): Promise<{ error: unknown }> => {
        stored = NONE_STORED;
        tell('SIGNED_OUT', null);
        return { error: null };
      }),
    },
  };
  jest.mocked(configFromBuild).mockReturnValue({ supabaseUrl: 'https://project.example', supabaseKey: 'sb_publishable_made_up' });
  jest.mocked(makeClient).mockReturnValue(client as never);
  return { client, unsubscribe, tell: (session: unknown, event = 'CHANGED') => tell(event, session) };
}

afterEach(async () => {
  await AsyncStorage.clear();
  jest.clearAllMocks();
});

test('a build with no backend says so and makes no client', async () => {
  jest.mocked(configFromBuild).mockReturnValue('missing');
  await render(<App />);
  expect(screen.getByText('This build has no backend address. Fill in app/.env and start it again.')).toBeOnTheScreen();
  expect(makeClient).not.toHaveBeenCalled();
});

test('a build with a key that is not a publishable key says so and makes no client', async () => {
  jest.mocked(configFromBuild).mockReturnValue('secret_key');
  await render(<App />);
  expect(screen.getByText(/is not a publishable key/)).toBeOnTheScreen();
  expect(makeClient).not.toHaveBeenCalled();
});

test('a phone that never had an account makes one by itself and shows the home screen', async () => {
  const { client } = setUp(NONE_STORED);
  await render(<App />);
  expect(client.auth.signInAnonymously).toHaveBeenCalledTimes(1);
  expect(screen.getByText('eBay')).toBeOnTheScreen();
  expect(client.rpc.mock.calls).toEqual([['app_state', undefined]]);
  expect(await AsyncStorage.getItem(MARK)).toBe('1');
});

test('an account that could not be made says why in a plain sentence, and calls no function', async () => {
  const { client } = setUp(NONE_STORED);
  client.auth.signInAnonymously.mockResolvedValueOnce({ error: { message: 'made-up backend text', status: 422 } });
  await render(<App />);
  expect(screen.getByRole('alert')).toHaveTextContent('Persona could not start. Try again.');
  expect(screen.queryByText(/made-up backend text/)).toBeNull();
  expect(client.rpc).not.toHaveBeenCalled();
  expect(await AsyncStorage.getItem(MARK)).toBeNull();
  await fireEvent.press(screen.getByRole('button', { name: 'Try again' }));
  expect(client.auth.signInAnonymously).toHaveBeenCalledTimes(2);
  expect(screen.getByText('eBay')).toBeOnTheScreen();
});

test('a mark that cannot be read makes nothing by itself', async () => {
  jest.mocked(AsyncStorage.getItem).mockRejectedValueOnce(new Error('made-up storage failure'));
  const { client } = setUp(NONE_STORED);
  await render(<App />);
  expect(screen.getByText(OUT_OF_REACH)).toBeOnTheScreen();
  expect(client.auth.signInAnonymously).not.toHaveBeenCalled();
});

test('a first start that cannot ask the phone for its session a second time makes nothing', async () => {
  const { client } = setUp(NONE_STORED);
  client.auth.getSession
    .mockResolvedValueOnce(NONE_STORED)
    .mockResolvedValueOnce({ data: { session: null }, error: { message: 'made-up failure', status: 0 } });
  await render(<App />);
  expect(screen.getByRole('alert')).toHaveTextContent(NOT_READ);
  expect(client.auth.signInAnonymously).not.toHaveBeenCalled();
  expect(client.rpc).not.toHaveBeenCalled();
});

test('a phone that had an account and holds none now says so, and makes a new one only when asked', async () => {
  await AsyncStorage.setItem(MARK, '1');
  const { client } = setUp(NONE_STORED);
  await render(<App />);
  expect(screen.getByText(OUT_OF_REACH)).toBeOnTheScreen();
  expect(client.auth.signInAnonymously).not.toHaveBeenCalled();
  expect(client.rpc).not.toHaveBeenCalled();
  await fireEvent.press(screen.getByRole('button', { name: 'Start again' }));
  expect(client.auth.signInAnonymously).toHaveBeenCalledTimes(1);
  expect(screen.getByText('eBay')).toBeOnTheScreen();
});

test('a session that is back in reach when a new account is asked for is used, and none is made', async () => {
  await AsyncStorage.setItem(MARK, '1');
  const { client } = setUp(NONE_STORED);
  await render(<App />);
  expect(screen.getByText(OUT_OF_REACH)).toBeOnTheScreen();
  client.auth.getSession.mockResolvedValueOnce({ data: { session: SESSION }, error: null });
  await fireEvent.press(screen.getByRole('button', { name: 'Start again' }));
  expect(screen.getByText('eBay')).toBeOnTheScreen();
  expect(client.auth.signInAnonymously).not.toHaveBeenCalled();
});

test('a phone that cannot be asked for its session when a new account is asked for makes none', async () => {
  await AsyncStorage.setItem(MARK, '1');
  const { client } = setUp(NONE_STORED);
  await render(<App />);
  client.auth.getSession.mockResolvedValueOnce({ data: { session: null }, error: { message: 'made-up failure', status: 0 } });
  await fireEvent.press(screen.getByRole('button', { name: 'Start again' }));
  expect(screen.getByRole('alert')).toHaveTextContent(NOT_READ);
  client.auth.getSession.mockRejectedValueOnce(new Error('made-up storage failure'));
  await fireEvent.press(screen.getByRole('button', { name: 'Try again' }));
  expect(screen.getByRole('alert')).toHaveTextContent(NOT_READ);
  expect(client.auth.signInAnonymously).not.toHaveBeenCalled();
  expect(client.rpc).not.toHaveBeenCalled();
});

test('a stored session that cannot be read is not called gone, and is not replaced by a new account', async () => {
  await AsyncStorage.setItem(MARK, '1');
  const { client } = setUp(new Error('made-up storage failure'));
  await render(<App />);
  expect(screen.getByText(NOT_READ)).toBeOnTheScreen();
  expect(screen.queryByText(OUT_OF_REACH)).toBeNull();
  expect(screen.queryByRole('button', { name: 'Start again' })).toBeNull();
  expect(client.auth.signInAnonymously).not.toHaveBeenCalled();
  expect(client.rpc).not.toHaveBeenCalled();
  // The next read works: the account was there all along.
  client.auth.getSession.mockResolvedValueOnce({ data: { session: SESSION }, error: null });
  await fireEvent.press(screen.getByRole('button', { name: 'Try again' }));
  expect(screen.getByText('eBay')).toBeOnTheScreen();
  expect(client.auth.signInAnonymously).not.toHaveBeenCalled();
});

test('a session that could not be renewed at the start is not taken for no session', async () => {
  await AsyncStorage.setItem(MARK, '1');
  const { client, tell } = setUp({ data: { session: null }, error: { message: 'made-up failure', status: 0 } });
  await render(<App />);
  expect(screen.getByText(NOT_READ)).toBeOnTheScreen();
  expect(screen.queryByText(OUT_OF_REACH)).toBeNull();
  // The library's own first report says "no session" for this too. It changes nothing.
  await act(async () => tell(null, 'INITIAL_SESSION'));
  expect(screen.getByText(NOT_READ)).toBeOnTheScreen();
  expect(screen.queryByText(OUT_OF_REACH)).toBeNull();
  expect(screen.queryByRole('button', { name: 'Start again' })).toBeNull();
  expect(client.auth.signInAnonymously).not.toHaveBeenCalled();
});

test('nothing is made while the mark is still being read', async () => {
  let finish: (mark: string | null) => void = () => undefined;
  jest.mocked(AsyncStorage.getItem).mockImplementationOnce(() => new Promise((resolve) => (finish = resolve)));
  const { client } = setUp(NONE_STORED);
  await render(<App />);
  expect(client.auth.signInAnonymously).not.toHaveBeenCalled();
  expect(screen.queryByRole('button')).toBeNull();
  await act(async () => finish('1'));
  expect(screen.getByText(OUT_OF_REACH)).toBeOnTheScreen();
  expect(client.auth.signInAnonymously).not.toHaveBeenCalled();
});

test('a session the library ends while it could not be read is said to be out of reach', async () => {
  await AsyncStorage.setItem(MARK, '1');
  const { client, tell } = setUp(new Error('made-up storage failure'));
  await render(<App />);
  expect(screen.getByText(NOT_READ)).toBeOnTheScreen();
  await act(async () => tell(null, 'SIGNED_OUT'));
  expect(screen.getByText(OUT_OF_REACH)).toBeOnTheScreen();
  expect(client.auth.signInAnonymously).not.toHaveBeenCalled();
});

test('a phone that holds a session shows the home screen, read through the one function', async () => {
  const { client, tell } = setUp();
  await render(<App />);
  expect(screen.getByText('eBay')).toBeOnTheScreen();
  expect(client.rpc.mock.calls).toEqual([['app_state', undefined]]);
  expect(client.auth.signInAnonymously).not.toHaveBeenCalled();
  // A session found with no mark gets one.
  expect(await AsyncStorage.getItem(MARK)).toBe('1');
  // The library's first report cannot take the session away.
  await act(async () => tell(null, 'INITIAL_SESSION'));
  expect(screen.getByText('eBay')).toBeOnTheScreen();
});

test('a backend that answers as if nobody were signed in does not cost the phone its session', async () => {
  const { client } = setUp();
  client.rpc.mockResolvedValue(NOT_SIGNED_IN);
  await render(<App />);
  expect(screen.getByRole('alert')).toHaveTextContent(ACCOUNT_DOUBTED);
  // The sign-in service was asked for a new token, then the phone was asked again. It still
  // holds the session: the user stays where they are.
  expect(client.auth.refreshSession).toHaveBeenCalledTimes(1);
  expect(client.auth.getSession).toHaveBeenCalledTimes(2);
  expect(client.auth.refreshSession.mock.invocationCallOrder[0]).toBeLessThan(
    client.auth.getSession.mock.invocationCallOrder[1],
  );
  expect(client.auth.signOut).not.toHaveBeenCalled();
  expect(client.auth.signInAnonymously).not.toHaveBeenCalled();
  // The next read works, and no new account had to be made.
  client.rpc.mockResolvedValue({ data: STATE, error: null });
  await act(async () => screen.getByTestId('home').props.refreshControl.props.onRefresh());
  expect(screen.getByText('eBay')).toBeOnTheScreen();
  expect(screen.queryByRole('alert')).toBeNull();
});

test('when the phone holds no session any more, the app says so and makes no new account by itself', async () => {
  const { client } = setUp();
  client.rpc.mockResolvedValue(NOT_SIGNED_IN);
  client.auth.getSession
    .mockResolvedValueOnce({ data: { session: SESSION }, error: null })
    .mockResolvedValueOnce(NONE_STORED);
  await render(<App />);
  expect(screen.getByText(OUT_OF_REACH)).toBeOnTheScreen();
  expect(client.auth.signOut).not.toHaveBeenCalled();
  expect(client.auth.signInAnonymously).not.toHaveBeenCalled();
});

test('a sign-in service that cannot be reached does not cost the phone its session', async () => {
  const { client } = setUp();
  client.rpc.mockResolvedValue(NOT_SIGNED_IN);
  client.auth.refreshSession
    .mockResolvedValueOnce({ data: { session: null }, error: { message: 'made-up failure', status: 0 } })
    .mockRejectedValueOnce(new Error('made-up failure'));
  await render(<App />);
  await act(async () => screen.getByTestId('home').props.refreshControl.props.onRefresh());
  expect(client.auth.refreshSession).toHaveBeenCalledTimes(2);
  expect(client.auth.getSession).toHaveBeenCalledTimes(3);
  expect(screen.getByRole('alert')).toHaveTextContent(ACCOUNT_DOUBTED);
  expect(screen.queryByText(OUT_OF_REACH)).toBeNull();
  expect(client.auth.signOut).not.toHaveBeenCalled();
  expect(client.auth.signInAnonymously).not.toHaveBeenCalled();
});

test('a session that could not be looked at is not taken for a session that is gone', async () => {
  const { client } = setUp();
  client.rpc.mockResolvedValue(NOT_SIGNED_IN);
  client.auth.getSession
    .mockResolvedValueOnce({ data: { session: SESSION }, error: null })
    .mockResolvedValueOnce({ data: { session: null }, error: { message: 'made-up failure' } })
    .mockRejectedValueOnce(new Error('made-up failure'));
  await render(<App />);
  expect(screen.getByRole('alert')).toHaveTextContent(ACCOUNT_DOUBTED);
  await act(async () => screen.getByTestId('home').props.refreshControl.props.onRefresh());
  expect(client.auth.getSession).toHaveBeenCalledTimes(3);
  expect(screen.getByRole('alert')).toHaveTextContent(ACCOUNT_DOUBTED);
  expect(screen.queryByText(OUT_OF_REACH)).toBeNull();
  expect(client.auth.signInAnonymously).not.toHaveBeenCalled();
});

test('a session the library ends is said so, and a new session changes the screen back', async () => {
  const { client, tell, unsubscribe } = setUp();
  await render(<App />);
  expect(screen.getByText('eBay')).toBeOnTheScreen();
  await act(async () => tell(null));
  expect(screen.getByText(OUT_OF_REACH)).toBeOnTheScreen();
  expect(client.auth.signInAnonymously).not.toHaveBeenCalled();
  await act(async () => tell(SESSION));
  expect(screen.getByText('eBay')).toBeOnTheScreen();
  await screen.unmount();
  expect(unsubscribe).toHaveBeenCalledTimes(1);
});

test('the account tab says where the account lives and offers no signing out', async () => {
  const { client } = setUp();
  await render(<App />);
  await fireEvent.press(screen.getByRole('tab', { name: 'Account' }));
  expect(screen.getByText('Your account lives on this phone')).toBeOnTheScreen();
  expect(screen.queryByRole('button', { name: 'Sign out' })).toBeNull();
  expect(client.auth.signOut).not.toHaveBeenCalled();
});

test('deleting everything says so, ends the session of this phone, and makes a new account only when asked', async () => {
  const { client, tell } = setUp(NONE_STORED);
  await render(<App />);
  expect(await AsyncStorage.getItem(MARK)).toBe('1');
  await fireEvent.press(screen.getByRole('tab', { name: 'Account' }));
  await fireEvent.changeText(screen.getByLabelText('Type DELETE to confirm'), 'DELETE');
  client.rpc.mockResolvedValueOnce({ data: { deleted: true }, error: null });
  await fireEvent.press(screen.getByRole('button', { name: 'Delete everything' }));
  expect(client.rpc.mock.calls.map(([name]) => name)).toEqual(['app_state', 'app_delete_everything']);
  expect(client.auth.signOut).toHaveBeenCalledWith({ scope: 'local' });
  expect(screen.getByText('Everything is deleted.')).toBeOnTheScreen();
  expect(screen.queryByText(OUT_OF_REACH)).toBeNull();
  expect(client.auth.signInAnonymously).toHaveBeenCalledTimes(1);
  expect(await AsyncStorage.getItem(MARK)).toBeNull();
  await fireEvent.press(screen.getByRole('button', { name: 'Start again' }));
  expect(client.auth.signInAnonymously).toHaveBeenCalledTimes(2);
  // The new account opens on the home screen, not on the tab the old one was left on.
  expect(screen.getByText('eBay')).toBeOnTheScreen();
  expect(await AsyncStorage.getItem(MARK)).toBe('1');
  // The new account is not said to be deleted when its own session ends later.
  await act(async () => tell(null, 'SIGNED_OUT'));
  expect(screen.getByText(OUT_OF_REACH)).toBeOnTheScreen();
});

async function deleteEverything(client: ReturnType<typeof setUp>['client']) {
  await fireEvent.press(screen.getByRole('tab', { name: 'Account' }));
  await fireEvent.changeText(screen.getByLabelText('Type DELETE to confirm'), 'DELETE');
  client.rpc.mockResolvedValueOnce({ data: { deleted: true }, error: null });
  await fireEvent.press(screen.getByRole('button', { name: 'Delete everything' }));
}

test('a token renewed while everything is being deleted does not change what the app says', async () => {
  const { client, tell } = setUp();
  client.auth.signOut.mockImplementationOnce(async () => {
    tell(SESSION, 'TOKEN_REFRESHED');
    tell(null, 'SIGNED_OUT');
    return { error: null };
  });
  await render(<App />);
  await deleteEverything(client);
  expect(screen.getByText('Everything is deleted.')).toBeOnTheScreen();
  expect(screen.queryByText(OUT_OF_REACH)).toBeNull();
});

test('a deleted account whose session the phone could not remove is not brought back', async () => {
  const { client, tell } = setUp();
  // The sign-out announces nothing and leaves the session where it was.
  client.auth.signOut.mockResolvedValueOnce({ error: null });
  await render(<App />);
  await deleteEverything(client);
  expect(screen.getByText('Everything is deleted.')).toBeOnTheScreen();
  expect(screen.queryByRole('button', { name: 'Delete everything' })).toBeNull();
  // A late word from the library about the old session changes nothing.
  await act(async () => tell(SESSION, 'TOKEN_REFRESHED'));
  expect(screen.getByText('Everything is deleted.')).toBeOnTheScreen();
  // Starting again makes a new account. The old session is not taken for one.
  await fireEvent.press(screen.getByRole('button', { name: 'Start again' }));
  expect(client.auth.signInAnonymously).toHaveBeenCalledTimes(1);
  expect(screen.getByText('eBay')).toBeOnTheScreen();
});

test('a new account started while the old sign-out is still running keeps its screen', async () => {
  let finish: () => void = () => undefined;
  const { client, tell } = setUp();
  client.auth.signOut.mockImplementationOnce(async () => {
    tell(null, 'SIGNED_OUT');
    await new Promise<void>((resolve) => (finish = resolve));
    return { error: null };
  });
  await render(<App />);
  await deleteEverything(client);
  expect(screen.getByText('Everything is deleted.')).toBeOnTheScreen();
  await fireEvent.press(screen.getByRole('button', { name: 'Start again' }));
  expect(screen.getByText('eBay')).toBeOnTheScreen();
  // Even when the look after the sign-out read the phone before the new session was stored.
  client.auth.getSession.mockResolvedValueOnce(NONE_STORED);
  await act(async () => finish());
  expect(screen.getByText('eBay')).toBeOnTheScreen();
  expect(screen.queryByText(OUT_OF_REACH)).toBeNull();
  expect(client.auth.signInAnonymously).toHaveBeenCalledTimes(1);
});
