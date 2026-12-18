import { BlurView } from 'expo-blur';
import { GlassView, isGlassEffectAPIAvailable, isLiquidGlassAvailable } from 'expo-glass-effect';
import * as Haptics from 'expo-haptics';
import { SymbolView, type SymbolViewProps } from 'expo-symbols';
import { Children, useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import {
  AccessibilityInfo, ActivityIndicator, Animated, Easing, Pressable, StyleSheet, Text, View,
  type StyleProp, type ViewStyle,
} from 'react-native';
import { SafeAreaInsetsContext } from 'react-native-safe-area-context';

import { BAR_HEIGHT, colors, CONTROL_HEIGHT, radius, space, type } from './theme';

/** The name of one of the iPhone's own symbols. */
export type IconName = SymbolViewProps['name'];

/** One of the iPhone's own symbols, in one colour. A decoration: the words beside it say
 * what it stands for, so a screen reader passes it by. */
export function Icon({ name, size = 22, color = colors.text }: { name: IconName; size?: number; color?: string }) {
  return (
    <SymbolView
      name={name}
      size={size}
      tintColor={color}
      type="monochrome"
      resizeMode="scaleAspectFit"
      style={{ width: size, height: size }}
      accessibilityElementsHidden
      importantForAccessibility="no"
    />
  );
}

/** A light tap under the finger. A phone that cannot give one says nothing. */
export function tap() {
  void Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Light).catch(() => undefined);
}

/** The tick the iPhone gives when a choice moves. */
export function tick() {
  void Haptics.selectionAsync().catch(() => undefined);
}

// Asked once: an iPhone does not gain or lose its glass while the app runs.
const HAS_GLASS = isLiquidGlassAvailable() && isGlassEffectAPIAvailable();

/** The iPhone's glass: for the bar, the chat's field and its model switch, and for every
 * button. Not for what is read: groups and words stay on plain sheets. `tint` colours the
 * glass, for the one main thing on a screen. An iPhone from before the glass gets the blur
 * it has always had, and someone who asked their phone for less transparency gets a plain
 * surface. The glass answers a touch by itself: it swells and catches the light. */
export function Glass({ style, tint, children }: { style?: StyleProp<ViewStyle>; tint?: string; children: ReactNode }) {
  const [plain, setPlain] = useState(false);
  useEffect(() => {
    let alive = true;
    AccessibilityInfo.isReduceTransparencyEnabled()
      .then((asked) => alive && setPlain(asked))
      .catch(() => undefined);
    const changed = AccessibilityInfo.addEventListener('reduceTransparencyChanged', setPlain);
    return () => {
      alive = false;
      changed.remove();
    };
  }, []);
  if (plain) return <View style={[styles.solid, style, tint ? { backgroundColor: tint } : null]}>{children}</View>;
  if (HAS_GLASS) {
    return (
      <GlassView glassEffectStyle="regular" colorScheme="dark" isInteractive tintColor={tint} style={style}>
        {children}
      </GlassView>
    );
  }
  if (tint) return <View style={[style, { backgroundColor: tint }]}>{children}</View>;
  return (
    <BlurView tint="systemChromeMaterialDark" intensity={80} style={[styles.blur, style]}>
      {children}
    </BlurView>
  );
}

/** How far the floating bar stands off the foot of the screen, and the room a screen
 * leaves for it under its last line. */
export function useBar(): { bottom: number; room: number } {
  // A screen drawn on its own, outside the app's frame, has no inset to go by.
  const inset = useContext(SafeAreaInsetsContext)?.bottom ?? 0;
  // Where the screen has a home indicator the bar sits just above it.
  const bottom = Math.max(inset - space.s, space.m);
  return { bottom, room: bottom + BAR_HEIGHT + space.m };
}

export function Button(props: {
  label: string;
  /** Fewer words to show, where the row already names the thing. A screen reader still
   * hears the whole label. */
  brief?: string;
  onPress: () => void;
  disabled?: boolean;
  busy?: boolean;
  kind?: 'main' | 'quiet' | 'danger';
  /** Small: as wide as its words, for the end of a row. */
  small?: boolean;
}) {
  const kind = props.kind ?? 'main';
  const off = props.disabled || props.busy;
  // A button that cannot be used loses its colour, so that it is not the main thing on
  // the screen. A busy one is doing what was asked: it keeps its colours.
  const grey = !!props.disabled && !props.busy;
  return (
    // The glass stays where it is whatever the button's state: only its tint and its
    // words change. A piece of glass that comes and goes is drawn worse each time.
    <Glass tint={kind === 'main' && !grey ? colors.accent : undefined} style={[styles.button, props.small && styles.small]}>
      <Pressable
        accessibilityRole="button"
        accessibilityLabel={props.label}
        accessibilityState={{ disabled: !!off, busy: !!props.busy }}
        disabled={off}
        hitSlop={props.small ? 6 : undefined}
        onPress={() => {
          if (kind === 'main') tap();
          props.onPress();
        }}
        style={({ pressed }) => [styles.hit, props.small && styles.smallHit, props.busy && styles.busy, pressed && styles.pressed]}
      >
        {props.busy ? (
          <ActivityIndicator
            style={props.small ? styles.smallSpinner : styles.spinner}
            color={kind === 'danger' ? colors.danger : colors.text}
          />
        ) : null}
        <Text
          style={[
            styles.label,
            props.small && styles.smallLabel,
            kind === 'danger' ? styles.dangerLabel : styles.plainLabel,
            grey && styles.offLabel,
            // The spinner takes the words' place in a small button, which has no room for both.
            props.small && props.busy && styles.hidden,
          ]}
        >
          {props.brief ?? props.label}
        </Text>
      </Pressable>
    </Glass>
  );
}

