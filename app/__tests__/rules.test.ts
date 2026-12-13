/** What the app's code may and may not hold. These read the source itself. */

import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';

const ROOT = join(__dirname, '..');

function sources(folder: string): string[] {
  return readdirSync(folder).flatMap((name) => {
    const path = join(folder, name);
    if (statSync(path).isDirectory()) return sources(path);
    return /\.(ts|tsx)$/.test(name) ? [path] : [];
  });
}

const FILES = [join(ROOT, 'App.tsx'), join(ROOT, 'index.ts'), ...sources(join(ROOT, 'src'))];
const read = (path: string) => readFileSync(path, 'utf8');

test('the app reads no table and calls no storage or function endpoint', () => {
  for (const path of FILES) {
    expect([path, /\.from\(|\.storage\.from|\.functions\.invoke|\.channel\(/.test(read(path))]).toEqual([path, false]);
  }
});

test('the backend is called in one place, through the door', () => {
  const callers = FILES.filter((path) => /\.rpc\(/.test(read(path)));
  expect(callers).toEqual([join(ROOT, 'App.tsx')]);
  expect(read(join(ROOT, 'App.tsx')).match(/\.rpc\(/g)).toHaveLength(1);
});

test('the door knows the four functions and no other', () => {
  const door = read(join(ROOT, 'src', 'door.ts'));
  const allowed = /export type DoorFunction = ([^;]+);/.exec(door)?.[1] ?? '';
  expect(allowed.split('|').map((name) => name.trim()).sort()).toEqual(
    ["'app_connect'", "'app_delete_everything'", "'app_start_dream'", "'app_state'"],
  );
  // No backend function is named anywhere else in the app.
  for (const path of FILES) {
    const named = [...read(path).matchAll(/'((?:app|kept|persona|dream|job|traits?|connection|labels)_[a-z_]+)'/g)].map((m) => m[1]);
    expect([path, named.filter((name) => !allowed.includes(`'${name}'`))]).toEqual([path, []]);
  }
});

test('no key, token or pipeline name is written into the app', () => {
  for (const path of FILES) {
    const text = read(path);
    expect([path, /sb_secret_|service_role|x-ingest-token|INGEST_TOKEN|eyJ[A-Za-z0-9_-]{10,}|persona-[0-9a-f]{32}/.test(text)]).toEqual([path, false]);
    // The two public values come from the build and are named in one file only.
    if (!path.endsWith(join('src', 'config.ts'))) expect([path, /EXPO_PUBLIC_/.test(text)]).toEqual([path, false]);
  }
});

test('the example env holds no value', () => {
  const lines = read(join(ROOT, '.env.example')).split('\n').filter((line) => line && !line.startsWith('#'));
  expect(lines).toEqual(['EXPO_PUBLIC_SUPABASE_URL=', 'EXPO_PUBLIC_SUPABASE_PUBLISHABLE_KEY=']);
});
