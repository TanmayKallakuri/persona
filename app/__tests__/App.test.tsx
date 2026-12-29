import AsyncStorage from '@react-native-async-storage/async-storage';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react-native';
import { Animated, StyleSheet } from 'react-native';

import App from '../App';
import { configFromBuild } from '../src/config';
import { makeClient, phoneStore } from '../src/supabase';
import { pickPasswordFile } from '../src/passwordFile';
import { colors, CONTROL_HEIGHT, space, type } from '../src/theme';

jest.mock('../src/Orb', () => ({ Orb: () => null }));
jest.mock('../src/supabase', () => ({ makeClient: jest.fn(), phoneStore: jest.fn() }));
jest.mock('../src/passwordFile', () => ({ pickPasswordFile: jest.fn() }));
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
const ACCOUNT_DOUBTED = 'Persona could not confirm your account. Try again.';
const OUT_OF_REACH = 'This phone lost its account and cannot get it back. You can start a new one.';
const DELETED = 'Your account is deleted.';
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
    functions: { invoke: jest.fn(async (_name: string, _args: unknown): Promise<Reply> => ({ data: null, error: null })) },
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
  const kept = new Map<string, string>();
  const store = {
    getItem: async (key: string) => kept.get(key) ?? null,
    setItem: async (key: string, value: string) => void kept.set(key, value),
    removeItem: async (key: string) => void kept.delete(key),
  };
  jest.mocked(phoneStore).mockReturnValue(store as never);
  return { client, kept, unsubscribe, tell: (session: unknown, event = 'CHANGED') => tell(event, session) };
}

afterEach(async () => {
  await AsyncStorage.clear();
  jest.clearAllMocks();
  jest.restoreAllMocks();
});

/** The scrolling view an element sits in, if it sits in one. */
function scroller(element: ReturnType<typeof screen.getByText>) {
  for (let at: typeof element | null = element; at; at = at.parent) if (at.type === 'RCTScrollView') return at;
  return null;
}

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
  await fireEvent.press(screen.getByRole('button', { name: 'Start a new account' }));
  expect(client.auth.signInAnonymously).toHaveBeenCalledTimes(1);
  expect(screen.getByText('eBay')).toBeOnTheScreen();
});

test('a session that is back in reach when a new account is asked for is used, and none is made', async () => {
  await AsyncStorage.setItem(MARK, '1');
  const { client } = setUp(NONE_STORED);
  await render(<App />);
  expect(screen.getByText(OUT_OF_REACH)).toBeOnTheScreen();
  client.auth.getSession.mockResolvedValueOnce({ data: { session: SESSION }, error: null });
  await fireEvent.press(screen.getByRole('button', { name: 'Start a new account' }));
  expect(screen.getByText('eBay')).toBeOnTheScreen();
  expect(client.auth.signInAnonymously).not.toHaveBeenCalled();
});

test('a phone that cannot be asked for its session when a new account is asked for makes none', async () => {
  await AsyncStorage.setItem(MARK, '1');
  const { client } = setUp(NONE_STORED);
  await render(<App />);
  client.auth.getSession.mockResolvedValueOnce({ data: { session: null }, error: { message: 'made-up failure', status: 0 } });
  await fireEvent.press(screen.getByRole('button', { name: 'Start a new account' }));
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
  expect(screen.queryByRole('button', { name: 'Start a new account' })).toBeNull();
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
  expect(screen.queryByRole('button', { name: 'Start a new account' })).toBeNull();
  expect(client.auth.signInAnonymously).not.toHaveBeenCalled();
});

test('nothing is made while the mark is still being read', async () => {
  let finish: (mark: string | null) => void = () => undefined;
  jest.mocked(AsyncStorage.getItem).mockImplementationOnce(() => new Promise((resolve) => (finish = resolve)));
  const { client } = setUp(NONE_STORED);
  await render(<App />);
  expect(client.auth.signInAnonymously).not.toHaveBeenCalled();
  expect(screen.queryByRole('button')).toBeNull();
  // The screen is not left blank for as long as that takes.
  expect(screen.getByLabelText('Opening Persona')).toBeOnTheScreen();
  await act(async () => finish('1'));
  expect(screen.getByText(OUT_OF_REACH)).toBeOnTheScreen();
  expect(screen.queryByLabelText('Opening Persona')).toBeNull();
  expect(client.auth.signInAnonymously).not.toHaveBeenCalled();
});

