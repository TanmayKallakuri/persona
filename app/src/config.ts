/** Where the backend is. Both values are public by design and are built into the app. */

export type Config = { supabaseUrl: string; supabaseKey: string };

export type ConfigProblem = 'missing' | 'not_https' | 'secret_key';

/** The config, or what is wrong with it. A key that is not a publishable key is refused:
 * the app must never hold a key that can read another user's rows. */
export function readConfig(url: string | undefined, key: string | undefined): Config | ConfigProblem {
  const supabaseUrl = (url ?? '').trim().replace(/\/+$/, '');
  const supabaseKey = (key ?? '').trim();
  if (!supabaseUrl || !supabaseKey) return 'missing';
  if (!/^https:\/\/[a-z0-9.-]+$/i.test(supabaseUrl)) return 'not_https';
  if (!supabaseKey.startsWith('sb_publishable_')) return 'secret_key';
  return { supabaseUrl, supabaseKey };
}

/** Expo builds a value in only where the variable is named in full, so they are named here. */
export function configFromBuild(): Config | ConfigProblem {
  return readConfig(process.env.EXPO_PUBLIC_SUPABASE_URL, process.env.EXPO_PUBLIC_SUPABASE_PUBLISHABLE_KEY);
}
