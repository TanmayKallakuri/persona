import { act, fireEvent, render, screen } from '@testing-library/react-native';

import App from '../App';
import { configFromBuild } from '../src/config';
import { makeClient } from '../src/supabase';

jest.mock('../src/Pulse', () => ({ Pulse: () => null }));
jest.mock('../src/supabase', () => ({ makeClient: jest.fn() }));
jest.mock('../src/config', () => ({ configFromBuild: jest.fn() }));
jest.mock('react-native-safe-area-context', () => jest.requireActual('react-native-safe-area-context/jest/mock').default);

const SESSION = { user: { email: 'sam@example.com' } };
const STATE = { sites: [{ site: 'ebay', status: 'not_connected', paused: false }], dream: null };
const NOT_SIGNED_IN = { data: null, error: { message: 'permission denied for function app_state', code: '42501' }, status: 401 };
const SIGN_IN_DOUBTED = 'We could not confirm your sign-in. Try again.';

type Reply = { data: unknown; error: unknown; status?: number };

/** A made-up backend client: what the phone holds, and what the backend answers. */
function setUp(held: Reply | Error = { data: { session: SESSION }, error: null }) {
  let tell: (event: string, session: unknown) => void = () => undefined;
  const unsubscribe = jest.fn();
  const client = {
    rpc: jest.fn(async (_name: string, _args: unknown): Promise<Reply> => ({ data: STATE, error: null })),
    auth: {
      getSession: jest.fn(async (): Promise<Reply> => {
        if (held instanceof Error) throw held;
        return held;
      }),
      onAuthStateChange: jest.fn((listener: typeof tell) => {
        tell = listener;
        return { data: { subscription: { unsubscribe } } };
      }),
      refreshSession: jest.fn(async (): Promise<Reply> => ({ data: { session: SESSION }, error: null })),
      signInWithOtp: jest.fn(async () => ({ error: null })),
      verifyOtp: jest.fn(async () => ({ error: null })),
      // As the real client does, a sign-out is announced to whoever listens.
      signOut: jest.fn(async (_args: unknown) => {
        tell('SIGNED_OUT', null);
        return { error: null };
      }),
    },
  };
  jest.mocked(configFromBuild).mockReturnValue({ supabaseUrl: 'https://project.example', supabaseKey: 'sb_publishable_made_up' });
  jest.mocked(makeClient).mockReturnValue(client as never);
  return { client, unsubscribe, tell: (session: unknown) => tell('CHANGED', session) };
}

afterEach(() => jest.clearAllMocks());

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

test('a phone that holds no session shows the sign-in screen and calls no function', async () => {
  const { client } = setUp({ data: { session: null }, error: null });
  await render(<App />);
  expect(screen.getByLabelText('Your email')).toBeOnTheScreen();
  expect(client.rpc).not.toHaveBeenCalled();
});

test('a stored session that cannot be read shows the sign-in screen', async () => {
  setUp(new Error('made-up storage failure'));
  await render(<App />);
  expect(screen.getByLabelText('Your email')).toBeOnTheScreen();
});

test('a phone that holds a session shows the home screen, read through the one function', async () => {
  const { client } = setUp();
  await render(<App />);
  expect(screen.getByText('eBay')).toBeOnTheScreen();
  expect(client.rpc.mock.calls).toEqual([['app_state', undefined]]);
});

test('a backend that answers as if nobody were signed in does not cost the phone its session', async () => {
  const { client } = setUp();
  client.rpc.mockResolvedValue(NOT_SIGNED_IN);
  await render(<App />);
  expect(screen.getByRole('alert')).toHaveTextContent(SIGN_IN_DOUBTED);
  // The sign-in service was asked for a new token, then the phone was asked again. It still
  // holds the session: the user stays where they are.
  expect(client.auth.refreshSession).toHaveBeenCalledTimes(1);
  expect(client.auth.getSession).toHaveBeenCalledTimes(2);
  expect(client.auth.refreshSession.mock.invocationCallOrder[0]).toBeLessThan(
    client.auth.getSession.mock.invocationCallOrder[1],
  );
  expect(client.auth.signOut).not.toHaveBeenCalled();
  expect(screen.queryByLabelText('Your email')).toBeNull();
  // The next read works, and nothing had to be signed in again.
  client.rpc.mockResolvedValue({ data: STATE, error: null });
  await act(async () => screen.getByTestId('home').props.refreshControl.props.onRefresh());
  expect(screen.getByText('eBay')).toBeOnTheScreen();
  expect(screen.queryByRole('alert')).toBeNull();
});

test('when the phone holds no session any more, the sign-in screen is shown', async () => {
  const { client } = setUp();
  client.rpc.mockResolvedValue(NOT_SIGNED_IN);
  client.auth.getSession
    .mockResolvedValueOnce({ data: { session: SESSION }, error: null })
    .mockResolvedValueOnce({ data: { session: null }, error: null });
  await render(<App />);
  expect(screen.getByLabelText('Your email')).toBeOnTheScreen();
  expect(client.auth.signOut).not.toHaveBeenCalled();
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
  expect(screen.getByRole('alert')).toHaveTextContent(SIGN_IN_DOUBTED);
  expect(screen.queryByLabelText('Your email')).toBeNull();
  expect(client.auth.signOut).not.toHaveBeenCalled();
});

test('a session that could not be looked at is not taken for a session that is gone', async () => {
  const { client } = setUp();
  client.rpc.mockResolvedValue(NOT_SIGNED_IN);
  client.auth.getSession
    .mockResolvedValueOnce({ data: { session: SESSION }, error: null })
    .mockResolvedValueOnce({ data: { session: null }, error: { message: 'made-up failure' } })
    .mockRejectedValueOnce(new Error('made-up failure'));
  await render(<App />);
  expect(screen.getByRole('alert')).toHaveTextContent(SIGN_IN_DOUBTED);
  await act(async () => screen.getByTestId('home').props.refreshControl.props.onRefresh());
  expect(client.auth.getSession).toHaveBeenCalledTimes(3);
  expect(screen.getByRole('alert')).toHaveTextContent(SIGN_IN_DOUBTED);
  expect(screen.queryByLabelText('Your email')).toBeNull();
});

test('signing in and out somewhere else in the app changes the screen', async () => {
  const { tell, unsubscribe } = setUp({ data: { session: null }, error: null });
  await render(<App />);
  await act(async () => tell(SESSION));
  expect(screen.getByText('eBay')).toBeOnTheScreen();
  await act(async () => tell(null));
  expect(screen.getByLabelText('Your email')).toBeOnTheScreen();
  await screen.unmount();
  expect(unsubscribe).toHaveBeenCalledTimes(1);
});

test('the account tab shows who is signed in, and signing out there ends the session of this phone only', async () => {
  const { client } = setUp();
  await render(<App />);
  await fireEvent.press(screen.getByRole('tab', { name: 'Account' }));
  expect(screen.getByText('sam@example.com')).toBeOnTheScreen();
  await fireEvent.press(screen.getByRole('button', { name: 'Sign out' }));
  expect(client.auth.signOut).toHaveBeenCalledWith({ scope: 'local' });
  expect(screen.getByLabelText('Your email')).toBeOnTheScreen();
  expect(client.rpc.mock.calls.map(([name]) => name)).toEqual(['app_state']);
});
