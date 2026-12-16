import { connectBank, LOOKS } from '../src/bank';
import type { Door, State } from '../src/door';
import type { AuthBrowser } from '../src/google';

const BACKEND = 'https://backend.test';
const BACK = 'exp://127.0.0.1:8081/--/bank';
const STATE = 'a'.repeat(64);
const NONE: State = { sites: [], dream: null, name: null, google: { status: 'not_connected', email: null }, bank: { status: 'not_connected', name: null } };
const CONNECTED: State = { ...NONE, bank: { status: 'connected', name: 'First Platypus Bank' } };

function setUp(states: State[]) {
  const left = [...states];
  const door = {
    bankBegin: jest.fn(async () => STATE),
    state: jest.fn(async () => (left.length > 1 ? left.shift()! : left[0])),
  } as unknown as jest.Mocked<Door>;
  const browser: jest.MockedFunction<AuthBrowser> = jest.fn(async (_url: string, _returnTo: string) => ({ type: 'cancel' }));
  const wait = jest.fn(async (_ms: number) => undefined);
  return { door, browser, wait };
}

test('a try begins at the door, opens the backend start address, and looks until the bank is there', async () => {
  const { door, browser, wait } = setUp([NONE, NONE, CONNECTED]);
  await expect(connectBank(door, browser, BACKEND, BACK, wait)).resolves.toBe(CONNECTED);
  expect(browser).toHaveBeenCalledWith(`${BACKEND}/functions/v1/plaid/start?state=${STATE}`, BACK);
  expect(door.state).toHaveBeenCalledTimes(3);
  expect(wait).toHaveBeenCalledTimes(2);
});

test('a bank that is there at the first look is not waited for', async () => {
  const { door, browser, wait } = setUp([CONNECTED]);
  await expect(connectBank(door, browser, BACKEND, BACK, wait)).resolves.toBe(CONNECTED);
  expect([door.state.mock.calls.length, wait.mock.calls.length]).toEqual([1, 0]);
});

test('a user who closed the page without connecting gets the state as it is, after a few looks', async () => {
  const { door, browser, wait } = setUp([NONE]);
  await expect(connectBank(door, browser, BACKEND, BACK, wait)).resolves.toBe(NONE);
  expect(door.state).toHaveBeenCalledTimes(LOOKS);
});

test('what the door refuses passes through, and the browser is not opened', async () => {
  const { door, browser, wait } = setUp([NONE]);
  door.bankBegin.mockRejectedValueOnce(Object.assign(new Error('offline'), { code: 'offline' }));
  await expect(connectBank(door, browser, BACKEND, BACK, wait)).rejects.toMatchObject({ code: 'offline' });
  expect(browser).not.toHaveBeenCalled();
});
