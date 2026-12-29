/** The user's own logins, from the password file they exported (step CI). The file is read
 * here, on the phone, by this code. The file is what brings the sites: each is the domain a
 * login was saved for. Only a login the user picks leaves the phone, and only to sign Persona
 * in to its site. The rest of the file is counted and forgotten. */

/** `address`: the page the login was saved on, without what stands behind its path. Null:
 * the file has no https address for it. */
export type Login = { username: string; password: string; address: string | null };
/** `host`: where the login was saved, as the file names it. */
export type FoundLogin = Login & { host: string };
/** `site`: a domain, such as hulu.com. */
export type FoundSite = { site: string; logins: FoundLogin[] };
/** `others`: how many logins in the file are for nothing a browser can sign in to with them. */
export type FromFile = { found: FoundSite[]; others: number };
export type Chosen = { site: string; login: Login };

const MAX_FILE = 5_000_000; // letters: thousands of logins stay far below it
const MAX_FIELD = 300; // what the backend takes
const MAX_SITE = 60;

const DOMAIN = /^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}$/;
/** What ends the domains of a country and is no site of its own, such as co.uk. The backend
 * refuses the same ones. */
const COUNTRY_ENDING = /^(com?|org?|net?|gov?|gob|edu|ac|ltd|plc|me|nom|sch)\.[a-z]{2}$/;
/** Accounts that are connected on their own page and never with a password (rules 18 and 22). */
const NEVER = /(^|\.)(google\.[a-z.]+|youtube\.com|gmail\.com|googlemail\.com|github\.com)$/;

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

/** The site an address belongs to: its domain without what stands before it, so
 * www.amazon.com is amazon.com and shop.example.co.uk is example.co.uk. Null: no site a
 * login can be typed on. */
export function siteOf(host: string): string | null {
  const parts = host.split('.');
  const pair = parts.slice(-2).join('.');
  const site = COUNTRY_ENDING.test(pair) ? parts.slice(-3).join('.') : pair;
  if (site === pair && COUNTRY_ENDING.test(site)) return null;
  return site.length <= MAX_SITE && DOMAIN.test(site) && !NEVER.test(site) ? site : null;
}

/** The host of a web address and the address itself. What stands behind the path is left
 * out: it can hold more than an address. */
function placeOf(saved: string): { host: string; address: string | null } | null {
  try {
    const { protocol, hostname, port, pathname } = new URL(saved.trim());
    if (protocol !== 'https:' && protocol !== 'http:') return null;
    const host = hostname.toLowerCase();
    const address = `https://${host}${pathname}`;
    return { host, address: protocol === 'https:' && port === '' && address.length <= MAX_FIELD ? address : null };
  } catch {
    return null;
  }
}

const usable = (value: string) => value.length > 0 && value.length <= MAX_FIELD;

/** The logins in a password file, by the site each was saved for. Null: it is no password
 * file. Every browser and password manager names the three columns in its own way: "url",
 * "URL" or "login_uri", and the same for the other two. */
export function loginsFrom(text: string): FromFile | null {
  if (text.length > MAX_FILE) return null;
  const [head, ...rows] = rowsOf(text.replace(/^\uFEFF/, ''));
  const names = (head ?? []).map((name) => name.trim().toLowerCase().replace(/^login_/, '').replace(/^uri$/, 'url'));
  const [url, username, password] = ['url', 'username', 'password'].map((name) => names.indexOf(name));
  if (url < 0 || username < 0 || password < 0) return null;
  const found = new Map<string, FoundLogin[]>();
  let others = 0;
  for (const row of rows) {
    const login = { username: row[username] ?? '', password: row[password] ?? '' };
    if (!usable(login.username) || !usable(login.password)) continue;
    const place = placeOf(row[url] ?? '');
    const site = place && siteOf(place.host);
    if (!place || !site) {
      others += 1;
      continue;
    }
    const logins = found.get(site) ?? [];
    if (!logins.some((seen) => seen.username === login.username && seen.password === login.password)) logins.push({ ...login, ...place });
    found.set(site, logins);
  }
  return { found: [...found].map(([site, logins]) => ({ site, logins })), others };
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
      for (const { site, login: { username, password, address } } of chosen) kept[site] = { username, password, address };
      await store.setItem(KEPT, JSON.stringify(kept));
    },
    forget: () => store.removeItem(KEPT),
  };
}
