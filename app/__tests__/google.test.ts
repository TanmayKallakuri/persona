import { DoorError, type Door } from '../src/door';
import { connectGoogle, readReturn, type AuthBrowser } from '../src/google';

const BACK = 'exp://127.0.0.1:8081/--/google';
const BACKEND = 'https://backend.test';
const STATE = 'ab'.repeat(32);
const CODE = 'cd'.repeat(32);

function setUp(ended: { type: string; url?: string } = { type: 'success', url: `${BACK}?google=ok&code=${CODE}` }) {
  const door = {
    googleBegin: jest.fn(async (_returnTo: string) => STATE),
    googleFinish: jest.fn(async (_code: string) => true),
  } as unknown as jest.Mocked<Door>;
  const browser: jest.MockedFunction<AuthBrowser> = jest.fn(async (_url: string, _returnTo: string) => ended);
  return { door, browser };
}

test('a sign-in begins at the door, opens the backend start address and ends with the link code', async () => {
  const { door, browser } = setUp();
  await expect(connectGoogle(door, browser, BACKEND, BACK)).resolves.toBe('connected');
  expect(door.googleBegin).toHaveBeenCalledWith(BACK);
  expect(browser).toHaveBeenCalledTimes(1);
  expect(browser).toHaveBeenCalledWith(`${BACKEND}/functions/v1/google/start?state=${STATE}`, BACK);
  expect(door.googleFinish).toHaveBeenCalledWith(CODE);
});

test('a user who closes the browser, or says no at Google, is not connected and nothing is finished', async () => {
  for (const ended of [{ type: 'cancel' }, { type: 'dismiss' }, { type: 'locked' }, { type: 'success', url: `${BACK}?google=cancelled` }]) {
    const { door, browser } = setUp(ended);
    await expect(connectGoogle(door, browser, BACKEND, BACK)).resolves.toBe('cancelled');
    expect(door.googleFinish).not.toHaveBeenCalled();
  }
});

test('a return that is not the app\u2019s own, or carries no good code, fails and sends nothing', async () => {
  for (const url of [
    undefined,
    `${BACK}?google=failed`,
    `${BACK}?google=ok`,
    `${BACK}?google=ok&code=short`,
    `${BACK}?google=ok&code=${CODE.toUpperCase()}`,
    `${BACK}?code=${CODE}`,
    `${BACK}/elsewhere?google=ok&code=${CODE}`,
    `exp://other-host/--/google?google=ok&code=${CODE}`,
    // As long as the app's own address, with another host in it.
    `${BACK.replace('127.0.0.1', '127.0.0.9')}?google=ok&code=${CODE}`,
    `${BACK}`,
  ]) {
    const { door, browser } = setUp({ type: 'success', url });
    await expect(connectGoogle(door, browser, BACKEND, BACK)).resolves.toBe('failed');
    expect(door.googleFinish).not.toHaveBeenCalled();
  }
});

test('a code the backend does not take is a failure', async () => {
  const { door, browser } = setUp();
  door.googleFinish.mockResolvedValueOnce(false);
  await expect(connectGoogle(door, browser, BACKEND, BACK)).resolves.toBe('failed');
});

test('a return address that is not the app\u2019s own opens nothing', async () => {
  for (const back of ['https://evil.test/collect', `${BACK}?x=1`, '', 'exp://evil.test:8081/--/google', 'persona://other']) {
    const { door, browser } = setUp();
    await expect(connectGoogle(door, browser, BACKEND, back)).resolves.toBe('failed');
    expect(door.googleBegin).not.toHaveBeenCalled();
    expect(browser).not.toHaveBeenCalled();
  }
});

test('what the door refuses passes through, and the browser is not opened', async () => {
  const { door, browser } = setUp();
  door.googleBegin.mockRejectedValueOnce(new DoorError('offline'));
  await expect(connectGoogle(door, browser, BACKEND, BACK)).rejects.toMatchObject({ code: 'offline' });
  expect(browser).not.toHaveBeenCalled();
});

test('the return is read by its own words only', () => {
  expect(readReturn(`${BACK}?google=ok&code=${CODE}`, BACK)).toEqual({ outcome: 'ok', code: CODE });
  expect(readReturn(`${BACK}?code=${CODE}&google=ok#fragment`, BACK)).toEqual({ outcome: 'ok', code: CODE });
  expect(readReturn(`${BACK}?google=cancelled&code=${CODE}`, BACK)).toEqual({ outcome: 'cancelled', code: null });
  expect(readReturn(`${BACK}?google=something`, BACK)).toEqual({ outcome: 'failed', code: null });
});
