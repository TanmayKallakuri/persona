import { useCallback, useEffect, useRef, useState } from 'react';
import { RefreshControl, ScrollView, StyleSheet, Text, View } from 'react-native';

import { DoorError, type Door, type Site, type State } from '../door';
import { Pulse } from '../Pulse';
import { colors, space } from '../theme';
import { Button, Card, Problem } from '../ui';
import { canStartDream, dreamLines, errorLine, siteName, statusLine } from '../words';

const WATCH_MS = 30_000; // how often the state is read again while a dream runs

export function Home({ door, onSessionEnded }: { door: Door; onSessionEnded: () => void }) {
  const [state, setState] = useState<State | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null); // what is being done: a site key, 'dream' or 'refresh'
  const alive = useRef(true);

  const failed = useCallback(
    (error: unknown) => {
      const code = error instanceof DoorError ? error.code : 'unknown';
      if (code === 'sign_in_first') onSessionEnded();
      else if (alive.current) setProblem(errorLine(code));
    },
    [onSessionEnded],
  );

  const refresh = useCallback(
    async (quiet = false) => {
      if (!quiet) setBusy('refresh');
      try {
        const next = await door.state();
        if (alive.current) {
          setState(next);
          setProblem(null);
        }
      } catch (error) {
        // A missed look while a dream runs is not worth a message: the next one comes soon.
        if (!quiet) failed(error);
      } finally {
        if (!quiet && alive.current) setBusy(null);
      }
    },
    [door, failed],
  );

  useEffect(() => {
    alive.current = true;
    void refresh();
    return () => {
      alive.current = false;
    };
  }, [refresh]);

  const dreaming = state?.dream?.status === 'open';
  useEffect(() => {
    if (!dreaming) return;
    const timer = setInterval(() => void refresh(true), WATCH_MS);
    return () => clearInterval(timer);
  }, [dreaming, refresh]);

  async function connect(site: Site) {
    setBusy(site.site);
    setProblem(null);
    try {
      await door.connect(site.site);
      const next = await door.state();
      if (alive.current) setState(next);
    } catch (error) {
      failed(error);
    } finally {
      if (alive.current) setBusy(null);
    }
  }

  async function startDream() {
    setBusy('dream');
    setProblem(null);
    try {
      const next = await door.startDream();
      if (alive.current) setState(next);
    } catch (error) {
      failed(error);
    } finally {
      if (alive.current) setBusy(null);
    }
  }

  const dream = dreamLines(state?.dream ?? null);
  return (
    <ScrollView
      contentContainerStyle={styles.content}
      refreshControl={<RefreshControl refreshing={busy === 'refresh'} onRefresh={() => void refresh()} tintColor={colors.dim} />}
    >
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
                onPress={() => void connect(site)}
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
  title: { color: colors.text, fontSize: 32, fontWeight: '700', letterSpacing: -0.5 },
  section: { color: colors.dim, fontSize: 13, fontWeight: '600', letterSpacing: 0.6, textTransform: 'uppercase', marginTop: space.s },
  dreamTop: { flexDirection: 'row', alignItems: 'center', gap: space.m },
  grow: { flex: 1, gap: 4 },
  cardTitle: { color: colors.text, fontSize: 18, fontWeight: '600' },
  dim: { color: colors.dim, fontSize: 15, lineHeight: 21 },
  good: { color: colors.good },
});
