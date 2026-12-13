import { useState } from 'react';
import { ScrollView, StyleSheet, Text, TextInput } from 'react-native';

import type { Auth } from '../auth';
import { DoorError, type Door } from '../door';
import { colors, space } from '../theme';
import { Button, Card, Problem } from '../ui';
import { errorLine } from '../words';

const WORD = 'DELETE';

export function Account(props: {
  email: string | null;
  door: Pick<Door, 'deleteEverything'>;
  auth: Pick<Auth, 'signOut'>;
  onGone: () => void;
  onSessionEnded: () => void;
}) {
  const [typed, setTyped] = useState('');
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  async function signOut() {
    if (busy) return;
    await props.auth.signOut();
    props.onGone();
  }

  async function deleteEverything() {
    if (busy || typed.trim() !== WORD) return;
    setBusy(true);
    setProblem(null);
    try {
      await props.door.deleteEverything();
    } catch (error) {
      const code = error instanceof DoorError ? error.code : 'unknown';
      setBusy(false);
      setProblem(errorLine(code));
      // Nothing was deleted. Whether the session is really gone is for the app to find out.
      if (code === 'sign_in_first') props.onSessionEnded();
      return;
    }
    // The account is gone: this phone's session goes with it.
    await props.auth.signOut();
    props.onGone();
  }

  return (
    <ScrollView contentContainerStyle={styles.content} keyboardShouldPersistTaps="handled">
      <Text style={styles.title}>Account</Text>
      <Card>
        <Text style={styles.dim}>Signed in as</Text>
        <Text style={styles.cardTitle}>{props.email ?? 'your email'}</Text>
        <Button label="Sign out" onPress={() => void signOut()} kind="quiet" disabled={busy} />
      </Card>

      <Card>
        <Text style={styles.cardTitle}>Delete everything</Text>
        <Text style={styles.dim}>
          This deletes your account, everything Persona learned about you, and the sign-ins it keeps for your sites. It
          cannot be undone.
        </Text>
        <TextInput
          accessibilityLabel={`Type ${WORD} to confirm`}
          autoCapitalize="characters"
          autoCorrect={false}
          onChangeText={setTyped}
          placeholder={`Type ${WORD} to confirm`}
          placeholderTextColor={colors.dim}
          style={styles.input}
          value={typed}
        />
        <Problem text={problem} />
        <Button
          label="Delete everything"
          onPress={() => void deleteEverything()}
          kind="danger"
          busy={busy}
          disabled={typed.trim() !== WORD}
        />
      </Card>
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  content: { padding: space.l, gap: space.m },
  title: { color: colors.text, fontSize: 32, fontWeight: '700', letterSpacing: -0.5 },
  cardTitle: { color: colors.text, fontSize: 18, fontWeight: '600' },
  dim: { color: colors.dim, fontSize: 15, lineHeight: 21 },
  input: {
    minHeight: 50, borderRadius: 14, borderWidth: 1, borderColor: colors.line, backgroundColor: colors.background,
    color: colors.text, fontSize: 17, paddingHorizontal: space.m,
  },
});