export function Card({ children }: { children: ReactNode }) {
  return <View style={styles.card}>{children}</View>;
}

/** Rows that belong together, as the iPhone's own settings show them: one rounded group,
 * a hairline between two rows. */
export function Group({ children }: { children: ReactNode }) {
  const rows = Children.toArray(children);
  return (
    <View style={styles.group}>
      {rows.map((row, index) => (
        <View key={index}>
          {index > 0 ? <View style={styles.hairline} /> : null}
          {row}
        </View>
      ))}
    </View>
  );
}

/** One row of a group: a small coloured tile with a symbol, what the row is, what stands
 * at its end, and a line or two under it. Good news is a green tick at the end of the
 * row, with the words beside it: never colour alone. */
export function Row(props: {
  icon: IconName;
  tile: string;
  title: string;
  detail: string;
  good?: boolean;
  children?: ReactNode;
}) {
  return (
    <View style={styles.row}>
      <View style={[styles.tile, { backgroundColor: props.tile }]}>
        <Icon name={props.icon} size={17} />
      </View>
      <View style={styles.rowBody}>
        <View style={styles.rowTop}>
          {/* A screen reader hears the row's two lines as one. */}
          <Text accessibilityLabel={`${props.title}. ${props.detail}`} style={styles.rowTitle}>
            {props.title}
          </Text>
          {props.good ? <Icon name="checkmark.circle.fill" size={22} color={colors.good} /> : null}
          {props.children}
        </View>
        {/* Not a stop of its own: the title above says both lines. */}
        <Text accessible={false} style={styles.rowDetail}>
          {props.detail}
        </Text>
      </View>
    </View>
  );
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

const TILE = 30;

const styles = StyleSheet.create({
  blur: { overflow: 'hidden', backgroundColor: 'rgba(28, 28, 30, 0.55)' },
  solid: { backgroundColor: colors.solid, borderWidth: StyleSheet.hairlineWidth, borderColor: colors.line },
  // The glass has the shape. What is pressed fills it.
  button: { minHeight: CONTROL_HEIGHT, borderRadius: radius.control },
  small: { minHeight: 34, borderRadius: 17, alignSelf: 'center' },
  // It does not grow to fill: left to, it stretched the glass down the screen. It may
  // grow with its words, for someone who reads large text.
  hit: { minHeight: CONTROL_HEIGHT, paddingHorizontal: space.l, flexDirection: 'row', alignItems: 'center', justifyContent: 'center' },
  smallHit: { minHeight: 34, paddingHorizontal: space.m },
  busy: { opacity: 0.7 },
  pressed: { opacity: 0.6 },
  // Out of the row, so that the label stays where it is when the spinner comes.
  spinner: { position: 'absolute', left: space.m },
  smallSpinner: { position: 'absolute' },
  label: { ...type.lead, fontWeight: '600' },
  smallLabel: { ...type.body, fontWeight: '600' },
  // On glass the words are plain white: the glass carries the colour.
  plainLabel: { color: colors.text },
  dangerLabel: { color: colors.danger },
  offLabel: { color: colors.dim },
  hidden: { opacity: 0 },
  card: {
    backgroundColor: colors.card, borderRadius: radius.card, borderCurve: 'continuous', padding: space.m, gap: space.m,
    borderWidth: StyleSheet.hairlineWidth, borderColor: colors.edge,
  },
  group: {
    backgroundColor: colors.card, borderRadius: radius.card, borderCurve: 'continuous', overflow: 'hidden',
    borderWidth: StyleSheet.hairlineWidth, borderColor: colors.edge,
  },
  // It starts where the words start, as on the iPhone.
  hairline: { height: StyleSheet.hairlineWidth, backgroundColor: colors.line, marginLeft: space.m + TILE + space.m },
  row: { flexDirection: 'row', gap: space.m, paddingHorizontal: space.m, paddingVertical: 14 },
  tile: { width: TILE, height: TILE, borderRadius: radius.tile, borderCurve: 'continuous', alignItems: 'center', justifyContent: 'center', marginTop: 2 },
  rowBody: { flex: 1, gap: 2 },
  // As tall as the small button, so a row with one and a row without line up.
  rowTop: { flexDirection: 'row', alignItems: 'center', gap: space.m, minHeight: 34 },
  rowTitle: { ...type.lead, color: colors.text, flex: 1 },
  rowDetail: { ...type.small, color: colors.dim },
  problem: { color: colors.danger, ...type.body },
  waiting: { flex: 1, alignItems: 'center', justifyContent: 'center', padding: space.xl },
});
