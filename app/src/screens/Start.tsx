import { useCallback, useEffect, useState } from 'react';
import { ActivityIndicator, ScrollView, StyleSheet, Text, View } from 'react-native';

import type { Auth } from '../auth';
import { colors, space, type } from '../theme';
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

  // It scrolls, so that large text cannot push the button off the screen.
  return (
    <ScrollView alwaysBounceVertical={false} contentContainerStyle={styles.screen}>
      <View style={styles.top}>
        <Text accessibilityRole="header" style={styles.name}>
          Persona
        </Text>
        <Text style={styles.lede}>It learns how you do things, so it can do them for you.</Text>
      </View>
      <View style={styles.form}>
        {notice ? <Text style={styles.notice}>{notice}</Text> : null}
        <Problem text={problem} />
        {notice || problem ? (
          <Button label={problem ? 'Try again' : 'Start a new account'} onPress={() => void start()} busy={busy} />
        ) : (
          <ActivityIndicator accessibilityLabel="Starting" color={colors.text} style={styles.spinner} />
        )}
      </View>
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  screen: { flexGrow: 1, padding: space.l, justifyContent: 'center', gap: space.xl },
  top: { gap: space.s },
  name: { ...type.title, color: colors.text, fontWeight: '700', letterSpacing: -0.5 },
  lede: { ...type.lead, color: colors.dim },
  // As tall as an error line, the gap and a button, so that swapping the spinner for them
  // does not make the block jump.
  form: { gap: space.m, minHeight: 87 },
  notice: { ...type.lead, color: colors.text },
  // On the same left edge as the text.
  spinner: { alignSelf: 'flex-start' },
});
