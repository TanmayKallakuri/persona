import * as aesjs from 'aes-js';

import { EncryptedStore } from '../src/sessionStore';

const SESSION = JSON.stringify({ access_token: 'made-up-access-token', refresh_token: 'made-up-refresh', padding: 'x'.repeat(3000) });
const KEPT = 'sb-token.key';

type Places = { keychain: Map<string, string>; storage: Map<string, string> };

/** A store over the given places. `wait`: how long each step of the phone takes. */
function storeOver({ keychain, storage }: Places, seed = 0, wait = 0) {
  const slow = <T>(value: T) => (wait ? new Promise<T>((resolve) => setTimeout(() => resolve(value), wait)) : Promise.resolve(value));
  let made = seed;
  return new EncryptedStore(
    {
      getItemAsync: async (key) => slow(keychain.get(key) ?? null),
      setItemAsync: async (key, value) => void (await slow(null), keychain.set(key, value)),
      deleteItemAsync: async (key) => void (await slow(null), keychain.delete(key)),
    },
    {
      getItem: async (key) => slow(storage.get(key) ?? null),
      setItem: async (key, value) => void (await slow(null), storage.set(key, value)),
      removeItem: async (key) => void (await slow(null), storage.delete(key)),
    },
    async (count) => {
      made += 1;
      return Uint8Array.from({ length: count }, (_, i) => (i * 7 + made * 13) % 256);
    },
  );
}

function setUp() {
  const places: Places = { keychain: new Map(), storage: new Map() };
  return { store: storeOver(places), ...places };
}

/** A value as the store wrote it before step BC: the key of that one write under the
 * value's own name, and the value as hex with nothing in front. */
function writeTheOldWay({ keychain, storage }: Places, value: string) {
  const key = Uint8Array.from({ length: 32 }, (_, i) => (i * 5 + 3) % 256);
  const cipher = new aesjs.ModeOfOperation.ctr(key, new aesjs.Counter(1));
  keychain.set('sb-token', aesjs.utils.hex.fromBytes(key));
  storage.set('sb-token', aesjs.utils.hex.fromBytes(cipher.encrypt(aesjs.utils.utf8.toBytes('persona1:' + encodeURIComponent(value)))));
}

test('what is stored comes back, and neither place holds it in the clear', async () => {
  const { store, keychain, storage } = setUp();
  await store.setItem('sb-token', SESSION);
  expect(await store.getItem('sb-token')).toBe(SESSION);
  const stored = storage.get('sb-token') ?? '';
  // A version, the starting block, the value: all of it hex but the two marks.
  expect(stored).toMatch(/^2:[0-9a-f]{32}:[0-9a-f]+$/);
  expect(stored).not.toContain('made-up');
  expect(Buffer.from(stored.split(':')[2], 'hex').toString('utf8')).not.toContain('made-up-access-token');
  // The keychain holds the key only: 32 bytes as hex, far under what a keychain takes.
  expect([...keychain.keys()]).toEqual([KEPT]);
  expect(keychain.get(KEPT)).toMatch(/^[0-9a-f]{64}$/);
});

test('the key is made once and kept, and every write starts from a new block', async () => {
  const { store, keychain, storage } = setUp();
  await store.setItem('sb-token', SESSION);
  const [key, first] = [keychain.get(KEPT), storage.get('sb-token') ?? ''];
  await store.setItem('sb-token', SESSION);
  const second = storage.get('sb-token') ?? '';
  expect(keychain.get(KEPT)).toBe(key);
  // The same words under the same key are stored differently each time.
  expect(second.split(':')[1]).not.toBe(first.split(':')[1]);
  expect(second.split(':')[2]).not.toBe(first.split(':')[2]);
  expect(await store.getItem('sb-token')).toBe(SESSION);
});

test('nothing stored reads as null', async () => {
  const { store } = setUp();
  expect(await store.getItem('sb-token')).toBeNull();
});

test('a value with no key reads as null and is left where it is, and a key with no value reads as null', async () => {
  const { store, keychain, storage } = setUp();
  await store.setItem('sb-token', SESSION);
  const key = keychain.get(KEPT) ?? '';
  keychain.delete(KEPT);
  expect(await store.getItem('sb-token')).toBeNull();
  expect(storage.has('sb-token')).toBe(true);
  keychain.set(KEPT, key);
  expect(await store.getItem('sb-token')).toBe(SESSION);
  storage.delete('sb-token');
  expect(await store.getItem('sb-token')).toBeNull();
});

test('a value that cannot be read is removed and reads as null, and the kept key stays', async () => {
  for (const broken of ['not hex at all', '2:zz:00', '2:' + '0'.repeat(32) + ':', '2:' + '0'.repeat(32) + ':abcdef']) {
    const { store, keychain, storage } = setUp();
    await store.setItem('sb-token', SESSION);
    const key = keychain.get(KEPT);
    storage.set('sb-token', broken);
    if (!broken.startsWith('2:')) keychain.set('sb-token', 'ab'.repeat(32)); // an old value needs its old key to be tried at all
    expect(await store.getItem('sb-token')).toBeNull();
    expect(storage.has('sb-token')).toBe(false);
    expect(keychain.has('sb-token')).toBe(false);
    // Another writer may be about to store with it.
    expect(keychain.get(KEPT)).toBe(key);
    await store.setItem('sb-token', SESSION);
    expect(await store.getItem('sb-token')).toBe(SESSION);
  }
});