test('while the phone is asked for its session a waiting sign is shown, and nothing is made', async () => {
  let finish: (reply: Reply) => void = () => undefined;
  const { client } = setUp();
  client.auth.getSession.mockImplementationOnce(() => new Promise<Reply>((resolve) => (finish = resolve)));
  await render(<App />);
  expect(screen.getByLabelText('Opening Persona')).toBeOnTheScreen();
  expect(screen.queryByRole('button')).toBeNull();
  expect(screen.queryByText(NOT_READ)).toBeNull();
  expect(client.auth.signInAnonymously).not.toHaveBeenCalled();
  expect(client.rpc).not.toHaveBeenCalled();
  await act(async () => finish({ data: { session: SESSION }, error: null }));
  expect(screen.queryByLabelText('Opening Persona')).toBeNull();
  expect(screen.getByText('eBay')).toBeOnTheScreen();
  expect(client.auth.signInAnonymously).not.toHaveBeenCalled();
});

test('the waiting sign comes in late, so a quick start shows nothing, and stops when it leaves', async () => {
  const real = Animated.timing;
  const stops: jest.SpyInstance[] = [];
  const timing = jest.spyOn(Animated, 'timing').mockImplementation((...args: Parameters<typeof Animated.timing>) => {
    const made = real(...args);
    stops.push(jest.spyOn(made, 'stop'));
    return made;
  });
  let finish: (reply: Reply) => void = () => undefined;
  const { client } = setUp();
  client.auth.getSession.mockImplementationOnce(() => new Promise<Reply>((resolve) => (finish = resolve)));
  await render(<App />);
  const box = screen.getByLabelText('Opening Persona').parent;
  // It starts clear and in the middle of the screen. Only after 400 ms does it fade in.
  expect(box).toHaveStyle({ opacity: 0, flex: 1, alignItems: 'center', justifyContent: 'center' });
  expect(screen.getByLabelText('Opening Persona')).toHaveProp('color', colors.dim);
  // The lights behind the screen drift on timers of their own. The sign's is the one that waits.
  const late = timing.mock.calls.map(([, config]) => config).filter((config) => config.delay === 400);
  expect(late).toEqual([{ toValue: 1, duration: 200, delay: 400, useNativeDriver: true }]);
  const signs = timing.mock.calls.findIndex(([, config]) => config.delay === 400);
  expect(stops[signs]).not.toHaveBeenCalled();
  await act(async () => finish({ data: { session: SESSION }, error: null }));
  expect(screen.queryByLabelText('Opening Persona')).toBeNull();
  expect(stops[signs]).toHaveBeenCalledTimes(1);
});

