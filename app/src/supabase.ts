/** The one backend client. It holds the publishable key and the user's own session. */

import 'react-native-url-polyfill/auto';

import AsyncStorage from '@react-native-async-storage/async-storage';
import { createClient, type SupabaseClient } from '@supabase/supabase-js';
import * as Crypto from 'expo-crypto';
import * as SecureStore from 'expo-secure-store';
import { AppState } from 'react-native';

import type { Config } from './config';
import { EncryptedStore } from './sessionStore';

// The key that reads the session stays on this phone: it does not move to another phone,
// not even through a backup, and it can be read only while the phone is unlocked.
const KEYCHAIN = { keychainAccessible: SecureStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY };
const keychain = {
  getItemAsync: (key: string) => SecureStore.getItemAsync(key, KEYCHAIN),
  setItemAsync: (key: string, value: string) => SecureStore.setItemAsync(key, value, KEYCHAIN),
  deleteItemAsync: (key: string) => SecureStore.deleteItemAsync(key, KEYCHAIN),
};

/** Keeps a value on this phone, encrypted: the session, and the logins the user imported. */
export function phoneStore(): EncryptedStore {
  return new EncryptedStore(keychain, AsyncStorage, Crypto.getRandomBytesAsync);
}

export function makeClient(config: Config): SupabaseClient {
  const client = createClient(config.supabaseUrl, config.supabaseKey, {
    auth: {
      storage: phoneStore(),
      autoRefreshToken: true,
      persistSession: true,
      detectSessionInUrl: false,
    },
  });
  // The session is refreshed only while the app is in front.
  AppState.addEventListener('change', (state) => {
    if (state === 'active') client.auth.startAutoRefresh();
    else client.auth.stopAutoRefresh();
  });
  return client;
}