test('removing takes the value and every key away', async () => {
  const places: Places = { keychain: new Map(), storage: new Map() };
  const store = storeOver(places);
  await store.setItem('sb-token', SESSION);
  places.keychain.set('sb-token', 'ab'.repeat(32)); // a key left from before step BC
  await store.removeItem('sb-token');
  expect([places.keychain.size, places.storage.size]).toEqual([0, 0]);
});

test('a phone that gives no full key, or no full starting block, stores nothing', async () => {
  for (const sizes of [[16], [32, 8]]) {
    const keychain = new Map<string, string>();
    const storage = new Map<string, string>();
    let asked = 0;
    const store = new EncryptedStore(
      { getItemAsync: async (k) => keychain.get(k) ?? null, setItemAsync: async (k, v) => void keychain.set(k, v), deleteItemAsync: async () => undefined },
      { getItem: async () => null, setItem: async (k, v) => void storage.set(k, v), removeItem: async () => undefined },
      async () => new Uint8Array(sizes[asked++] ?? 0),
    );
    await expect(store.setItem('sb-token', SESSION)).rejects.toThrow();
    expect(storage.size).toBe(0);
  }
});

test('a value read with another key is removed and reads as null', async () => {
  const { store, keychain, storage } = setUp();
  await store.setItem('sb-token', SESSION);
  keychain.set(KEPT, 'ab'.repeat(32)); // a key of the right shape that is not this value's key
  expect(await store.getItem('sb-token')).toBeNull();
  expect(storage.size).toBe(0);
});

test('a value changed in storage does not come back as a session', async () => {
  const { store, storage } = setUp();
  await store.setItem('sb-token', SESSION);
  const [version, block, value] = (storage.get('sb-token') ?? '').split(':');
  storage.set('sb-token', [version, block, (value[0] === '0' ? '1' : '0') + value.slice(1)].join(':')); // the first character of the mark
  expect(await store.getItem('sb-token')).toBeNull();
});

test('characters of every kind come back as they went in', async () => {
  const { store } = setUp();
  const value = JSON.stringify({ name: 'Zo\u00eb \u6f22\u5b57 \ud83d\ude00 \ud835\udcb3', percent: '100% %41 +' });
  await store.setItem('sb-token', value);
  expect(await store.getItem('sb-token')).toBe(value);
});

test('a read that comes in the middle of a write sees the old value or the new one, never a mix', async () => {
  const store = storeOver({ keychain: new Map(), storage: new Map() }, 0, 5);
  await store.setItem('sb-token', 'first');
  const [, during, , after] = await Promise.all([
    store.setItem('sb-token', 'second'),
    store.getItem('sb-token'),
    store.setItem('sb-token', 'third'),
    store.getItem('sb-token'),
  ]);
  expect(during).toBe('second');
  expect(after).toBe('third');
  expect(await store.getItem('sb-token')).toBe('third');
});

test('a write that fails does not stop the ones after it', async () => {
  const { store, storage } = setUp();
  const original = storage.set.bind(storage);
  let fail = true;
  storage.set = (key: string, value: string) => {
    if (fail) throw new Error('made-up storage failure');
    return original(key, value);
  };
  await expect(store.setItem('sb-token', 'lost')).rejects.toThrow('made-up storage failure');
  fail = false;
  await store.setItem('sb-token', 'kept');
  expect(await store.getItem('sb-token')).toBe('kept');
});

// What lost an account on 17 December 2026: after a reload in development two clients
// were alive, each with a store of its own, and both renewed the token in the same
// moment. With a new key for every write, one store's key ended up beside the other's value.
test('two stores over the same places that write at the same moment leave a value both can read', async () => {
  for (let round = 0; round < 20; round += 1) {
    const places: Places = { keychain: new Map(), storage: new Map() };
    // Different steps for the two, so their writes cross in every order over the rounds.
    const [one, two] = [storeOver(places, 0, 1 + (round % 3)), storeOver(places, 100, 1 + ((round + 1) % 4))];
    if (round % 2) await one.setItem('sb-token', 'before'); // with a kept key already, and without one yet
    await Promise.all([one.setItem('sb-token', 'from one'), two.setItem('sb-token', 'from two')]);
    const read = await one.getItem('sb-token');
    expect(['from one', 'from two']).toContain(read);
    expect(await two.getItem('sb-token')).toBe(read);
    expect(places.storage.has('sb-token')).toBe(true);
  }
});

test('a phone killed between making the key and storing the first value has no session and can store one', async () => {
  const places: Places = { keychain: new Map(), storage: new Map() };
  const original = places.storage.set.bind(places.storage);
  let killed = true;
  places.storage.set = (key: string, value: string) => {
    if (killed) throw new Error('made-up kill');
    return original(key, value);
  };
  await expect(storeOver(places).setItem('sb-token', SESSION)).rejects.toThrow();
  expect(places.keychain.has(KEPT)).toBe(true);
  killed = false;
  const again = storeOver(places, 50); // the app, opened again
  expect(await again.getItem('sb-token')).toBeNull();
  await again.setItem('sb-token', SESSION);
  expect(await again.getItem('sb-token')).toBe(SESSION);
});

test('a session stored before step BC is still read, and the next write stores it the new way', async () => {
  const places: Places = { keychain: new Map(), storage: new Map() };
  writeTheOldWay(places, SESSION);
  const store = storeOver(places);
  expect(await store.getItem('sb-token')).toBe(SESSION);
  // Reading changed nothing.
  expect([...places.keychain.keys()]).toEqual(['sb-token']);
  await store.setItem('sb-token', SESSION);
  expect(places.storage.get('sb-token')).toMatch(/^2:/);
  expect([...places.keychain.keys()]).toEqual([KEPT]);
  expect(await store.getItem('sb-token')).toBe(SESSION);
});
