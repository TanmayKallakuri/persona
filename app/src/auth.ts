/** Signing in to Persona itself: a code sent by email, typed into the app. */

export type AuthClient = {
  signInWithOtp(args: { email: string; options: { shouldCreateUser: boolean } }): Promise<{ error: { message?: string; status?: number } | null }>;
  verifyOtp(args: { email: string; token: string; type: 'email' }): Promise<{ error: { message?: string; status?: number } | null }>;
  signOut(args: { scope: 'local' }): Promise<{ error: unknown }>;
};

export type Auth = {
  /** Null when the code was sent, else a sentence to show. */
  sendCode(email: string): Promise<string | null>;
  /** Null when the code was right and the user is signed in, else a sentence to show. */
  verify(email: string, code: string): Promise<string | null>;
  signOut(): Promise<void>;
};

export function cleanEmail(text: string): string | null {
  const email = text.trim().toLowerCase();
  return /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email) && email.length <= 254 ? email : null;
}

/** The digits of the code, or null when it is not six to eight digits. */
export function cleanCode(text: string): string | null {
  const code = text.replace(/\s+/g, '');
  return /^\d{6,8}$/.test(code) ? code : null;
}

function line(error: { message?: string; status?: number }, fallback: string): string {
  if (error.status === 429) return 'Too many tries. Wait a minute and try again.';
  const text = (error.message ?? '').toLowerCase();
  if (text.includes('network request failed') || text.includes('failed to fetch')) {
    return 'No connection. Check the internet and try again.';
  }
  return fallback;
}

export function makeAuth(client: AuthClient): Auth {
  return {
    async sendCode(email) {
      try {
        const { error } = await client.signInWithOtp({ email, options: { shouldCreateUser: true } });
        return error ? line(error, 'The code could not be sent. Try again.') : null;
      } catch {
        return 'No connection. Check the internet and try again.';
      }
    },
    async verify(email, code) {
      try {
        const { error } = await client.verifyOtp({ email, token: code, type: 'email' });
        return error ? line(error, 'That code is not right, or it is too old. Ask for a new one.') : null;
      } catch {
        return 'No connection. Check the internet and try again.';
      }
    },
    async signOut() {
      // This phone's session only. It ends here whatever the backend answers, and after
      // "delete everything" the backend has no account left to answer for.
      await client.signOut({ scope: 'local' }).catch(() => undefined);
    },
  };
}
