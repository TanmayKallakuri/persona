/** Where the signed-in session is kept on the phone.
 *
 * The session is too large for the keychain, so it is encrypted with AES-256 and stored
 * in the app's own storage, and the key goes into the keychain. Each write makes a new
 * key. This is the arrangement Supabase documents for Expo.
 *
 * What it does: someone who gets only the app's storage file, from a backup or a file
 * dump, gets nothing they can read. What it does not do: protect against anything that
 * can read the keychain and the file together, such as a jailbroken phone or code running
 * inside the app. It is not a signature either: the mark below catches a value read with
 * the wrong key, not a value changed on purpose.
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

// What every stored value starts with once it is read with its own key.
const MARK = 'persona1:';

export class EncryptedStore {
  // One read or write at a time: a write is two steps, and a read between them would
  // pair the new key with the old value.
  private last: Promise<unknown> = Promise.resolve();

  constructor(
    private readonly keychain: KeyChain,
    private readonly storage: PlainStorage,
    private readonly randomBytes: RandomBytes,
  ) {}

  private inTurn<T>(work: () => Promise<T>): Promise<T> {
    const result = this.last.then(work, work);
    this.last = result.catch(() => undefined);
    return result;
  }

  getItem(key: string): Promise<string | null> {
    return this.inTurn(async () => {
      const encrypted = await this.storage.getItem(key);
      const keyHex = await this.keychain.getItemAsync(key);
      if (!encrypted || !keyHex) return null;
      try {
        const cipher = new aesjs.ModeOfOperation.ctr(aesjs.utils.hex.toBytes(keyHex), new aesjs.Counter(1));
        const text = aesjs.utils.utf8.fromBytes(cipher.decrypt(aesjs.utils.hex.toBytes(encrypted)));
        if (text.startsWith(MARK)) return decodeURIComponent(text.slice(MARK.length));
      } catch {
        // Falls through: what is stored cannot be read.
      }
      // What cannot be read is no session. The app then says the account is out of reach.
      await this.remove(key);
      return null;
    });
  }

  setItem(key: string, value: string): Promise<void> {
    return this.inTurn(async () => {
      const encryptionKey = await this.randomBytes(32);
      if (encryptionKey.length !== 32) throw new Error('The phone gave no key to encrypt the session with.');
      const cipher = new aesjs.ModeOfOperation.ctr(encryptionKey, new aesjs.Counter(1));
      // Percent-encoded first, so that only plain characters are encrypted.
      const encrypted = aesjs.utils.hex.fromBytes(cipher.encrypt(aesjs.utils.utf8.toBytes(MARK + encodeURIComponent(value))));
      // The key first: a session stored with no key to read it is lost, not exposed.
      await this.keychain.setItemAsync(key, aesjs.utils.hex.fromBytes(encryptionKey));
      await this.storage.setItem(key, encrypted);
    });
  }

  removeItem(key: string): Promise<void> {
    return this.inTurn(() => this.remove(key));
  }

  private async remove(key: string): Promise<void> {
    await this.storage.removeItem(key);
    await this.keychain.deleteItemAsync(key);
  }
}
