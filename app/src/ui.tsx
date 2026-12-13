import type { ReactNode } from 'react';
import { ActivityIndicator, Pressable, StyleSheet, Text, View } from 'react-native';

import { colors, space } from './theme';

export function Button(props: { label: string; onPress: () => void; disabled?: boolean; busy?: boolean; kind?: 'main' | 'quiet' | 'danger' }) {
  const kind = props.kind ?? 'main';
  const off = props.disabled || props.busy;
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityState={{ disabled: !!off, busy: !!props.busy }}
      disabled={off}
      onPress={props.onPress}
      style={({ pressed }) => [styles.button, styles[kind], off && styles.off, pressed && styles.pressed]}
    >
      {props.busy ? <ActivityIndicator color={kind === 'main' ? colors.accentText : colors.text} /> : null}
      <Text style={[styles.label, kind === 'main' ? styles.mainLabel : kind === 'danger' ? styles.dangerLabel : styles.quietLabel]}>
        {props.label}
      </Text>
    </Pressable>
  );
}

export function Card({ children }: { children: ReactNode }) {
  return <View style={styles.card}>{children}</View>;
}

/** One line that says what went wrong. Screen readers read it as it appears. */
export function Problem({ text }: { text: string | null }) {
  if (!text) return null;
  return (
    <Text accessibilityRole="alert" accessibilityLiveRegion="polite" style={styles.problem}>
      {text}
    </Text>
  );
}

const styles = StyleSheet.create({
  button: {
    minHeight: 50, borderRadius: 14, paddingHorizontal: space.m, flexDirection: 'row', gap: space.s,
    alignItems: 'center', justifyContent: 'center',
  },
  main: { backgroundColor: colors.accent },
  quiet: { backgroundColor: 'transparent', borderWidth: 1, borderColor: colors.line },
  danger: { backgroundColor: 'transparent', borderWidth: 1, borderColor: colors.danger },
  off: { opacity: 0.45 },
  pressed: { opacity: 0.8 },
  label: { fontSize: 16, fontWeight: '600' },
  mainLabel: { color: colors.accentText },
  quietLabel: { color: colors.text },
  dangerLabel: { color: colors.danger },
  card: { backgroundColor: colors.card, borderRadius: 18, padding: space.m, gap: space.s },
  problem: { color: colors.danger, fontSize: 15, lineHeight: 21 },
});
