/** This phone's account at Persona.
 *
 * There is no sign-up. The first time the app opens it makes an account with no name, no
 * email and no password, and the phone keeps it. Nothing else can reach that account: a
 * phone that loses its session cannot get the account back.
 */

export type AuthClient = {
  signInAnonymously(): Promise<{ error: { message?: string; status?: number } | null }>;
  signOut(args: { scope: 'local' }): Promise<{ error: unknown }>;
};

/** Where one mark is kept on the phone: that an account was made here. It is no secret. */
export type Notes = {
  getItem(key: string): Promise<string | null>;
  setItem(key: string, value: string): Promise<void>;
  removeItem(key: string): Promise<void>;
};

export type Auth = {
  /** Makes this phone's account. Null when it was made, else a sentence to show. */
  start(): Promise<string | null>;
  /** Whether an account was made on this phone and not deleted from it. */
  hadAccount(): Promise<boolean>;
  /** Marks the phone as having an account. For a stored session found with no mark. */
  remember(): Promise<void>;
  /** Ends this phone's session, after its account was deleted. */
  signOut(): Promise<void>;
};

const MADE = 'persona.account_made';
const OFFLINE = 'No connection. Check the internet and try again.';

function line(error: { message?: string; status?: number }): string {
  if (error.status === 429) return 'Persona cannot start right now. Try again later.';
  const text = (error.message ?? '').toLowerCase();
  if (text.includes('network request failed') || text.includes('failed to fetch')) return OFFLINE;
  return 'Persona could not start. Try again.';
}

export function makeAuth(client: AuthClient, notes: Notes): Auth {
  let starting: Promise<string | null> | null = null;

  // The account exists whether or not the mark could be written.
  const remember = () => notes.setItem(MADE, '1').catch(() => undefined);

  async function make(): Promise<string | null> {
    try {
      const { error } = await client.signInAnonymously();
      if (error) return line(error);
    } catch {
      return OFFLINE;
    }
    await remember();
    return null;
  }

  return {
    remember,
    start() {
      // One phone, one account: a call that comes while another runs gets that one's answer.
      starting ??= make().finally(() => {
        starting = null;
      });
      return starting;
    },
    async hadAccount() {
      try {
        return (await notes.getItem(MADE)) === '1';
      } catch {
        // A mark that cannot be read is taken as set: the app then asks before it makes anything.
        return true;
      }
    },
    async signOut() {
      // The mark goes first. The library ends the session on the phone and only then
      // tells the backend, so a new account can be started while this call still runs,
      // and its mark must not be taken away by the old one's.
      await notes.removeItem(MADE).catch(() => undefined);
      // This phone's session only. It ends here whatever the backend answers: after
      // "delete everything" the backend has no account left to answer for.
      await client.signOut({ scope: 'local' }).catch(() => undefined);
    },
  };
}