test('trying again keeps the sentence on the screen, with a busy button, while the phone is asked', async () => {
  await AsyncStorage.setItem(MARK, '1');
  const { client } = setUp(new Error('made-up storage failure'));
  await render(<App />);
  expect(screen.getByText(NOT_READ)).toBeOnTheScreen();
  expect(screen.getByRole('button', { name: 'Try again' })).toBeEnabled();
  expect(screen.getByRole('button', { name: 'Try again' })).not.toBeBusy();
  let finish: (reply: Reply) => void = () => undefined;
  client.auth.getSession.mockImplementationOnce(() => new Promise<Reply>((resolve) => (finish = resolve)));
  await fireEvent.press(screen.getByRole('button', { name: 'Try again' }));
  // The screen does not go blank, and does not change to the waiting sign.
  expect(screen.getByText(NOT_READ)).toBeOnTheScreen();
  expect(screen.queryByLabelText('Opening Persona')).toBeNull();
  expect(screen.getByRole('button', { name: 'Try again' })).toBeBusy();
  expect(screen.getByRole('button', { name: 'Try again' })).toBeDisabled();
  // A second tap while the phone is asked asks nothing more.
  await fireEvent.press(screen.getByRole('button', { name: 'Try again' }));
  expect(client.auth.getSession).toHaveBeenCalledTimes(2);
  // The read fails again: the sentence stays and the button can be pressed again.
  await act(async () => finish({ data: { session: null }, error: { message: 'made-up failure', status: 0 } }));
  expect(screen.getByText(NOT_READ)).toBeOnTheScreen();
  expect(screen.getByRole('button', { name: 'Try again' })).toBeEnabled();
  expect(screen.getByRole('button', { name: 'Try again' })).not.toBeBusy();
  expect(screen.queryByText(OUT_OF_REACH)).toBeNull();
  expect(screen.queryByRole('button', { name: 'Start a new account' })).toBeNull();
  expect(client.auth.signInAnonymously).not.toHaveBeenCalled();
  // The next read works: the account was there all along.
  client.auth.getSession.mockResolvedValueOnce({ data: { session: SESSION }, error: null });
  await fireEvent.press(screen.getByRole('button', { name: 'Try again' }));
  expect(screen.getByText('eBay')).toBeOnTheScreen();
  expect(screen.queryByText(NOT_READ)).toBeNull();
  expect(client.auth.signInAnonymously).not.toHaveBeenCalled();
});

test('a read asked for again that finds no session says the account is out of reach, and makes none', async () => {
  await AsyncStorage.setItem(MARK, '1');
  const { client } = setUp(new Error('made-up storage failure'));
  await render(<App />);
  client.auth.getSession.mockResolvedValueOnce(NONE_STORED);
  await fireEvent.press(screen.getByRole('button', { name: 'Try again' }));
  expect(screen.getByText(OUT_OF_REACH)).toBeOnTheScreen();
  expect(screen.queryByText(NOT_READ)).toBeNull();
  expect(client.auth.signInAnonymously).not.toHaveBeenCalled();
});

test('the "could not open" view scrolls, so large text cannot push its button off the screen', async () => {
  setUp(new Error('made-up storage failure'));
  await render(<App />);
  const view = scroller(screen.getByText(NOT_READ));
  expect(view).not.toBeNull();
  expect(scroller(screen.getByRole('button', { name: 'Try again' }))).toBe(view);
  expect(StyleSheet.flatten(view?.props.contentContainerStyle)).toEqual({
    flexGrow: 1, justifyContent: 'center', padding: space.l, gap: space.m,
  });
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
  expect(screen.getByText('Only this phone can open your account')).toBeOnTheScreen();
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
  expect(screen.getByText(DELETED)).toBeOnTheScreen();
  expect(screen.queryByText(OUT_OF_REACH)).toBeNull();
  expect(client.auth.signInAnonymously).toHaveBeenCalledTimes(1);
  expect(await AsyncStorage.getItem(MARK)).toBeNull();
  await fireEvent.press(screen.getByRole('button', { name: 'Start a new account' }));
  expect(client.auth.signInAnonymously).toHaveBeenCalledTimes(2);
  // The new account opens on the home screen, not on the tab the old one was left on.
  expect(screen.getByText('eBay')).toBeOnTheScreen();
  expect(await AsyncStorage.getItem(MARK)).toBe('1');
  // The new account is not said to be deleted when its own session ends later.
  await act(async () => tell(null, 'SIGNED_OUT'));
  expect(screen.getByText(OUT_OF_REACH)).toBeOnTheScreen();
});

