/** The user's own logins, from the password file they exported (step CI). The file is read
 * here, on the phone, by this code. Only a login the user picks leaves the phone, and only to
 * sign Persona in to its site. The rest of the file is counted and forgotten. */

import type { Site } from './door';

export type Login = { username: string; password: string };
/** `host`: the site the login was saved for, as the file names it. */
export type FoundLogin = Login & { host: string };
export type FoundSite = { site: Site; logins: FoundLogin[] };
/** `others`: how many logins in the file are for no site Persona can read. */
export type FromFile = { found: FoundSite[]; others: number };
export type Chosen = { site: Site; login: Login };

const MAX_FILE = 5_000_000; // letters: thousands of logins stay far below it
const MAX_FIELD = 300; // what the backend takes

/** The rows of a CSV file: commas, quotes around a field, a doubled quote inside one. */
function rowsOf(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let field = '';
  let quoted = false;
  for (let at = 0; at < text.length; at++) {
    const letter = text[at];
    if (quoted) {
      if (letter !== '"') field += letter;
      else if (text[at + 1] === '"') field += text[++at];
      else quoted = false;
    } else if (letter === '"' && field === '') quoted = true;
    else if (letter === ',') {
      row.push(field);
      field = '';
    } else if (letter === '\n' || letter === '\r') {
      if (letter === '\r' && text[at + 1] === '\n') at++;
      rows.push([...row, field]);
      row = [];
      field = '';
    } else field += letter;
  }
  if (field !== '' || row.length > 0) rows.push([...row, field]);
  return rows;
}

function hostOf(address: string): string | null {
  try {
    const { protocol, hostname } = new URL(address.trim());
    return protocol === 'https:' || protocol === 'http:' ? hostname.toLowerCase() : null;
  } catch {
    return null;
  }
}

const usable = (value: string) => value.length > 0 && value.length <= MAX_FIELD;

/** The logins in a password file that belong to the sites. Null: it is no password file.
 * Every browser and password manager names the three columns in its own way: "url",
 * "URL" or "login_uri", and the same for the other two. */
export function loginsFrom(text: string, sites: Site[]): FromFile | null {
  if (text.length > MAX_FILE) return null;
  const [head, ...rows] = rowsOf(text.replace(/^\uFEFF/, ''));
  const names = (head ?? []).map((name) => name.trim().toLowerCase().replace(/^login_/, '').replace(/^uri$/, 'url'));
  const [url, username, password] = ['url', 'username', 'password'].map((name) => names.indexOf(name));
  if (url < 0 || username < 0 || password < 0) return null;
  const found: FoundSite[] = sites.map((site) => ({ site, logins: [] }));
  let others = 0;
  for (const row of rows) {
    const login = { username: row[username] ?? '', password: row[password] ?? '' };
    if (!usable(login.username) || !usable(login.password)) continue;
    const host = hostOf(row[url] ?? '');
    const at = found.find(({ site }) => host !== null && site.loginHosts?.some((own) => host === own || host.endsWith(`.${own}`)));
    if (!at || host === null) others += 1;
    else if (!at.logins.some((seen) => seen.username === login.username && seen.password === login.password)) {
      at.logins.push({ ...login, host });
    }
  }
  return { found: found.filter(({ logins }) => logins.length > 0), others };
}

/** What keeps one encrypted value on the phone: see sessionStore.ts. */
export type Store = {
  getItem(key: string): Promise<string | null>;
  setItem(key: string, value: string): Promise<void>;
  removeItem(key: string): Promise<void>;
};

/** The logins the user picked, kept on this phone so that the file is needed once: "Sign in
 * again" uses them. They are encrypted like the session, and go with "Delete everything". */
export type KeptLogins = {
  get(site: string): Promise<Login | null>;
  keep(chosen: Chosen[]): Promise<void>;
  forget(): Promise<void>;
};

const KEPT = 'persona.logins';

export function makeKeptLogins(store: Store): KeptLogins {
  async function all(): Promise<Record<string, Login>> {
    const kept: unknown = JSON.parse((await store.getItem(KEPT)) ?? '{}');
    return typeof kept === 'object' && kept !== null ? (kept as Record<string, Login>) : {};
  }
  return {
    async get(site) {
      // A phone that cannot read them now holds none: the user signs in on the site's page.
      const kept = await all().catch(() => ({}) as Record<string, Login>);
      return kept[site] ?? null;
    },
    async keep(chosen) {
      const kept = await all().catch(() => ({}) as Record<string, Login>);
      for (const { site, login } of chosen) kept[site.site] = { username: login.username, password: login.password };
      await store.setItem(KEPT, JSON.stringify(kept));
    },
    forget: () => store.removeItem(KEPT),
  };
}
