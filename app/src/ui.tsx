import { useEffect, useRef, type ReactNode } from 'react';
import {
  AccessibilityInfo, ActivityIndicator, Animated, Easing, Pressable, StyleSheet, Text, View,
  type StyleProp, type ViewStyle,
} from 'react-native';

import { colors, CONTROL_HEIGHT, radius, space, type } from './theme';

export function Button(props: { label: string; onPress: () => void; disabled?: boolean; busy?: boolean; kind?: 'main' | 'quiet' | 'danger' }) {
  const kind = props.kind ?? 'main';
  const off = props.disabled || props.busy;
  // A button that cannot be used goes grey, so that it is not the main thing on the screen.
  // A busy one is doing what was asked: it keeps its colours.
  const grey = !!props.disabled && !props.busy;
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityState={{ disabled: !!off, busy: !!props.busy }}
      disabled={off}
      onPress={props.onPress}
      style={({ pressed }) => [
        styles.button,
        styles[kind],
        grey && (kind === 'main' ? styles.mainOff : styles.outlineOff),
        props.busy && styles.busy,
        pressed && styles.pressed,
      ]}
    >
      {props.busy ? <ActivityIndicator style={styles.spinner} color={kind === 'main' ? colors.accentText : colors.text} /> : null}
      <Text
        style={[
          styles.label,
          kind === 'main' ? styles.mainLabel : kind === 'danger' ? styles.dangerLabel : styles.quietLabel,
          grey && styles.offLabel,
        ]}
      >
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
  // The live region below is Android's. An iPhone speaks only what it is asked to.
  useEffect(() => {
    if (text) AccessibilityInfo.announceForAccessibility(text);
  }, [text]);
  if (!text) return null;
  return (
    <Text accessibilityRole="alert" accessibilityLiveRegion="polite" style={styles.problem}>
      {text}
    </Text>
  );
}

/** What is inside comes into view over `ms`, and not in one frame. */
export function FadeIn({ ms, style, children }: { ms: number; style?: StyleProp<ViewStyle>; children: ReactNode }) {
  const shown = useRef(new Animated.Value(0)).current;
  useEffect(() => {
    const fade = Animated.timing(shown, { toValue: 1, duration: ms, easing: Easing.out(Easing.cubic), useNativeDriver: true });
    fade.start();
    return () => fade.stop();
  }, [shown, ms]);
  return <Animated.View style={[style, { opacity: shown }]}>{children}</Animated.View>;
}

/** A spinner in the middle of the room it is given, for a wait with nothing to show yet. */
export function Waiting({ label }: { label: string }) {
  return (
    <View style={styles.waiting}>
      <ActivityIndicator color={colors.dim} accessibilityLabel={label} />
    </View>
  );
}

const styles = StyleSheet.create({
  button: {
    minHeight: CONTROL_HEIGHT, borderRadius: radius.control, paddingHorizontal: space.m, flexDirection: 'row',
    alignItems: 'center', justifyContent: 'center',
  },
  main: { backgroundColor: colors.accent },
  quiet: { backgroundColor: 'transparent', borderWidth: 1, borderColor: colors.dim },
  danger: { backgroundColor: 'transparent', borderWidth: 1, borderColor: colors.danger },
  mainOff: { backgroundColor: colors.line },
  outlineOff: { borderColor: colors.line },
  busy: { opacity: 0.7 },
  pressed: { opacity: 0.6 },
  // Out of the row, so that the label stays where it is when the spinner comes.
  spinner: { position: 'absolute', left: space.m },
  label: { ...type.lead, fontWeight: '600' },
  mainLabel: { color: colors.accentText },
  quietLabel: { color: colors.text },
  dangerLabel: { color: colors.danger },
  offLabel: { color: colors.dim },
  card: { backgroundColor: colors.card, borderRadius: radius.card, padding: space.m, gap: space.m },
  problem: { color: colors.danger, ...type.body },
  waiting: { flex: 1, alignItems: 'center', justifyContent: 'center', padding: space.xl },
});
