import { useState } from 'react';
import { KeyboardAvoidingView, Platform, StyleSheet, Text, TextInput, View } from 'react-native';

import { cleanCode, cleanEmail, type Auth } from '../auth';
import { colors, space } from '../theme';
import { Button, Problem } from '../ui';

export function SignIn({ auth }: { auth: Pick<Auth, 'sendCode' | 'verify'> }) {
  const [email, setEmail] = useState('');
  const [sentTo, setSentTo] = useState<string | null>(null);
  const [code, setCode] = useState('');
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  async function send() {
    const address = cleanEmail(email);
    if (!address) {
      setProblem('That does not look like an email address.');
      return;
    }
    setBusy(true);
    setProblem(null);
    const failed = await auth.sendCode(address);
    setBusy(false);
    if (failed) setProblem(failed);
    else setSentTo(address);
  }

  async function verify() {
    const digits = cleanCode(code);
    if (!sentTo || !digits) {
      setProblem('The code is the number in the email we sent.');
      return;
    }
    setBusy(true);
    setProblem(null);
    const failed = await auth.verify(sentTo, digits);
    setBusy(false);
    // When the code is right the app itself moves on: it watches the session.
    if (failed) setProblem(failed);
  }

  function startOver() {
    setSentTo(null);
    setCode('');
    setProblem(null);
  }

  return (
    <KeyboardAvoidingView style={styles.screen} behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
      <View style={styles.top}>
        <Text style={styles.name}>Persona</Text>
        <Text style={styles.lede}>It learns how you do things, so it can do them for you.</Text>
      </View>
      {sentTo === null ? (
        <View style={styles.form}>
          <Text style={styles.label}>Your email</Text>
          <TextInput
            accessibilityLabel="Your email"
            autoCapitalize="none"
            autoComplete="email"
            autoCorrect={false}
            inputMode="email"
            onChangeText={setEmail}
            onSubmitEditing={send}
            placeholder="you@example.com"
            placeholderTextColor={colors.dim}
            returnKeyType="send"
            style={styles.input}
            textContentType="emailAddress"
            value={email}
          />
          <Problem text={problem} />
          <Button label="Send me a code" onPress={send} busy={busy} />
          <Text style={styles.note}>No password. We email you a code each time you sign in.</Text>
        </View>
      ) : (
        <View style={styles.form}>
          <Text style={styles.label}>The code we sent to {sentTo}</Text>
          <TextInput
            accessibilityLabel="The code from the email"
            autoComplete="one-time-code"
            inputMode="numeric"
            maxLength={10}
            onChangeText={setCode}
            onSubmitEditing={verify}
            placeholder="123456"
            placeholderTextColor={colors.dim}
            returnKeyType="done"
            style={[styles.input, styles.code]}
            textContentType="oneTimeCode"
            value={code}
          />
          <Problem text={problem} />
          <Button label="Sign in" onPress={verify} busy={busy} />
          <Button label="Use another email" onPress={startOver} kind="quiet" disabled={busy} />
        </View>
      )}
    </KeyboardAvoidingView>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, padding: space.l, justifyContent: 'center', gap: space.xl },
  top: { gap: space.s },
  name: { color: colors.text, fontSize: 40, fontWeight: '700', letterSpacing: -0.5 },
  lede: { color: colors.dim, fontSize: 17, lineHeight: 24 },
  form: { gap: space.m },
  label: { color: colors.text, fontSize: 15, fontWeight: '600' },
  input: {
    minHeight: 50, borderRadius: 14, borderWidth: 1, borderColor: colors.line, backgroundColor: colors.card,
    color: colors.text, fontSize: 17, paddingHorizontal: space.m,
  },
  code: { fontSize: 24, letterSpacing: 6, fontVariant: ['tabular-nums'] },
  note: { color: colors.dim, fontSize: 14, lineHeight: 20 },
});
