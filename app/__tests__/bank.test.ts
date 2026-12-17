import { connectBank, readReturn } from '../src/bank';
import { DoorError, type Door, type State } from '../src/door';
import type { AuthBrowser } from '../src/google';

const BACKEND = 'https://backend.test';
const BACK = 'exp://127.0.0.1:8081/--/bank';
const STATE = 'a'.repeat(64);
const CODE = 'cd'.repeat(32);
const NONE: State = { sites: [], dream: null, name: null, google: { status: 'not_connected', email: null }, bank: { status: 'not_connected', name: null } };
const CONNECTED: State = { ...NONE, bank: { status: 'connected', name: 'First Platypus Bank' } };

function setUp(ended: { type: string; url?: string } = { type: 'success', url: `${BACK}?bank=ok&code=${CODE}` }, told: State = CONNECTED) {
  const door = {
    bankBegin: jest.fn(async (_returnTo: string) => STATE),
    bankFinish: jest.fn(async (_code: string) => true),
    state: jest.fn(async () => told),
  } as unknown as jest.Mocked<Door>;
  const browser: jest.MockedFunction<AuthBrowser> = jest.fn(async (_url: string, _returnTo: string) => ended);
  return { door, browser };
}

test('a try begins at the door, opens the backend start address, hands back the link code and gives the state', async () => {
  const { door, browser } = setUp();
  await expect(connectBank(door, browser, BACKEND, BACK)).resolves.toBe(CONNECTED);
  expect(door.bankBegin).toHaveBeenCalledWith(BACK);
  expect(browser).toHaveBeenCalledTimes(1);
  expect(browser).toHaveBeenCalledWith(`${BACKEND}/functions/v1/plaid/start?state=${STATE}`, BACK);
  expect(door.bankFinish).toHaveBeenCalledWith(CODE);
  expect(door.state).toHaveBeenCalledTimes(1);
});

test('a user who closed the browser, or left the page without connecting, gets the state as it is and nothing is finished', async () => {
  for (const ended of [{ type: 'cancel' }, { type: 'dismiss' }, { type: 'locked' }, { type: 'success', url: `${BACK}?bank=cancelled` }]) {
    const { door, browser } = setUp(ended, NONE);
    await expect(connectBank(door, browser, BACKEND, BACK)).resolves.toBe(NONE);
    expect(door.bankFinish).not.toHaveBeenCalled();
  }
});

test('a return that is not the app\u2019s own, or carries no good code, fails and sends nothing', async () => {
  for (const url of [
    undefined,
    `${BACK}?bank=failed`,
    `${BACK}?bank=ok`,
    `${BACK}?bank=ok&code=short`,
    `${BACK}?bank=ok&code=${CODE.toUpperCase()}`,
    `${BACK}?code=${CODE}`,
    // Google's word is not the bank's.
    `${BACK}?google=ok&code=${CODE}`,
    `${BACK}/elsewhere?bank=ok&code=${CODE}`,
    `exp://other-host/--/bank?bank=ok&code=${CODE}`,
    `${BACK.replace('127.0.0.1', '127.0.0.9')}?bank=ok&code=${CODE}`,
    `${BACK}`,
  ]) {
    const { door, browser } = setUp({ type: 'success', url });
    await expect(connectBank(door, browser, BACKEND, BACK)).rejects.toMatchObject({ code: 'bank_failed' });
    expect(door.bankFinish).not.toHaveBeenCalled();
    expect(door.state).not.toHaveBeenCalled();
  }
});

test('a code the backend does not take is a failure', async () => {
  const { door, browser } = setUp();
  door.bankFinish.mockResolvedValueOnce(false);
  await expect(connectBank(door, browser, BACKEND, BACK)).rejects.toMatchObject({ code: 'bank_failed' });
});

test('a return address that is not the app\u2019s own opens nothing', async () => {
  for (const back of ['https://evil.test/collect', `${BACK}?x=1`, '', 'exp://evil.test:8081/--/bank', 'exp://192.168.1.20:8081/--/bank', 'persona://google']) {
    const { door, browser } = setUp();
    await expect(connectBank(door, browser, BACKEND, back)).rejects.toMatchObject({ code: 'bank_failed' });
    expect(door.bankBegin).not.toHaveBeenCalled();
    expect(browser).not.toHaveBeenCalled();
  }
});

test('what the door refuses passes through, and the browser is not opened', async () => {
  const { door, browser } = setUp();
  door.bankBegin.mockRejectedValueOnce(new DoorError('offline'));
  await expect(connectBank(door, browser, BACKEND, BACK)).rejects.toMatchObject({ code: 'offline' });
  expect(browser).not.toHaveBeenCalled();
});

test('the return is read by its own words only', () => {
  expect(readReturn(`${BACK}?bank=ok&code=${CODE}`, BACK)).toEqual({ outcome: 'ok', code: CODE });
  expect(readReturn(`${BACK}?code=${CODE}&bank=ok#fragment`, BACK)).toEqual({ outcome: 'ok', code: CODE });
  expect(readReturn(`${BACK}?bank=cancelled&code=${CODE}`, BACK)).toEqual({ outcome: 'cancelled', code: null });
  expect(readReturn(`${BACK}?bank=something`, BACK)).toEqual({ outcome: 'failed', code: null });
});
