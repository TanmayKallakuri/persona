/** Where the signed-in session is kept on the phone.
 *
 * The session is too large for the keychain, so it is encrypted with AES-256 and stored
 * in the app's own storage, and the key goes into the keychain. Each write makes a new
 * key. This is the arrangement Supabase documents for Expo.
 */

import * as aesjs from 'aes-js';

export type KeyChain = {
  getItemAsync(key: string): Promise<string | null>;
  setItemAsync(key: string, value: string): Promise<void>;
  deleteItemAsync(key: string): Promise<void>;
};

export type PlainStorage = {
  getItem(key: string): Promise<string | null>;
  setItem(key: string, value: string): Promise<void>;
  removeItem(key: string): Promise<void>;
};

export type RandomBytes = (count: number) => Promise<Uint8Array>;

export class EncryptedStore {
  constructor(
    private readonly keychain: KeyChain,
    private readonly storage: PlainStorage,
    private readonly randomBytes: RandomBytes,
  ) {}

  async getItem(key: string): Promise<string | null> {
    const encrypted = await this.storage.getItem(key);
    const keyHex = await this.keychain.getItemAsync(key);
    if (!encrypted || !keyHex) return null;
    try {
      const cipher = new aesjs.ModeOfOperation.ctr(aesjs.utils.hex.toBytes(keyHex), new aesjs.Counter(1));
      return aesjs.utils.utf8.fromBytes(cipher.decrypt(aesjs.utils.hex.toBytes(encrypted)));
    } catch {
      // What is stored cannot be read. The user signs in again.
      await this.removeItem(key);
      return null;
    }
  }

  async setItem(key: string, value: string): Promise<void> {
    const encryptionKey = await this.randomBytes(32);
    if (encryptionKey.length !== 32) throw new Error('The phone gave no key to encrypt the session with.');
    const cipher = new aesjs.ModeOfOperation.ctr(encryptionKey, new aesjs.Counter(1));
    const encrypted = aesjs.utils.hex.fromBytes(cipher.encrypt(aesjs.utils.utf8.toBytes(value)));
    // The key first: a session stored with no key to read it is lost, not exposed.
    await this.keychain.setItemAsync(key, aesjs.utils.hex.fromBytes(encryptionKey));
    await this.storage.setItem(key, encrypted);
  }

  async removeItem(key: string): Promise<void> {
    await this.storage.removeItem(key);
    await this.keychain.deleteItemAsync(key);
  }
}
