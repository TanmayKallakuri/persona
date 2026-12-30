/** What the app's code may and may not hold (rule 17). These read the source itself, so
 * they catch what is written plainly. They cannot catch a name put together at run time. */

import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative, sep } from 'node:path';

const ROOT = join(__dirname, '..');
const SKIP = new Set(['node_modules', '__tests__', '.expo', 'dist', 'assets', 'package-lock.json']);

/** Every source and settings file of the app, wherever it sits. */
function files(folder: string): string[] {
  return readdirSync(folder).flatMap((name) => {
    if (SKIP.has(name)) return [];
    const path = join(folder, name);
    if (statSync(path).isDirectory()) return files(path);
    return /\.(ts|tsx|js|jsx|mjs|cjs|json)$/.test(name) ? [path] : [];
  });
}

const FILES = files(ROOT);
const name = (path: string) => relative(ROOT, path).split(sep).join('/');
const read = (path: string) => readFileSync(path, 'utf8');
const found = (pattern: RegExp) => FILES.filter((path) => pattern.test(read(path))).map(name);

test('the files read are the app itself', () => {
  for (const expected of ['App.tsx', 'index.ts', 'app.json', 'package.json', 'src/door.ts', 'src/screens/Home.tsx']) {
    expect(FILES.map(name)).toContain(expected);
  }
});

