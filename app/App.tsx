import AsyncStorage from '@react-native-async-storage/async-storage';
import type { Session } from '@supabase/supabase-js';
import * as Linking from 'expo-linking';
import { StatusBar } from 'expo-status-bar';
import * as WebBrowser from 'expo-web-browser';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ActivityIndicator, Animated, Pressable, ScrollView, StyleSheet, Text, useWindowDimensions, View } from 'react-native';
import { SafeAreaProvider, SafeAreaView } from 'react-native-safe-area-context';

import { makeAuth } from './src/auth';
import { Backdrop } from './src/Backdrop';
import { configFromBuild, type ConfigProblem } from './src/config';
import { connectBank } from './src/bank';
import { makeDoor, type Ask } from './src/door';
import { connectGithub } from './src/github';
import { connectGoogle, type AuthBrowser } from './src/google';
import { makeKeptLogins } from './src/logins';
import { pickPasswordFile } from './src/passwordFile';
import { signInOnSite, type PageBrowser } from './src/site';
import { Account } from './src/screens/Account';
import { Chat, type ChatLine } from './src/screens/Chat';
import { Home } from './src/screens/Home';
import { Start } from './src/screens/Start';
import { makeClient, phoneStore } from './src/supabase';
import { BAR_HEIGHT, colors, space, type } from './src/theme';
import { Button, Glass, Icon, useBar, type IconName } from './src/ui';

const CONFIG_PROBLEMS: Record<ConfigProblem, string> = {
  missing: 'This build has no backend address. Fill in app/.env and start it again.',
  not_https: 'The backend address in app/.env is not an https address.',
  secret_key: 'The key in app/.env is not a publishable key. Only a publishable key may be in the app.',
};

const DELETED = 'Your account is deleted.';
const OUT_OF_REACH = 'This phone lost its account and cannot get it back. You can start a new one.';
const NOT_READ = 'Persona could not open your account just now. Check the internet and try again.';

/** Drawn while the phone is asked what it holds. It comes in late, so a quick start shows
 * nothing at all. */
function Opening() {
  const shown = useRef(new Animated.Value(0)).current;
  useEffect(() => {
    const coming = Animated.timing(shown, { toValue: 1, duration: 200, delay: 400, useNativeDriver: true });
    coming.start();
    return () => coming.stop();
  }, [shown]);
  return (
    <Animated.View style={[styles.waiting, { opacity: shown }]}>
      <ActivityIndicator accessibilityLabel="Opening Persona" color={colors.dim} />
    </Animated.View>
  );
}

type Tab = 'home' | 'chat' | 'account';
const TAB_WIDTH = 92;
const TABS: Record<Tab, { label: string; icon: IconName }> = {
  home: { label: 'Home', icon: 'house.fill' },
  chat: { label: 'Chat', icon: 'bubble.left.and.bubble.right.fill' },
  account: { label: 'Account', icon: 'person.crop.circle.fill' },
};

/** The tabs, as the iPhone draws them now: a capsule of glass that floats over the foot
 * of the screen, each tab a symbol over its word. The open one is tinted and stands on a
 * lighter pill. What is on the screen scrolls under the bar. */
function Bar({ tabs, open, onOpen }: { tabs: readonly Tab[]; open: Tab; onOpen: (tab: Tab) => void }) {
  const { bottom } = useBar();
  // The lighter pill slides to the open tab, and settles there like something with weight.
  const index = Math.max(0, tabs.indexOf(open));
  const at = useRef(new Animated.Value(index)).current;
  useEffect(() => {
    const slide = Animated.spring(at, { toValue: index, speed: 16, bounciness: 7, useNativeDriver: true });
    slide.start();
    return () => slide.stop();
  }, [at, index]);
  return (
    <View pointerEvents="box-none" style={[styles.barPlace, { bottom }]}>
      <Glass style={styles.bar}>
        <View accessibilityRole="tabbar" style={styles.tabs}>
          <Animated.View
            testID="tab-pill"
            pointerEvents="none"
            style={[styles.pill, { transform: [{ translateX: Animated.multiply(at, TAB_WIDTH) }] }]}
          />
          {tabs.map((name) => {
            const on = open === name;
            return (
              <Pressable
                key={name}
                accessibilityRole="tab"
                accessibilityLabel={TABS[name].label}
                accessibilityState={{ selected: on }}
                onPress={() => onOpen(name)}
                style={({ pressed }) => [styles.tab, pressed && styles.tabPressed]}
              >
                <Icon name={TABS[name].icon} size={24} color={on ? colors.accent : colors.text} />
                <Text maxFontSizeMultiplier={1.5} style={[styles.tabLabel, on && styles.tabLabelOn]}>
                  {TABS[name].label}
                </Text>
              </Pressable>
            );
          })}
        </View>
      </Glass>
    </View>
  );
}

