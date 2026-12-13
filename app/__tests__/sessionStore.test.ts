import { EncryptedStore } from '../src/sessionStore';

const SESSION = JSON.stringify({ access_token: 'made-up-access-token', refresh_token: 'made-up-refresh', padding: 'x'.repeat(3000) });

function setUp() {
  const keychain = new Map<string, string>();
  const storage = new Map<string, string>();
  let made = 0;
  const store = new EncryptedStore(
    {
      getItemAsync: async (key) => keychain.get(key) ?? null,
      setItemAsync: async (key, value) => void keychain.set(key, value),
      deleteItemAsync: async (key) => void keychain.delete(key),
    },
    {
      getItem: async (key) => storage.get(key) ?? null,
      setItem: async (key, value) => void storage.set(key, value),
      removeItem: async (key) => void storage.delete(key),
    },
    async (count) => {
      made += 1;
      return Uint8Array.from({ length: count }, (_, i) => (i * 7 + made * 13) % 256);
    },
  );
  return { store, keychain, storage };
}

test('what is stored comes back, and neither place holds it in the clear', async () => {
  const { store, keychain, storage } = setUp();
  await store.setItem('sb-token', SESSION);
  expect(await store.getItem('sb-token')).toBe(SESSION);
  const stored = storage.get('sb-token') ?? '';
  expect(stored).toMatch(/^[0-9a-f]+$/);
  expect(stored).not.toContain('made-up');
  expect(Buffer.from(stored, 'hex').toString('utf8')).not.toContain('made-up-access-token');
  // The keychain holds the key only: 32 bytes as hex, far under what a keychain takes.
  expect(keychain.get('sb-token')).toMatch(/^[0-9a-f]{64}$/);
});

test('every write uses a new key', async () => {
  const { store, keychain, storage } = setUp();
  await store.setItem('sb-token', SESSION);
  const [firstKey, firstValue] = [keychain.get('sb-token'), storage.get('sb-token')];
  await store.setItem('sb-token', SESSION);
  expect(keychain.get('sb-token')).not.toBe(firstKey);
  expect(storage.get('sb-token')).not.toBe(firstValue);
  expect(await store.getItem('sb-token')).toBe(SESSION);
});

test('nothing stored reads as null', async () => {
  const { store } = setUp();
  expect(await store.getItem('sb-token')).toBeNull();
});

test('a value with no key, or a key with no value, reads as null', async () => {
  const { store, keychain, storage } = setUp();
  await store.setItem('sb-token', SESSION);
  keychain.delete('sb-token');
  expect(await store.getItem('sb-token')).toBeNull();
  await store.setItem('sb-token', SESSION);
  storage.delete('sb-token');
  expect(await store.getItem('sb-token')).toBeNull();
});

test('a value that cannot be read is removed and reads as null', async () => {
  const { store, keychain, storage } = setUp();
  await store.setItem('sb-token', SESSION);
  storage.set('sb-token', 'not hex at all');
  expect(await store.getItem('sb-token')).toBeNull();
  expect(storage.has('sb-token')).toBe(false);
  expect(keychain.has('sb-token')).toBe(false);
});

test('removing takes the value and its key away', async () => {
  const { store, keychain, storage } = setUp();
  await store.setItem('sb-token', SESSION);
  await store.removeItem('sb-token');
  expect([keychain.size, storage.size]).toEqual([0, 0]);
});

test('a phone that gives no full key stores nothing', async () => {
  const keychain = new Map<string, string>();
  const storage = new Map<string, string>();
  const store = new EncryptedStore(
    { getItemAsync: async () => null, setItemAsync: async (k, v) => void keychain.set(k, v), deleteItemAsync: async () => undefined },
    { getItem: async () => null, setItem: async (k, v) => void storage.set(k, v), removeItem: async () => undefined },
    async () => new Uint8Array(16),
  );
  await expect(store.setItem('sb-token', SESSION)).rejects.toThrow();
  expect([keychain.size, storage.size]).toEqual([0, 0]);
});
