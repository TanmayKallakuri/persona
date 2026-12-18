/** Where the signed-in session is kept on the phone.
 *
 * The session is too large for the keychain, so it is encrypted with AES-256 and stored
 * in the app's own storage, and the key goes into the keychain.
 *
 * The key is made once and kept. Each write encrypts with a new random starting block,
 * stored in front of the value, so a write is ONE step: the value. Until step BC every
 * write made a new key, in two steps (the key, then the value). Two writers at once, or
 * an app killed between the steps, left a key that did not fit the value, and the phone
 * lost its account for good. That happened on 17 December 2026.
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
// What a value written since step BC starts with, in the clear: a version, then the
// starting block as hex, then the encrypted value as hex. An older value is hex only.
const V2 = '2:';
const BLOCK = 16;

export class EncryptedStore {
  // One read or write at a time for this store. Two stores over the same places (a second
  // client after a reload in development) are safe too: they share the one kept key.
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

  /** Where the kept key of a value is, in the keychain. The value's own name held the
   * key of a single write before step BC. */
  private static kept(key: string): string {
    return `${key}.key`;
  }

  private static open(keyHex: string, block: Uint8Array | null, encrypted: string): string | null {
    try {
      const counter = block ? new aesjs.Counter(block) : new aesjs.Counter(1);
      const cipher = new aesjs.ModeOfOperation.ctr(aesjs.utils.hex.toBytes(keyHex), counter);
      const text = aesjs.utils.utf8.fromBytes(cipher.decrypt(aesjs.utils.hex.toBytes(encrypted)));
      if (text.startsWith(MARK)) return decodeURIComponent(text.slice(MARK.length));
    } catch {
      // Falls through: what is stored cannot be read.
    }
    return null;
  }

  getItem(key: string): Promise<string | null> {
    return this.inTurn(async () => {
      const stored = await this.storage.getItem(key);
      if (!stored) return null;
      let value: string | null = null;
      if (stored.startsWith(V2)) {
        const keyHex = await this.keychain.getItemAsync(EncryptedStore.kept(key));
        if (!keyHex) return null;
        const [blockHex, encrypted] = stored.slice(V2.length).split(':');
        if (/^[0-9a-f]{32}$/.test(blockHex ?? '') && encrypted) {
          value = EncryptedStore.open(keyHex, aesjs.utils.hex.toBytes(blockHex), encrypted);
        }
      } else {
        // A value from before step BC, with the key of its own write. The next write
        // stores it the new way.
        const keyHex = await this.keychain.getItemAsync(key);
        if (!keyHex) return null;
        value = EncryptedStore.open(keyHex, null, stored);
      }
      if (value !== null) return value;
      // What cannot be read is no session. The app then says the account is out of reach.
      // The kept key stays: another writer may be about to use it.
      await this.storage.removeItem(key);
      await this.keychain.deleteItemAsync(key);
      return null;
    });
  }

  /** The key every write of this value uses, made the first time and kept. */
  private async keyFor(key: string): Promise<string> {
    const held = await this.keychain.getItemAsync(EncryptedStore.kept(key));
    if (held && /^[0-9a-f]{64}$/.test(held)) return held;
    const made = await this.randomBytes(32);
    if (made.length !== 32) throw new Error('The phone gave no key to encrypt the session with.');
    await this.keychain.setItemAsync(EncryptedStore.kept(key), aesjs.utils.hex.fromBytes(made));
    // Read back: if another writer made one at the same moment, both use the one that stayed.
    const kept = await this.keychain.getItemAsync(EncryptedStore.kept(key));
    return kept && /^[0-9a-f]{64}$/.test(kept) ? kept : aesjs.utils.hex.fromBytes(made);
  }

  setItem(key: string, value: string): Promise<void> {
    return this.inTurn(async () => {
      const keyHex = await this.keyFor(key);
      const block = await this.randomBytes(BLOCK);
      if (block.length !== BLOCK) throw new Error('The phone gave no starting block to encrypt the session with.');
      const cipher = new aesjs.ModeOfOperation.ctr(aesjs.utils.hex.toBytes(keyHex), new aesjs.Counter(block));
      // Percent-encoded first, so that only plain characters are encrypted.
      const encrypted = aesjs.utils.hex.fromBytes(cipher.encrypt(aesjs.utils.utf8.toBytes(MARK + encodeURIComponent(value))));
      // One step. Whatever happens before or after it, the value stored fits the kept key.
      await this.storage.setItem(key, `${V2}${aesjs.utils.hex.fromBytes(block)}:${encrypted}`);
      // The key of a single write, from before step BC, has nothing left to read.
      await this.keychain.deleteItemAsync(key).catch(() => undefined);
    });
  }

  removeItem(key: string): Promise<void> {
    return this.inTurn(() => this.remove(key));
  }

  private async remove(key: string): Promise<void> {
    await this.storage.removeItem(key);
    await this.keychain.deleteItemAsync(key);
    await this.keychain.deleteItemAsync(EncryptedStore.kept(key));
  }
}
