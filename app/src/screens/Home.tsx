import { useCallback, useEffect, useRef, useState } from 'react';
import { RefreshControl, ScrollView, StyleSheet, Text, View } from 'react-native';

import { DoorError, type Door, type Site, type State } from '../door';
import { Orb } from '../Orb';
import { Pulse } from '../Pulse';
import { colors, space } from '../theme';
import { Button, Card, Problem } from '../ui';
import { canStartDream, dreamEnds, dreamLines, dreamProgress, errorLine, siteName, statusLine } from '../words';

const WATCH_MS = 30_000; // how often the state is read again while a dream runs

export function Home({ door, onSessionEnded }: { door: Door; onSessionEnded: () => void }) {
  const [state, setState] = useState<State | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null); // what is being done: a site key, 'dream' or 'refresh'
  const [now, setNow] = useState(() => Date.now()); // the time the dreaming screen counts down from
  const alive = useRef(true);
  const turn = useRef(0); // each call's number: only the newest reply is shown
  const working = useRef(false); // something the user asked for is running
  const quiet = useRef(false); // the message on the screen came from a quiet look
  const missed = useRef(0); // looks in a row that failed while a dream ran
  // Held in a ref, so that a parent that hands over a new function does not start a new read.
  const ended = useRef(onSessionEnded);
  ended.current = onSessionEnded;

  const failed = useCallback((error: unknown, fromLook: boolean) => {
    const code = error instanceof DoorError ? error.code : 'unknown';
    if (code === 'sign_in_first') ended.current();
    if (!alive.current) return;
    quiet.current = fromLook;
    setProblem(errorLine(code));
  }, []);

  /** Run one call: something the user asked for (`what` names it), or a quiet look at the
   * state. One thing at a time: while one runs, a pull, a tap or a look is ignored. A reply
   * is shown only if no newer call was started meanwhile. */
  const run = useCallback(
    async (what: string | null, call: () => Promise<State>) => {
      if (working.current) return;
      const mine = ++turn.current;
      if (what) {
        working.current = true;
        setBusy(what);
        setProblem(null);
      }
      try {
        const next = await call();
        if (alive.current && mine === turn.current) {
          setState(next);
          // With the state, so that the first look at a dream already counts from now.
          setNow(Date.now());
          // A quiet look takes away only a message that a quiet look put there: what the
          // user was told about their own tap stays until they do something.
          if (what || quiet.current) setProblem(null);
          missed.current = 0;
        }
      } catch (error) {
        // One missed look while a dream runs is not worth a message: the next comes soon.
        if (what || ++missed.current >= 2) failed(error, what === null);
      } finally {
        if (what) working.current = false;
        if (what && alive.current) setBusy(null);
      }
    },
    [failed],
  );

  useEffect(() => {
    alive.current = true;
    void run('refresh', () => door.state());
    return () => {
      alive.current = false;
    };
  }, [door, run]);

  const dreaming = state?.dream?.status === 'open';
  useEffect(() => {
    if (!dreaming) return;
    const timer = setInterval(() => {
      // Also when the look below is skipped or fails: the time left moves on regardless.
      setNow(Date.now());
      void run(null, () => door.state());
    }, WATCH_MS);
    return () => clearInterval(timer);
  }, [dreaming, door, run]);

  const pull = () => void run('refresh', () => door.state());
  const connect = (site: Site) =>
    void run(site.site, async () => {
      await door.connect(site.site);
      return door.state();
    });
  const startDream = () => void run('dream', () => door.startDream());

  const dream = dreamLines(state?.dream ?? null);
  const refresh = <RefreshControl refreshing={busy === 'refresh'} onRefresh={pull} tintColor={colors.dim} />;
  // While a dream runs the screen is the dream: there is nothing for the user to do.
  if (dreaming && state?.dream) {
    return (
      <ScrollView testID="home" contentContainerStyle={styles.dreaming} refreshControl={refresh}>
        <Problem text={problem} />
        <Orb />
        <Text style={styles.dreamingTitle}>{dream.title}</Text>
        <Text style={styles.ends}>{dreamEnds(state.dream, now)}</Text>
        <Text style={[styles.dim, styles.centered]}>{dreamProgress(state.dream)}</Text>
      </ScrollView>
    );
  }
  return (
    <ScrollView testID="home" contentContainerStyle={styles.content} refreshControl={refresh}>
      <Text style={styles.title}>Persona</Text>
      <Problem text={problem} />

      <Card>
        <View style={styles.dreamTop}>
          <Pulse on={dreaming} />
          <View style={styles.grow}>
            <Text style={styles.cardTitle}>{dream.title}</Text>
            <Text style={styles.dim}>{dream.detail}</Text>
          </View>
        </View>
        {state && !dreaming ? (
          <Button
            label="Start dreaming"
            onPress={startDream}
            busy={busy === 'dream'}
            disabled={busy !== null || !canStartDream(state.sites, state.dream)}
          />
        ) : null}
        {state && !dreaming && !canStartDream(state.sites, state.dream) ? (
          <Text style={styles.dim}>Sign in to a site first. Dreaming reads the sites you are signed in to.</Text>
        ) : null}
      </Card>

      <Text style={styles.section}>Your sites</Text>
      {state === null ? (
        <Text style={styles.dim}>{busy === 'refresh' ? 'Loading' : 'Pull down to load.'}</Text>
      ) : state.sites.length === 0 ? (
        <Text style={styles.dim}>No site can be connected yet.</Text>
      ) : (
        state.sites.map((site) => (
          <Card key={site.site}>
            <Text style={styles.cardTitle}>{siteName(site.site)}</Text>
            <Text style={[styles.dim, site.status === 'signed_in' && !site.paused && styles.good]}>{statusLine(site)}</Text>
            {site.status === 'not_connected' && !site.paused ? (
              <Button
                label={`Connect ${siteName(site.site)}`}
                onPress={() => connect(site)}
                busy={busy === site.site}
                disabled={busy !== null}
                kind="quiet"
              />
            ) : null}
            {(site.status === 'new' || site.status === 'needs_sign_in') && !site.paused ? (
              <Text style={styles.dim}>Signing in to a site from the app is not built yet.</Text>
            ) : null}
          </Card>
        ))
      )}
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  content: { padding: space.l, gap: space.m },
  dreaming: { flexGrow: 1, padding: space.l, gap: space.s, alignItems: 'center', justifyContent: 'center' },
  dreamingTitle: { color: colors.text, fontSize: 30, fontWeight: '700', letterSpacing: -0.5, marginTop: space.m },
  ends: { color: colors.accent, fontSize: 20, fontWeight: '600' },
  centered: { textAlign: 'center' },
  title: { color: colors.text, fontSize: 32, fontWeight: '700', letterSpacing: -0.5 },
  section: { color: colors.dim, fontSize: 13, fontWeight: '600', letterSpacing: 0.6, textTransform: 'uppercase', marginTop: space.s },
  dreamTop: { flexDirection: 'row', alignItems: 'center', gap: space.m },
  grow: { flex: 1, gap: 4 },
  cardTitle: { color: colors.text, fontSize: 18, fontWeight: '600' },
  dim: { color: colors.dim, fontSize: 15, lineHeight: 21 },
  good: { color: colors.good },
});
