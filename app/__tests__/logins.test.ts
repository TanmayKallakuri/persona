import { loginsFrom, makeKeptLogins, siteOf, type Login, type Store } from '../src/logins';

/** Every login here is made up. */
const read = (text: string) =>
  loginsFrom(text)?.found.map(({ site, logins }) => [site, ...logins.map((one) => `${one.username}|${one.password}|${one.host}|${one.address}`)]);

test('the exports of browsers and password managers are read, whatever they call the columns', () => {
  for (const text of [
    'name,url,username,password,note\nBest Buy,https://www.bestbuy.com/identity,ada@example.com,made-up-1,\n',
    '\uFEFFTitle,URL,Username,Password,Notes,OTPAuth\r\nBest Buy,https://www.bestbuy.com/identity,ada@example.com,made-up-1,,\r\n',
    '"url","username","password","httpRealm"\n"https://www.bestbuy.com/identity","ada@example.com","made-up-1",""',
    'folder,type,name,login_uri,login_username,login_password\n,login,Best Buy,https://www.bestbuy.com/identity,ada@example.com,made-up-1',
  ]) {
    expect(read(text)).toEqual([['bestbuy.com', 'ada@example.com|made-up-1|www.bestbuy.com|https://www.bestbuy.com/identity']]);
  }
});

test('a password with commas, quotes, spaces and line breaks comes through as it is', () => {
  const text = 'url,username,password\nhttps://www.bestbuy.com,ada," a,b""c\nd "\nhttps://www.bestbuy.com,bob,p"q';
  expect(loginsFrom(text)?.found[0].logins.map((one) => one.password)).toEqual([' a,b"c\nd ', 'p"q']);
});

test('the file names the sites: each login belongs to the domain it was saved for', () => {
  const rows = [
    'https://www.amazon.com/ap/signin,ada,made-up-2',
    'https://na.primevideo.com/,ada,made-up-3',
    'https://amazon.com,ada,made-up-2', // the same login once more
    'https://amazon.com.other.example/,ada,made-up-4',
    'https://notamazon.com/?next=https://www.amazon.com,ada,made-up-5',
    'https://www.amazon.com,,made-up-6', // no username, no password, and one too long: no login
    'https://www.amazon.com,ada,',
    `https://www.amazon.com,ada,${'x'.repeat(301)}`,
    'https://www.amazon.com',
  ];
  const found = loginsFrom(`url,username,password\n${rows.join('\n')}\n`);
  expect(found?.found.map(({ site, logins }) => [site, logins.map((one) => one.password)])).toEqual([
    ['amazon.com', ['made-up-2']], ['primevideo.com', ['made-up-3']], ['other.example', ['made-up-4']], ['notamazon.com', ['made-up-5']],
  ]);
  expect(found?.others).toBe(0);
});

test('the address goes along without what stands behind its path, and only when it is a plain https one', () => {
  const address = (saved: string) => loginsFrom(`url,username,password\n${saved},ada,made-up`)?.found[0]?.logins[0].address;
  expect(address('https://www.hulu.com/login?next=/a&token=made-up#top')).toBe('https://www.hulu.com/login');
  expect(address('HTTPS://ada:made-up@WWW.Hulu.com')).toBe('https://www.hulu.com/');
  for (const saved of ['http://www.hulu.com/login', 'https://www.hulu.com:8443/login', `https://www.hulu.com/${'x'.repeat(300)}`]) {
    expect(address(saved)).toBeNull(); // the sign-in then begins at the site's front door
  }
});

test('a site is a domain a person can own, and never Google, GitHub or an ending such as co.uk', () => {
  for (const [host, site] of [
    ['www.hulu.com', 'hulu.com'], ['hulu.com', 'hulu.com'], ['a.b.c.shop.example', 'shop.example'],
    ['www.bbc.co.uk', 'bbc.co.uk'], ['bbc.co.uk', 'bbc.co.uk'], ['shop.example.com.au', 'example.com.au'], ['www.example.ne.jp', 'example.ne.jp'],
  ]) {
    expect(siteOf(host)).toBe(site);
  }
  for (const host of [
    'accounts.google.com', 'google.co.uk', 'www.youtube.com', 'github.com', 'gist.github.com', 'mail.gmail.com',
    'co.uk', 'com', 'localhost', '192.168.1.1', 'bad_name.com', `${'x'.repeat(61)}.com`, '',
  ]) {
    expect(siteOf(host)).toBeNull();
  }
  // Those are counted, and so is what a browser cannot open.
  const rows = ['https://accounts.google.com', 'android://made-up@com.hulu.plus/', 'not an address', 'https://192.168.1.1'];
  expect(loginsFrom(`url,username,password\n${rows.map((url) => `${url},ada,made-up`).join('\n')}`)).toEqual({ found: [], others: 4 });
});

test('a file that is no password file is none', () => {
  for (const text of ['', 'a letter to Ada', 'Title,Date\nA film,1/2/26', 'url,username\nhttps://www.bestbuy.com,ada', `url,username,password\n${'x'.repeat(5_000_001)}`]) {
    expect(loginsFrom(text)).toBeNull();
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
const login = (username: string, password: string, address: string | null = null): Login => ({ username, password, address });

test('the picked logins are kept by site, a newer one takes the place of the old, and all go together', async () => {
  const { kept, logins: keeper } = made();
  expect(await keeper.get('hulu.com')).toBeNull();
  await keeper.keep([{ site: 'hulu.com', login: login('ada', 'old') }, { site: 'etsy.com', login: login('ada', 'made-up') }]);
  await keeper.keep([{ site: 'hulu.com', login: login('bob', 'new', 'https://hulu.com/login') }]);
  expect(await keeper.get('hulu.com')).toEqual(login('bob', 'new', 'https://hulu.com/login'));
  expect(await keeper.get('etsy.com')).toEqual(login('ada', 'made-up'));
  await keeper.forget();
  expect(await keeper.get('etsy.com')).toBeNull();
  expect(kept.size).toBe(0);
});

test('a phone that cannot read what it kept holds no login, and can keep new ones', async () => {
  const { store } = made();
  const keeper = makeKeptLogins({ ...store, getItem: async () => { throw new Error('made-up failure'); } });
  expect(await keeper.get('hulu.com')).toBeNull();
  await expect(keeper.keep([{ site: 'hulu.com', login: login('ada', 'x') }])).resolves.toBeUndefined();
});
