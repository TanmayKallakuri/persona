import { useCallback, useEffect, useState } from 'react';
import { ActivityIndicator, StyleSheet, Text, View } from 'react-native';

import type { Auth } from '../auth';
import { colors, space } from '../theme';
import { Button, Problem } from '../ui';

/** What the app shows while the phone has no account.
 *
 * With no notice it makes the account by itself: the app is being opened for the first
 * time. With a notice it says what became of the account that was here and waits for a
 * tap, so a new account is never put in the old one's place without the user knowing.
 */
export function Start({ auth, notice }: { auth: Pick<Auth, 'start'>; notice: string | null }) {
  const [busy, setBusy] = useState(notice === null);
  const [problem, setProblem] = useState<string | null>(null);

  // A second call while one runs is safe: auth.start gives both the one answer.
  const start = useCallback(async () => {
    setBusy(true);
    setProblem(null);
    const failed = await auth.start();
    // When the account is made the app itself moves on: it watches the session.
    if (failed) {
      setBusy(false);
      setProblem(failed);
    }
  }, [auth]);

  useEffect(() => {
    if (notice === null) void start();
  }, [notice, start]);

  return (
    <View style={styles.screen}>
      <View style={styles.top}>
        <Text style={styles.name}>Persona</Text>
        <Text style={styles.lede}>It learns how you do things, so it can do them for you.</Text>
      </View>
      <View style={styles.form}>
        {notice ? <Text style={styles.notice}>{notice}</Text> : null}
        <Problem text={problem} />
        {notice || problem ? (
          <Button label={problem ? 'Try again' : 'Start again'} onPress={() => void start()} busy={busy} />
        ) : (
          <ActivityIndicator accessibilityLabel="Starting" color={colors.text} />
        )}
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, padding: space.l, justifyContent: 'center', gap: space.xl },
  top: { gap: space.s },
  name: { color: colors.text, fontSize: 40, fontWeight: '700', letterSpacing: -0.5 },
  lede: { color: colors.dim, fontSize: 17, lineHeight: 24 },
  form: { gap: space.m },
  notice: { color: colors.text, fontSize: 17, lineHeight: 24 },
});
