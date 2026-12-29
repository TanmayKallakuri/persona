import { DoorError, type Door, type State } from '../src/door';
import { connectGithub } from '../src/github';
import type { AuthBrowser } from '../src/google';

const BACK = 'exp://127.0.0.1:8081/--/github';
const BACKEND = 'https://backend.test';
const STATE = 'ab'.repeat(32);
const CODE = 'cd'.repeat(32);
const TOLD: State = {
  sites: [], dream: null, name: null,
  google: { status: 'not_connected', email: null }, bank: { status: 'not_connected', name: null }, github: { status: 'connected', login: 'made-up-login' },
};

function setUp(ended: { type: string; url?: string } = { type: 'success', url: `${BACK}?github=ok&code=${CODE}` }) {
  const door = {
    githubBegin: jest.fn(async (_returnTo: string) => STATE),
    githubFinish: jest.fn(async (_code: string) => true),
    state: jest.fn(async () => TOLD),
  } as unknown as jest.Mocked<Door>;
  const browser: jest.MockedFunction<AuthBrowser> = jest.fn(async (_url: string, _returnTo: string) => ended);
  return { door, browser };
}

test('a sign-in begins at the door, opens the backend start address, hands in the link code and reads the state', async () => {
  const { door, browser } = setUp();
  await expect(connectGithub(door, browser, BACKEND, BACK)).resolves.toBe(TOLD);
  expect(door.githubBegin).toHaveBeenCalledWith(BACK);
  expect(browser.mock.calls).toEqual([[`${BACKEND}/functions/v1/github/start?state=${STATE}`, BACK]]);
  expect(door.githubFinish.mock.calls).toEqual([[CODE]]);
});

test('a user who closes the browser, or says no at GitHub, gets the state as it was and nothing is finished', async () => {
  for (const ended of [{ type: 'cancel' }, { type: 'dismiss' }, { type: 'success', url: `${BACK}?github=cancelled` }]) {
    const { door, browser } = setUp(ended);
    await expect(connectGithub(door, browser, BACKEND, BACK)).resolves.toBe(TOLD);
    expect(door.githubFinish).not.toHaveBeenCalled();
  }
});

test('a return that is not the app\u2019s own, or carries no good code, fails and sends nothing', async () => {
  for (const url of [
    undefined, BACK, `${BACK}?github=failed`, `${BACK}?github=ok`, `${BACK}?github=ok&code=short`, `${BACK}?code=${CODE}`,
    // A return of another sign-in is none of GitHub's.
    `${BACK}?google=ok&code=${CODE}`,
    `${BACK}/elsewhere?github=ok&code=${CODE}`,
    `${BACK.replace('127.0.0.1', '127.0.0.9')}?github=ok&code=${CODE}`,
  ]) {
    const { door, browser } = setUp({ type: 'success', url });
    await expect(connectGithub(door, browser, BACKEND, BACK)).rejects.toMatchObject({ code: 'github_failed' });
    expect(door.githubFinish).not.toHaveBeenCalled();
  }
});

test('a code the backend does not take is a failure, and a refusal of the door passes through', async () => {
  const { door, browser } = setUp();
  door.githubFinish.mockResolvedValueOnce(false);
  await expect(connectGithub(door, browser, BACKEND, BACK)).rejects.toMatchObject({ code: 'github_failed' });
  door.githubBegin.mockRejectedValueOnce(new DoorError('sign_in_first'));
  await expect(connectGithub(door, browser, BACKEND, BACK)).rejects.toMatchObject({ code: 'sign_in_first' });
  expect(browser).toHaveBeenCalledTimes(1);
});

test('a return address that is not the app\u2019s own opens nothing', async () => {
  for (const back of ['https://evil.test/collect', `${BACK}?x=1`, '', 'exp://evil.test:8081/--/github', 'persona://google']) {
    const { door, browser } = setUp();
    await expect(connectGithub(door, browser, BACKEND, back)).rejects.toMatchObject({ code: 'github_failed' });
    expect(door.githubBegin).not.toHaveBeenCalled();
    expect(browser).not.toHaveBeenCalled();
  }
});
