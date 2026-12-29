import { DoorError, type Door, type State } from '../src/door';
import { signInOnSite } from '../src/site';

const PAGE = 'https://kernel.invalid/live/view?token=made-up';
const STATE: State = { sites: [], dream: null, name: null, google: { status: 'not_connected', email: null }, bank: { status: 'not_connected', name: null } };

function setUp(url: string | null = PAGE) {
  const order: string[] = [];
  const door = {
    signinView: jest.fn(async (_site: string) => {
      order.push('asked for the address');
      return url;
    }),
    signinDone: jest.fn(async (_site: string) => {
      order.push('said done');
    }),
    state: jest.fn(async () => {
      order.push('read the state');
      return STATE;
    }),
  } as unknown as jest.Mocked<Door>;
  const browser = jest.fn(async (_url: string) => {
    order.push('browser closed');
  });
  return { door, browser, order };
}

test('the address is opened, and closing the page says nothing to the backend: the state is read', async () => {
  const { door, browser, order } = setUp();
  await expect(signInOnSite(door, browser, 'bestbuy')).resolves.toBe(STATE);
  expect(browser).toHaveBeenCalledTimes(1);
  expect(browser).toHaveBeenCalledWith(PAGE);
  expect(door.signinView).toHaveBeenCalledWith('bestbuy');
  // The user may only be fetching a code: the sign-in goes on.
  expect(door.signinDone).not.toHaveBeenCalled();
  expect(order).toEqual(['asked for the address', 'browser closed', 'read the state']);
});

test('with no page waiting nothing is opened and nothing is said to the backend', async () => {
  const { door, browser } = setUp(null);
  await expect(signInOnSite(door, browser, 'bestbuy')).rejects.toMatchObject({ code: 'signin_page_gone' });
  expect(browser).not.toHaveBeenCalled();
  expect(door.signinDone).not.toHaveBeenCalled();
});

test('a browser that fails, or a door that refuses, passes its error on', async () => {
  const first = setUp();
  first.browser.mockRejectedValueOnce(new Error('made up'));
  await expect(signInOnSite(first.door, first.browser, 'bestbuy')).rejects.toThrow('made up');
  expect(first.door.signinDone).not.toHaveBeenCalled();
  const second = setUp();
  second.door.signinView.mockRejectedValueOnce(new DoorError('offline'));
  await expect(signInOnSite(second.door, second.browser, 'bestbuy')).rejects.toMatchObject({ code: 'offline' });
});
