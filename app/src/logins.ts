/** The user's own logins, from the password file they exported (steps CI and CK). The file is
 * read here, on the phone, by this code. The file is what brings the sites: each is the domain
 * a login was saved for. Its logins then go to the backend, which stores them encrypted. No
 * password is kept on the phone. */

/** `address`: the page the login was saved on, without what stands behind its path. Null:
 * the file has no https address for it. */
export type Login = { username: string; password: string; address: string | null };
/** `site`: a domain, such as hulu.com. */
export type FoundSite = { site: string; logins: Login[] };
/** `others`: how many rows of the file are no login a browser can sign in to a site with: an
 * app's, one with no username, or one of an account that is connected on its own page. */
export type FromFile = { found: FoundSite[]; others: number };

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

const usable = (value: string) => value.length > 0 && value.length <= MAX_FIELD && !value.includes('\0');

/** The logins in a password file, by the site each was saved for. Null: it is no password
 * file. Every browser and password manager names the three columns in its own way: "url",
 * "URL" or "login_uri", and the same for the other two. */
export function loginsFrom(text: string): FromFile | null {
  if (text.length > MAX_FILE) return null;
  const [head, ...rows] = rowsOf(text.replace(/^\uFEFF/, ''));
  const names = (head ?? []).map((name) => name.trim().toLowerCase().replace(/^login_/, '').replace(/^uri$/, 'url'));
  const [url, username, password] = ['url', 'username', 'password'].map((name) => names.indexOf(name));
  if (url < 0 || username < 0 || password < 0) return null;
  const found = new Map<string, Login[]>();
  let others = 0;
  for (const row of rows) {
    if (row.every((field) => field === '')) continue;
    const login = { username: row[username] ?? '', password: row[password] ?? '' };
    const place = placeOf(row[url] ?? '');
    const site = place && siteOf(place.host);
    if (!place || !site || !usable(login.username) || !usable(login.password)) {
      others += 1;
      continue;
    }
    const logins = found.get(site) ?? [];
    if (!logins.some((seen) => seen.username === login.username && seen.password === login.password)) logins.push({ ...login, address: place.address });
    found.set(site, logins);
  }
  return { found: [...found].map(([site, logins]) => ({ site, logins })), others };
}