export default function App() {
  const { width } = useWindowDimensions();
  const built = useMemo(() => {
    const config = configFromBuild();
    if (typeof config === 'string') return { problem: CONFIG_PROBLEMS[config] } as const;
    const client = makeClient(config);
    // The chat: the one backend function the app calls that is not a database function.
    // It is sent the signed-in user's own token, like every call. Status 0: not reached.
    const ask: Ask = async (body) => {
      const { data, error } = await client.functions.invoke('chat', { body });
      if (!error) return { status: 200, data };
      const status = (error as { context?: { status?: unknown } }).context?.status;
      return { status: typeof status === 'number' ? status : 0, data: null };
    };
    const door = makeDoor((name, args) => client.rpc(name, args), ask);
    // The system browser, for a sign-in that is not ours to show: Google's, GitHub's, and Plaid's page for a bank.
    const browser: AuthBrowser = (url, back) => WebBrowser.openAuthSessionAsync(url, back);
    // Google's own sign-in. It comes back to this app's address.
    const google = () => connectGoogle(door, browser, config.supabaseUrl, Linking.createURL('google'));
    // Plaid's page for a bank. It comes back to this app's address.
    const bank = () => connectBank(door, browser, config.supabaseUrl, Linking.createURL('bank'));
    // GitHub's own sign-in. It comes back to this app's address.
    const github = () => connectGithub(door, browser, config.supabaseUrl, Linking.createURL('github'));
    // A site's own sign-in page, which the backend's browser shows for a few minutes. The
    // user signs in there themselves and closes it.
    const page: PageBrowser = (url) => WebBrowser.openBrowserAsync(url);
    const site = (key: string) => signInOnSite(door, page, key);
    // The logins the user picked from their password file, for the next sign-in.
    const logins = makeKeptLogins(phoneStore());
    return { client, auth: makeAuth(client.auth, AsyncStorage), door, google, bank, github, site, logins } as const;
  }, []);
  const [session, setSession] = useState<Session | null | undefined>(undefined); // undefined: not read yet
  // Whether this phone has had an account that was not deleted from it. Undefined: not read yet.
  const [had, setHad] = useState<boolean | undefined>(undefined);
  const [deleted, setDeleted] = useState(false);
  const [unread, setUnread] = useState(false);
  // Only for what is drawn. "Try again" sets it, so that the "could not open" sentence stays
  // up while the phone is asked again. The read is as it was: until a session is seen, it
  // is running for as long as `unread` is off.
  const [again, setAgain] = useState(false);
  const [tab, setTab] = useState<Tab>('home');
  // The chat comes when a dream is seen running, and stays for as long as the app is open.
  const [chatOn, setChatOn] = useState(false);
  // The conversation lives here, on the phone, for as long as the app is open.
  const [talk, setTalk] = useState<ChatLine[]>([]);

  // The id of the account that was deleted from this phone. Its session can still be
  // stored for a moment, or for good when the phone could not remove it: it counts as none.
  const gone = useRef<string | null>(null);

  const seen = useCallback((found: Session | null) => {
    const next = found && found.user.id === gone.current ? null : found;
    setSession(next);
    if (next) setHad(true);
    else {
      // The account is gone from the phone: so are its chat and what was said in it.
      setTab('home');
      setChatOn(false);
      setTalk([]);
    }
  }, []);

  // A session that could not be read or renewed is not a session that is gone. Only a
  // clean "nothing stored" counts as none: a new account made over one that was merely out
  // of reach for a moment would lose the old one for good.
  const read = useCallback(() => {
    if ('problem' in built) return;
    setUnread(false);
    built.client.auth
      .getSession()
      .then(({ data, error }) => {
        if (error) return setUnread(true);
        seen(data.session);
        // A session found with no mark gets one: the account was made, the mark was not.
        if (data.session) void built.auth.remember();
      })
      .catch(() => setUnread(true));
  }, [built, seen]);

  useEffect(() => {
    if ('problem' in built) return;
    read();
    void built.auth.hadAccount().then((marked) => setHad((now) => now || marked));
    // The library's first report is left out: it says "no session" for one it could not
    // load as well, and the read above tells the two apart.
    const { data } = built.client.auth.onAuthStateChange((event, next) => {
      if (event !== 'INITIAL_SESSION') seen(next);
    });
    return () => data.subscription.unsubscribe();
  }, [built, read, seen]);

  // An account is made only right after the phone was asked for its session and answered
  // cleanly that it holds none. A session that is back in reach is used, and nothing is made.
  const start = useCallback(async (): Promise<string | null> => {
    if ('problem' in built) return null;
    try {
      const { data, error } = await built.client.auth.getSession();
      if (error) return NOT_READ;
      if (data.session && data.session.user.id !== gone.current) {
        seen(data.session);
        setDeleted(false);
        return null;
      }
    } catch {
      return NOT_READ;
    }
    const failed = await built.auth.start();
    if (!failed) setDeleted(false);
    return failed;
  }, [built, seen]);
  const starter = useMemo(() => ({ start }), [start]);

  // For after a sign-out. The library announces it as soon as the session is off the
  // phone, and not at all when it could not take it off. Only that second case is acted
  // on here: a deleted account's session that is still stored counts as none.
  const look = useCallback(() => {
    if ('problem' in built) return;
    return built.client.auth
      .getSession()
      .then(({ data, error }) => {
        if (!error && data.session && data.session.user.id === gone.current) seen(data.session);
      })
      .catch(() => undefined);
  }, [built, seen]);

  // The backend answered as if nobody were signed in. That can be a session that is gone,
  // or a token the backend no longer takes. The sign-in service is asked for a new token
  // first: a session that is still good gets one, and the next call works. Nothing stored
  // is deleted here: the app says the account is out of reach only when the phone holds no
  // session at all, which is also how the library leaves it once a session is truly over.
  const sessionDoubted = useCallback(() => {
    if ('problem' in built) return;
    const auth = built.client.auth;
    auth
      .refreshSession()
      .catch(() => undefined)
      .then(() => auth.getSession())
      .then(({ data, error }) => {
        if (!error && !data.session) seen(null);
      })
      .catch(() => undefined);
  }, [built, seen]);

  let body;
  if ('problem' in built) {
    body = <Text style={styles.notice}>{built.problem}</Text>;
  } else if (session === undefined) {
    // It scrolls, so that large text cannot push the button off the screen.
    body =
      unread || again ? (
        <ScrollView alwaysBounceVertical={false} contentContainerStyle={styles.unread}>
          <Text style={styles.unreadText}>{NOT_READ}</Text>
          <Button
            label="Try again"
            onPress={() => {
              setAgain(true);
              read();
            }}
            busy={!unread}
          />
        </ScrollView>
      ) : (
        <Opening />
      );
  } else if (session === null && had === undefined) {
    body = <Opening />;
  } else if (session === null) {
    // No account on this phone yet: the app makes one by itself. An account that was here
    // and is gone is said so first, and a new one waits for a tap.
    const notice = deleted ? DELETED : had ? OUT_OF_REACH : null;
    body = <Start auth={starter} notice={notice} />;
  } else {
    body = (
      <>
        <View style={styles.grow}>
          {tab === 'home' ? (
            <Home
              door={built.door}
              onSessionEnded={sessionDoubted}
              onDreaming={() => setChatOn(true)}
              connectGoogle={built.google}
              connectBank={built.bank}
              connectGithub={built.github}
              signInOnSite={built.site}
              pickPasswords={pickPasswordFile}
              logins={built.logins}
            />
          ) : tab === 'chat' ? (
            <Chat door={built.door} lines={talk} onLines={setTalk} onSessionEnded={sessionDoubted} />
          ) : (
            <Account
              door={built.door}
              auth={{ signOut: () => built.auth.signOut().then(look) }}
              onDeleted={() => {
                gone.current = session.user.id;
                setDeleted(true);
                void built.logins.forget().catch(() => undefined);
              }}
              onSessionEnded={sessionDoubted}
            />
          )}
        </View>
        <Bar tabs={chatOn ? (['home', 'chat', 'account'] as const) : (['home', 'account'] as const)} open={tab} onOpen={setTab} />
      </>
    );
  }

  return (
    <SafeAreaProvider>
      <Backdrop width={width} />
      <SafeAreaView edges={['top', 'left', 'right']} style={styles.screen}>
        <StatusBar style="light" />
        {body}
      </SafeAreaView>
    </SafeAreaProvider>
  );
}

