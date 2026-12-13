import type { Session } from '@supabase/supabase-js';
import { StatusBar } from 'expo-status-bar';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';
import { SafeAreaProvider, SafeAreaView } from 'react-native-safe-area-context';

import { makeAuth } from './src/auth';
import { configFromBuild, type ConfigProblem } from './src/config';
import { makeDoor } from './src/door';
import { Account } from './src/screens/Account';
import { Home } from './src/screens/Home';
import { SignIn } from './src/screens/SignIn';
import { makeClient } from './src/supabase';
import { colors, space } from './src/theme';

const CONFIG_PROBLEMS: Record<ConfigProblem, string> = {
  missing: 'This build has no backend address. Fill in app/.env and start it again.',
  not_https: 'The backend address in app/.env is not an https address.',
  secret_key: 'The key in app/.env is not a publishable key. Only a publishable key may be in the app.',
};

export default function App() {
  const built = useMemo(() => {
    const config = configFromBuild();
    if (typeof config === 'string') return { problem: CONFIG_PROBLEMS[config] } as const;
    const client = makeClient(config);
    return { client, auth: makeAuth(client.auth), door: makeDoor((name, args) => client.rpc(name, args)) } as const;
  }, []);
  const [session, setSession] = useState<Session | null | undefined>(undefined); // undefined: not read yet
  const [tab, setTab] = useState<'home' | 'account'>('home');

  useEffect(() => {
    if ('problem' in built) return;
    built.client.auth
      .getSession()
      .then(({ data }) => setSession(data.session))
      .catch(() => setSession(null));
    const { data } = built.client.auth.onAuthStateChange((_event, next) => setSession(next));
    return () => data.subscription.unsubscribe();
  }, [built]);

  // The backend answered as if nobody were signed in. That can be a session that is gone,
  // or a token the backend no longer takes. The sign-in service is asked for a new token
  // first: a session that is still good gets one, and the next call works. Nothing stored
  // is deleted here: the sign-in screen is shown only when the phone holds no session at
  // all, which is also how the library leaves it once a session is truly over.
  const sessionDoubted = useCallback(() => {
    if ('problem' in built) return;
    const auth = built.client.auth;
    auth
      .refreshSession()
      .catch(() => undefined)
      .then(() => auth.getSession())
      .then(({ data, error }) => {
        if (!error && !data.session) setSession(null);
      })
      .catch(() => undefined);
  }, [built]);

  let body;
  if ('problem' in built) {
    body = <Text style={styles.notice}>{built.problem}</Text>;
  } else if (session === undefined) {
    body = null;
  } else if (session === null) {
    body = <SignIn auth={built.auth} />;
  } else {
    body = (
      <>
        <View style={styles.grow}>
          {tab === 'home' ? (
            <Home door={built.door} onSessionEnded={sessionDoubted} />
          ) : (
            <Account
              email={session.user.email ?? null}
              door={built.door}
              auth={built.auth}
              onGone={() => setTab('home')}
              onSessionEnded={sessionDoubted}
            />
          )}
        </View>
        <View style={styles.tabs}>
          {(['home', 'account'] as const).map((name) => (
            <Pressable
              key={name}
              accessibilityRole="tab"
              accessibilityState={{ selected: tab === name }}
              onPress={() => setTab(name)}
              style={styles.tab}
            >
              <Text style={[styles.tabLabel, tab === name && styles.tabOn]}>{name === 'home' ? 'Home' : 'Account'}</Text>
            </Pressable>
          ))}
        </View>
      </>
    );
  }

  return (
    <SafeAreaProvider>
      <SafeAreaView style={styles.screen}>
        <StatusBar style="light" />
        {body}
      </SafeAreaView>
    </SafeAreaProvider>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.background },
  grow: { flex: 1 },
  notice: { color: colors.text, fontSize: 17, lineHeight: 24, padding: space.l },
  tabs: { flexDirection: 'row', borderTopWidth: 1, borderTopColor: colors.line },
  tab: { flex: 1, minHeight: 52, alignItems: 'center', justifyContent: 'center' },
  tabLabel: { color: colors.dim, fontSize: 15, fontWeight: '600' },
  tabOn: { color: colors.text },
});