test('a password file signs in to its sites, its logins stay on the phone, and go with the account', async () => {
  const { client, kept } = setUp();
  const state = { sites: [], dream: null, google: { status: 'connected', email: 'ada@example.com' } };
  client.rpc.mockImplementation(async (name) => ({ data: name === 'app_delete_everything' ? { deleted: true } : state, error: null }));
  client.functions.invoke.mockResolvedValue({ data: { read: ['hulu.com'], other: [] }, error: null });
  jest.mocked(pickPasswordFile).mockResolvedValue('url,username,password\nhttps://www.hulu.com,ada,made-up\nhttps://mybank.example,ada,other-one\n');
  await render(<App />);
  await fireEvent.press(screen.getByRole('button', { name: 'Choose password file' }));
  // The chat function has the sites sorted: it is sent their domains and nothing else.
  expect(client.functions.invoke.mock.calls).toEqual([['chat', { body: { sites: ['hulu.com', 'mybank.example'] } }]]);
  await fireEvent.press(screen.getByRole('button', { name: 'Sign in to hulu.com' }));
  expect(client.rpc).toHaveBeenCalledWith('app_signin_login', {
    p_site: 'hulu.com', p_username: 'ada', p_password: 'made-up', p_address: 'https://www.hulu.com/',
  });
  expect([...kept.values()].join()).toContain('made-up');
  expect([...kept.values()].join() + JSON.stringify(client.rpc.mock.calls)).not.toContain('other-one');
  await deleteEverything(client);
  expect(screen.getByText(DELETED)).toBeOnTheScreen();
  expect(kept.size).toBe(0);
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
  expect(screen.getByText(DELETED)).toBeOnTheScreen();
  expect(screen.queryByText(OUT_OF_REACH)).toBeNull();
});

test('a deleted account whose session the phone could not remove is not brought back', async () => {
  const { client, tell } = setUp();
  // The sign-out announces nothing and leaves the session where it was.
  client.auth.signOut.mockResolvedValueOnce({ error: null });
  await render(<App />);
  await deleteEverything(client);
  expect(screen.getByText(DELETED)).toBeOnTheScreen();
  expect(screen.queryByRole('button', { name: 'Delete everything' })).toBeNull();
  // A late word from the library about the old session changes nothing.
  await act(async () => tell(SESSION, 'TOKEN_REFRESHED'));
  expect(screen.getByText(DELETED)).toBeOnTheScreen();
  // Starting again makes a new account. The old session is not taken for one.
  await fireEvent.press(screen.getByRole('button', { name: 'Start a new account' }));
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
  expect(screen.getByText(DELETED)).toBeOnTheScreen();
  await fireEvent.press(screen.getByRole('button', { name: 'Start a new account' }));
  expect(screen.getByText('eBay')).toBeOnTheScreen();
  // Even when the look after the sign-out read the phone before the new session was stored.
  client.auth.getSession.mockResolvedValueOnce(NONE_STORED);
  await act(async () => finish());
  expect(screen.getByText('eBay')).toBeOnTheScreen();
  expect(screen.queryByText(OUT_OF_REACH)).toBeNull();
  expect(client.auth.signInAnonymously).toHaveBeenCalledTimes(1);
});

test('the chat comes when a dream is running, stays after it ends, and goes with the account', async () => {
  const { client, tell } = setUp();
  const dream = (status: string) => ({
    data: { ...STATE, dream: { status, started_at: null, finished_at: null, sites: 1, sites_read: 0, items_kept: 0 } },
    error: null,
  });
  // A dream that ended before the app was opened brings no chat.
  client.rpc.mockResolvedValueOnce(dream('finished'));
  await render(<App />);
  expect(screen.getAllByRole('tab').map((tab) => within(tab).getByText(/./).props.children)).toEqual(['Home', 'Account']);
  expect(screen.queryByRole('tab', { name: 'Chat' })).toBeNull();
  // The next look finds a dream running: the chat is there, between the two.
  client.rpc.mockResolvedValueOnce(dream('open'));
  await fireEvent.press(screen.getByRole('tab', { name: 'Account' }));
  await fireEvent.press(screen.getByRole('tab', { name: 'Home' }));
  await waitFor(() => expect(screen.getByRole('tab', { name: 'Chat' })).toBeOnTheScreen());
  expect(screen.getAllByRole('tab')).toHaveLength(3);
  // The dream ends. The chat stays while the app is open.
  client.rpc.mockResolvedValueOnce(dream('finished'));
  await fireEvent.press(screen.getByRole('tab', { name: 'Account' }));
  await fireEvent.press(screen.getByRole('tab', { name: 'Home' }));
  await waitFor(() => expect(screen.getByRole('button', { name: 'Start dreaming' })).toBeOnTheScreen());
  expect(screen.getByRole('tab', { name: 'Chat' })).toBeOnTheScreen();
  // The session goes: the chat goes with it, and a new session starts without one.
  await act(async () => tell(null));
  await act(async () => tell(SESSION));
  expect(screen.queryByRole('tab', { name: 'Chat' })).toBeNull();
});

