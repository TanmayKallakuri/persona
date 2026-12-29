import AsyncStorage from '@react-native-async-storage/async-storage';
import { createClient } from '@supabase/supabase-js';
import * as SecureStore from 'expo-secure-store';
import { AppState } from 'react-native';

import { EncryptedStore } from '../src/sessionStore';
import { makeClient, phoneStore } from '../src/supabase';

jest.mock('react-native-url-polyfill/auto', () => ({}));
jest.mock('@supabase/supabase-js', () => ({
  createClient: jest.fn(() => ({ auth: { startAutoRefresh: jest.fn(), stopAutoRefresh: jest.fn() } })),
}));
jest.mock('expo-secure-store', () => {
  const kept = new Map<string, string>();
  return {
    WHEN_UNLOCKED_THIS_DEVICE_ONLY: 'only-unlocked-and-only-this-phone',
    ALWAYS: 'always',
    getItemAsync: jest.fn(async (key: string) => kept.get(key) ?? null),
    setItemAsync: jest.fn(async (key: string, value: string) => void kept.set(key, value)),
    deleteItemAsync: jest.fn(async (key: string) => void kept.delete(key)),
  };
});
jest.mock('expo-crypto', () => ({
  getRandomBytesAsync: jest.fn(async (count: number) => Uint8Array.from({ length: count }, (_, i) => (i * 7 + 3) % 256)),
}));
jest.mock('@react-native-async-storage/async-storage', () => {
  const kept = new Map<string, string>();
  return {
    __esModule: true,
    default: {
      getItem: jest.fn(async (key: string) => kept.get(key) ?? null),
      setItem: jest.fn(async (key: string, value: string) => void kept.set(key, value)),
      removeItem: jest.fn(async (key: string) => void kept.delete(key)),
    },
  };
});

const CONFIG = { supabaseUrl: 'https://project.example', supabaseKey: 'sb_publishable_made_up' };
const ON_THIS_PHONE = { keychainAccessible: 'only-unlocked-and-only-this-phone' };

test('the client keeps the session in the encrypted store and looks for no session in a link', () => {
  makeClient(CONFIG);
  expect(createClient).toHaveBeenCalledWith(CONFIG.supabaseUrl, CONFIG.supabaseKey, {
    auth: { storage: expect.any(EncryptedStore), autoRefreshToken: true, persistSession: true, detectSessionInUrl: false },
  });
});

test('the logins the user imported are kept the way the session is: encrypted, with the key on this phone', async () => {
  const store = phoneStore();
  await store.setItem('persona.logins', 'a made-up login');
  expect(await store.getItem('persona.logins')).toBe('a made-up login');
  expect(await AsyncStorage.getItem('persona.logins')).not.toContain('made-up');
  expect(SecureStore.setItemAsync).toHaveBeenLastCalledWith('persona.logins.key', expect.stringMatching(/^[0-9a-f]{64}$/), ON_THIS_PHONE);
});

test('the key that reads the session is readable only on this phone and only while it is unlocked', async () => {
  makeClient(CONFIG);
  const store: EncryptedStore = jest.mocked(createClient).mock.calls.at(-1)?.[2]?.auth?.storage as EncryptedStore;
  await store.setItem('sb-session', 'a made-up session');
  expect(await store.getItem('sb-session')).toBe('a made-up session');
  await store.removeItem('sb-session');
  // The one kept key (step BC), under a name of its own beside the value's.
  expect(SecureStore.setItemAsync).toHaveBeenCalledWith('sb-session.key', expect.stringMatching(/^[0-9a-f]{64}$/), ON_THIS_PHONE);
  expect(SecureStore.getItemAsync).toHaveBeenCalledWith('sb-session.key', ON_THIS_PHONE);
  expect(SecureStore.deleteItemAsync).toHaveBeenCalledWith('sb-session.key', ON_THIS_PHONE);
  for (const call of [
    ...jest.mocked(SecureStore.setItemAsync).mock.calls,
    ...jest.mocked(SecureStore.getItemAsync).mock.calls,
    ...jest.mocked(SecureStore.deleteItemAsync).mock.calls,
  ]) {
    expect(call.at(-1)).toEqual(ON_THIS_PHONE);
  }
});

test('the session is renewed only while the app is in front', () => {
  const listen = jest.spyOn(AppState, 'addEventListener');
  const client = makeClient(CONFIG);
  const changed = listen.mock.calls.at(-1)?.[1] as (state: string) => void;
  changed('active');
  expect(client.auth.startAutoRefresh).toHaveBeenCalledTimes(1);
  expect(client.auth.stopAutoRefresh).not.toHaveBeenCalled();
  changed('background');
  changed('inactive');
  expect(client.auth.startAutoRefresh).toHaveBeenCalledTimes(1);
  expect(client.auth.stopAutoRefresh).toHaveBeenCalledTimes(2);
});