const styles = StyleSheet.create({
  // Clear: the backdrop behind it is the background.
  screen: { flex: 1 },
  grow: { flex: 1 },
  waiting: { flex: 1, alignItems: 'center', justifyContent: 'center' },
  notice: { ...type.lead, color: colors.text, padding: space.l },
  unread: { flexGrow: 1, padding: space.l, justifyContent: 'center', gap: space.m },
  unreadText: { ...type.lead, color: colors.text },
  // The bar hugs its tabs and stands in the middle.
  barPlace: { position: 'absolute', left: 0, right: 0, alignItems: 'center' },
  bar: { height: BAR_HEIGHT, borderRadius: BAR_HEIGHT / 2, padding: space.xs },
  tabs: { flex: 1, flexDirection: 'row' },
  // Each tab is as wide as the next, so the pill can slide from one to the other.
  tab: { width: TAB_WIDTH, alignItems: 'center', justifyContent: 'center', gap: 2 },
  // A capsule one inset inside the bar's, so the two curves run together.
  pill: {
    position: 'absolute', left: 0, top: 0, bottom: 0, width: TAB_WIDTH,
    borderRadius: (BAR_HEIGHT - 2 * space.xs) / 2, backgroundColor: 'rgba(255, 255, 255, 0.14)',
  },
  tabPressed: { opacity: 0.6 },
  tabLabel: { ...type.tiny, color: colors.text, fontWeight: '600' },
  tabLabelOn: { color: colors.accent },
});
