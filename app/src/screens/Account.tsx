import { useState } from 'react';
import { ScrollView, StyleSheet, Text, TextInput, View } from 'react-native';

import type { Auth } from '../auth';
import { DoorError, type Door } from '../door';
import { colors, CONTROL_HEIGHT, radius, space, type } from '../theme';
import { Button, Card, Problem, useBar } from '../ui';
import { errorLine } from '../words';

const WORD = 'DELETE';
const ASK = `Type ${WORD} to confirm`;

export function Account(props: {
  door: Pick<Door, 'deleteEverything'>;
  auth: Pick<Auth, 'signOut'>;
  onDeleted: () => void;
  onSessionEnded: () => void;
}) {
  const [typed, setTyped] = useState('');
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  // The bar floats over the foot of the screen: the last line stops above it.
  const foot = { paddingBottom: useBar().room };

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
    // The account is gone: the app is told first, so it can say so, and then this phone's
    // session goes with it.
    props.onDeleted();
    await props.auth.signOut();
  }

  return (
    <ScrollView contentContainerStyle={[styles.content, foot]} keyboardShouldPersistTaps="handled">
      <Text accessibilityRole="header" style={styles.title}>
        Account
      </Text>
      <Card>
        <View style={styles.words}>
          <Text accessibilityRole="header" style={styles.cardTitle}>
            Only this phone can open your account
          </Text>
          <Text style={styles.dim}>
            Persona has no sign-up and no password. What it learns is stored online, and only this phone can open it. If
            you delete the app or change phones, you cannot get this account back, so use Delete everything first.
          </Text>
        </View>
      </Card>

      <Card>
        <View style={styles.words}>
          <Text accessibilityRole="header" style={styles.cardTitle}>
            Delete everything
          </Text>
          <Text style={styles.dim}>
            This deletes your account and everything Persona learned about you, and the logins you imported from this
            phone. The sign-ins it keeps for your sites are removed later. It cannot be undone.
          </Text>
        </View>
        {/* Said in a line of its own: a placeholder is gone at the first letter. */}
        {/* For the eye. A screen reader hears the same words as the field's label, once. */}
        <Text accessible={false} style={styles.dim}>{ASK}</Text>
        <TextInput
          accessibilityLabel={ASK}
          autoCapitalize="characters"
          autoCorrect={false}
          onChangeText={setTyped}
          placeholder={WORD}
          placeholderTextColor={colors.dim}
          style={styles.input}
          value={typed}
        />
        <Button
          label="Delete everything"
          onPress={() => void deleteEverything()}
          kind="danger"
          busy={busy}
          disabled={typed.trim() !== WORD}
        />
        {/* Below the button, so that an error does not push it out from under the finger. */}
        <Problem text={problem} />
      </Card>
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  content: { paddingHorizontal: space.l, paddingTop: space.s, gap: space.m },
  title: { ...type.title, color: colors.text, fontWeight: '700', letterSpacing: 0.4 },
  words: { gap: space.xs },
  cardTitle: { ...type.lead, color: colors.text, fontWeight: '600' },
  dim: { ...type.body, color: colors.dim },
  // The size of the lead text with no line height of its own: one line, held in the middle.
  input: {
    minHeight: CONTROL_HEIGHT, borderRadius: radius.control, backgroundColor: colors.fill, color: colors.text,
    fontSize: type.lead.fontSize, paddingHorizontal: space.l,
  },
});