test('the backend is called in one place, and that place is the door', () => {
  expect(found(/\.rpc\s*\(|\[\s*['"`]rpc['"`]\s*\]/)).toEqual(['App.tsx']);
  const app = read(join(ROOT, 'App.tsx'));
  expect(app.match(/\brpc\b/g)).toHaveLength(1);
  expect(app).toContain('const door = makeDoor((name, args) => client.rpc(name, args), ask);');
});

test('the one backend function the app calls beside the nine is the chat, in one place', () => {
  expect(found(/\.functions\b/)).toEqual(['App.tsx']);
  const app = read(join(ROOT, 'App.tsx'));
  expect(app.match(/\.functions\b[^;]*/g)).toEqual([".functions.invoke('chat', { body })"]);
  // The conversation is kept by the app while it is open and is written nowhere on the phone.
  expect(found(/AsyncStorage\.(setItem|mergeItem|multiSet)/)).toEqual([]);
  const chat = read(join(ROOT, 'src', 'screens', 'Chat.tsx'));
  expect(chat).not.toMatch(/AsyncStorage|SecureStore|console\./);
});

test('the door knows the twenty functions and no other', () => {
  const allowed = /export type DoorFunction = ([^;]+);/.exec(read(join(ROOT, 'src', 'door.ts')))?.[1] ?? '';
  expect(allowed.split('|').map((part) => part.trim()).sort()).toEqual(
    ["'app_connect'", "'app_delete_everything'", "'app_github_begin'", "'app_github_finish'", "'app_google_begin'", "'app_google_finish'", "'app_logins'", "'app_logins_forget'", "'app_logins_own'", "'app_logins_put'", "'app_logins_sort'", "'app_plaid_begin'", "'app_plaid_finish'", "'app_signin_code'", "'app_signin_done'", "'app_signin_saved'", "'app_signin_view'", "'app_skip_dream'", "'app_start_dream'", "'app_state'"],
  );
});

test('inside the door, every call names one of the twenty functions outright', () => {
  const door = read(join(ROOT, 'src', 'door.ts'));
  const named = [...door.matchAll(/\bcall\(\s*([^,)]*)/g)].map((match) => match[1].trim());
  // The first is the function's own definition.
  expect(named[0]).toBe('name: DoorFunction');
  expect(named.slice(1).sort()).toEqual(["'app_connect'", "'app_delete_everything'", "'app_github_begin'", "'app_github_finish'", "'app_google_begin'", "'app_google_finish'", "'app_logins'", "'app_logins_forget'", "'app_logins_own'", "'app_logins_put'", "'app_logins_sort'", "'app_plaid_begin'", "'app_plaid_finish'", "'app_signin_code'", "'app_signin_done'", "'app_signin_saved'", "'app_signin_view'", "'app_skip_dream'", "'app_start_dream'", "'app_state'"]);
  expect(door.match(/\brpc\(/g)).toHaveLength(1);
  // No cast that would let another name through the type.
  expect(door).not.toMatch(/\bas\s+(DoorFunction|never|any)\b/);
});

test('there is no other way to the backend in the app', () => {
  const ways = [
    /(?<!Array)\.from\s*\(/, // a table read
    /\[\s*['"`](from|storage|functions|realtime|channel|schema)['"`]\s*\]/,
    /\.storage\s*\.\s*from|\.channel\s*\(|\.realtime\b|\.schema\s*\(/,
    /\bfetch\s*\(|XMLHttpRequest|WebSocket|EventSource/,
    /\/rest\/v1|\/auth\/v1|\/storage\/v1/,
  ];
  for (const way of ways) expect([String(way), found(way)]).toEqual([String(way), []]);
});

test('the three backend addresses the app opens are the start of Google sign-in, of GitHub sign-in and of a bank connection, in the system browser', () => {
  expect(found(/\/functions\/v1/).sort()).toEqual(['src/bank.ts', 'src/github.ts', 'src/google.ts']);
  const google = read(join(ROOT, 'src', 'google.ts'));
  expect(google.match(/\/functions\/v1[^`'"]*/g)).toEqual(['/functions/v1/google/start?state=${state}']);
  expect(read(join(ROOT, 'src', 'bank.ts')).match(/\/functions\/v1[^`'"]*/g)).toEqual(['/functions/v1/plaid/start?state=${state}']);
  expect(read(join(ROOT, 'src', 'github.ts')).match(/\/functions\/v1[^`'"]*/g)).toEqual(['/functions/v1/github/start?state=${state}']);
  // It is handed to the browser that was passed in, and that is opened in one place.
  expect(found(/openAuthSessionAsync|openBrowserAsync|Linking\.openURL|openURL\s*\(/)).toEqual(['App.tsx']);
  // The fourth thing opened is a site's own sign-in page, at the address the door handed out
  // for the signed-in user (step BS): a plain page in the system browser, with nothing to
  // come back with. No address of it is written into the app.
  expect(read(join(ROOT, 'App.tsx')).match(/openAuthSessionAsync|openBrowserAsync|openURL/g)).toEqual(['openAuthSessionAsync', 'openBrowserAsync']);
  expect(found(/kernel|onkernel|live_view|liveview/i)).toEqual([]);
  // No Google token, client secret or scope is in the app: the backend holds them. The same for GitHub and Plaid.
  expect(found(/access_token|refresh_token|client_secret|id_token|googleapis|GOCSPX|public_token|link_token|plaid\.com|github\.com|\bgh[opsu]_/i)).toEqual([]);
});

test('of Supabase Auth, the app uses an account with no sign-up, the session and signing out', () => {
  const onClient = new Set<string>();
  for (const path of FILES) {
    for (const match of read(path).matchAll(/\bauth\s*\??\.\s*([A-Za-z]+)\s*\(/g)) onClient.add(match[1]);
  }
  // auth.start, auth.hadAccount, auth.remember and auth.signOut are the app's own four, in src/auth.ts.
  expect([...onClient].sort()).toEqual(
    ['getSession', 'hadAccount', 'onAuthStateChange', 'refreshSession', 'remember', 'signOut', 'start', 'startAutoRefresh', 'stopAutoRefresh'],
  );
  const inAuth = [...read(join(ROOT, 'src', 'auth.ts')).matchAll(/\bclient\s*\??\.\s*([A-Za-z]+)\s*\(/g)].map((m) => m[1]);
  expect([...new Set(inAuth)].sort()).toEqual(['signInAnonymously', 'signOut']);
});

test('the app asks the user for no email, code or password of their own', () => {
  expect(found(/signInWithOtp|verifyOtp|signInWithPassword|signUp\s*\(|resetPasswordForEmail/)).toEqual([]);
  expect(found(/secureTextEntry/)).toEqual([]);
  // One field asks for a code, and it is not the user's code for Persona: it is the code a
  // site sent them, for the sign-in to that site that is waiting (step BR). It is on Home
  // and nowhere else, once.
  expect(found(/textContentType=|autoComplete=/)).toEqual(['src/screens/Home.tsx']);
  const home = read(join(ROOT, 'src', 'screens', 'Home.tsx'));
  expect(home.match(/textContentType=\S+/g)).toEqual(['textContentType="oneTimeCode"']);
  expect(home.match(/autoComplete=\S+/g)).toEqual(['autoComplete="one-time-code"']);
});

test('no key, token, address, user id or profile name is written into the app', () => {
  const written = [
    /sb_secret_|service_role|x-ingest-token|INGEST_TOKEN/i,
    /eyJ[A-Za-z0-9_-]{10,}/, // a token in JWT form
    /sb_publishable_[A-Za-z0-9]/, // a publishable key, beyond the prefix the config checks for
    /persona-[0-9a-f]{32}/, // a Kernel profile name
    /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i, // a user id
    /https?:\/\/[a-z0-9]|supabase\.co\b/i, // an address
  ];
  for (const pattern of written) expect([String(pattern), found(pattern)]).toEqual([String(pattern), []]);
});

test('the two public values come from the build and are named in one file', () => {
  expect(found(/EXPO_PUBLIC_/)).toEqual(['src/config.ts']);
});

test('the example env holds no value, and the real one is kept out of git', () => {
  const lines = (text: string) => text.split(/\r?\n/).filter((line) => line && !line.startsWith('#'));
  expect(lines(read(join(ROOT, '.env.example')))).toEqual(['EXPO_PUBLIC_SUPABASE_URL=', 'EXPO_PUBLIC_SUPABASE_PUBLISHABLE_KEY=']);
  expect(lines(read(join(ROOT, '..', '.gitignore')))).toEqual(expect.arrayContaining(['.env', '.env.*', '!.env.example']));
});