test('the open tab says it is selected and the other does not, before and after switching', async () => {
  setUp();
  await render(<App />);
  expect(screen.getByRole('tab', { name: 'Home' })).toBeSelected();
  expect(screen.getByRole('tab', { name: 'Account' })).not.toBeSelected();
  await fireEvent.press(screen.getByRole('tab', { name: 'Account' }));
  expect(screen.getByRole('tab', { name: 'Account' })).toBeSelected();
  expect(screen.getByRole('tab', { name: 'Home' })).not.toBeSelected();
  await fireEvent.press(screen.getByRole('tab', { name: 'Home' }));
  expect(screen.getByRole('tab', { name: 'Home' })).toBeSelected();
  expect(screen.getByRole('tab', { name: 'Account' })).not.toBeSelected();
});

test('the open tab is tinted, a lighter pill slides to it, and each tab is a symbol over its word', async () => {
  const spring = jest.spyOn(Animated, 'spring');
  setUp();
  await render(<App />);
  /** Where the pill was last sent: the number of the tab it slides to. */
  const sentTo = () => spring.mock.calls.map(([, config]) => config.toValue).at(-1);
  const shown = (name: string, on: boolean) => {
    const tab = screen.getByRole('tab', { name });
    // Every tab is as wide as the next, so the pill fits each.
    expect(tab).toHaveStyle({ width: 92 });
    const label = within(tab).getByText(name);
    expect(label).toHaveStyle({ ...type.tiny, fontWeight: '600', color: on ? colors.accent : colors.text });
    // The bar is a fixed height: its words grow a little and no further.
    expect(label).toHaveProp('maxFontSizeMultiplier', 1.5);
    // The symbol comes first and takes the colour of the word.
    const [symbol] = tab.children;
    expect(typeof symbol === 'string' ? {} : symbol.props).toMatchObject({ tintColor: on ? colors.accent : colors.text });
  };
  const pill = screen.getByTestId('tab-pill', { includeHiddenElements: true });
  expect(pill).toHaveStyle({ position: 'absolute', width: 92, backgroundColor: 'rgba(255, 255, 255, 0.14)' });
  // It is not in the finger's way.
  expect(pill).toHaveProp('pointerEvents', 'none');
  expect(sentTo()).toBe(0);
  shown('Home', true);
  shown('Account', false);
  await fireEvent.press(screen.getByRole('tab', { name: 'Account' }));
  shown('Home', false);
  shown('Account', true);
  expect(sentTo()).toBe(1);
  expect(spring.mock.calls.at(-1)?.[1]).toMatchObject({ useNativeDriver: true });
  // The two tabs are said to be one set of tabs.
  expect(screen.getByRole('tab', { name: 'Home' }).parent).toHaveProp('accessibilityRole', 'tabbar');
  expect(screen.getByRole('tab', { name: 'Account' }).parent).toBe(screen.getByRole('tab', { name: 'Home' }).parent);
});

test('a tab shows that it is being pressed', async () => {
  setUp();
  await render(<App />);
  const tab = screen.getByRole('tab', { name: 'Home' });
  const touch = { nativeEvent: { pageX: 0, pageY: 0, timestamp: 0 }, persist: () => undefined, currentTarget: { measure: () => undefined } };
  expect(tab).not.toHaveStyle({ opacity: 0.6 });
  await fireEvent(tab, 'responderGrant', touch);
  expect(tab).toHaveStyle({ opacity: 0.6 });
  await fireEvent(tab, 'responderRelease', touch);
  await waitFor(() => expect(screen.getByRole('tab', { name: 'Home' })).not.toHaveStyle({ opacity: 0.6 }));
});
