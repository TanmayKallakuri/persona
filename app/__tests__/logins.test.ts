import type { Site } from '../src/door';
import { loginsFrom, makeKeptLogins, type Store } from '../src/logins';

/** Every login here is made up. */
const site = (key: string, ...loginHosts: string[]): Site => ({ site: key, status: 'not_connected', paused: false, loginHosts });
const BESTBUY = site('bestbuy', 'bestbuy.com');
const PRIME = site('primevideo', 'amazon.com', 'primevideo.com');
const SITES = [BESTBUY, PRIME];

const logins = (text: string) =>
  loginsFrom(text, SITES)?.found.map(({ site: at, logins: all }) => [at.site, ...all.map((one) => `${one.username}|${one.password}|${one.host}`)]);

test('the exports of browsers and password managers are read, whatever they call the columns', () => {
  const expected = [['bestbuy', 'ada@example.com|made-up-1|www.bestbuy.com']];
  for (const text of [
    'name,url,username,password,note\nBest Buy,https://www.bestbuy.com/identity,ada@example.com,made-up-1,\n',
    '\uFEFFTitle,URL,Username,Password,Notes,OTPAuth\r\nBest Buy,https://www.bestbuy.com/,ada@example.com,made-up-1,,\r\n',
    '"url","username","password","httpRealm"\n"https://www.bestbuy.com","ada@example.com","made-up-1",""',
    'folder,type,name,login_uri,login_username,login_password\n,login,Best Buy,https://www.bestbuy.com,ada@example.com,made-up-1',
  ]) {
    expect(logins(text)).toEqual(expected);
  }
});

test('a password with commas, quotes, spaces and line breaks comes through as it is', () => {
  const text = 'url,username,password\nhttps://www.bestbuy.com,ada," a,b""c\nd "\nhttps://www.bestbuy.com,bob,p"q';
  expect(loginsFrom(text, SITES)?.found[0].logins.map((one) => one.password)).toEqual([' a,b"c\nd ', 'p"q']);
});

test('a login belongs to a site only by its host, and the others are counted', () => {
  const rows = [
    'https://www.amazon.com/ap/signin,ada,made-up-2',
    'https://na.primevideo.com/,ada,made-up-3',
    'https://amazon.com,ada,made-up-2', // the same login once more
    'https://bestbuy.com.other.example/,ada,made-up-4',
    'https://notbestbuy.com/,ada,made-up-5',
    'https://other.example/?next=https://www.bestbuy.com,ada,made-up-6',
    'android://made-up@com.bestbuy.android/,ada,made-up-7',
    'not an address,ada,made-up-8',
    'https://www.bestbuy.com,,made-up-9', // no username, no password, and one too long: no login
    'https://www.bestbuy.com,ada,',
    `https://www.bestbuy.com,ada,${'x'.repeat(301)}`,
    'https://www.bestbuy.com',
  ];
  const read = loginsFrom(`url,username,password\n${rows.join('\n')}\n`, SITES);
  expect(read?.found.map((one) => one.site.site)).toEqual(['primevideo']);
  expect(read?.found[0].logins.map((one) => [one.host, one.password])).toEqual([['www.amazon.com', 'made-up-2'], ['na.primevideo.com', 'made-up-3']]);
  expect(read?.others).toBe(5);
  // A site the backend names no login domain for takes none.
  expect(loginsFrom('url,username,password\nhttps://www.bestbuy.com,ada,x', [{ site: 'bestbuy', status: 'new', paused: false }])).toEqual({ found: [], others: 1 });
});

test('a file that is no password file is none', () => {
  for (const text of ['', 'a letter to Ada', 'Title,Date\nA film,1/2/26', 'url,username\nhttps://www.bestbuy.com,ada', `url,username,password\n${'x'.repeat(5_000_001)}`]) {
    expect(loginsFrom(text, SITES)).toBeNull();
  }
});

function made() {
  const kept = new Map<string, string>();
  const store: Store = {
    getItem: async (key) => kept.get(key) ?? null,
    setItem: async (key, value) => void kept.set(key, value),
    removeItem: async (key) => void kept.delete(key),
  };
  return { kept, store, logins: makeKeptLogins(store) };
}

test('the picked logins are kept by site, a newer one takes the place of the old, and all go together', async () => {
  const { kept, logins: keeper } = made();
  expect(await keeper.get('bestbuy')).toBeNull();
  await keeper.keep([{ site: BESTBUY, login: { username: 'ada', password: 'old' } }, { site: PRIME, login: { username: 'ada', password: 'made-up' } }]);
  await keeper.keep([{ site: BESTBUY, login: { username: 'bob', password: 'new' } }]);
  expect(await keeper.get('bestbuy')).toEqual({ username: 'bob', password: 'new' });
  expect(await keeper.get('primevideo')).toEqual({ username: 'ada', password: 'made-up' });
  await keeper.forget();
  expect(await keeper.get('primevideo')).toBeNull();
  expect(kept.size).toBe(0);
});

test('a phone that cannot read what it kept holds no login, and can keep new ones', async () => {
  const { store } = made();
  const keeper = makeKeptLogins({ ...store, getItem: async () => { throw new Error('made-up failure'); } });
  expect(await keeper.get('bestbuy')).toBeNull();
  await expect(keeper.keep([{ site: BESTBUY, login: { username: 'ada', password: 'x' } }])).resolves.toBeUndefined();
});
