import { readConfig } from '../src/config';

const URL = 'https://abcdefghijklmnop.supabase.co';
const KEY = 'sb_publishable_made_up_for_a_test';

test('a full config is read and trimmed', () => {
  expect(readConfig(` ${URL} `, ` ${KEY}\n`)).toEqual({ supabaseUrl: URL, supabaseKey: KEY });
});

test('a slash at the end of the address is taken off', () => {
  expect(readConfig(`${URL}/`, KEY)).toEqual({ supabaseUrl: URL, supabaseKey: KEY });
});

test('a missing value is said to be missing', () => {
  for (const [url, key] of [[undefined, KEY], [URL, undefined], ['', KEY], [URL, '  ']] as const) {
    expect(readConfig(url, key)).toBe('missing');
  }
});

test('an address that is not plain https is refused', () => {
  for (const url of ['http://abc.supabase.co', 'abc.supabase.co', 'https://abc.supabase.co/rest', 'https://user:pass@abc.co']) {
    expect(readConfig(url, KEY)).toBe('not_https');
  }
});

test('only a publishable key may be in the app', () => {
  // A secret key, and a legacy key in JWT form: either could read another user's rows.
  for (const key of ['sb_secret_made_up', 'eyJhbGciOiJIUzI1NiJ9.made.up', 'anything else']) {
    expect(readConfig(URL, key)).toBe('secret_key');
  }
});
