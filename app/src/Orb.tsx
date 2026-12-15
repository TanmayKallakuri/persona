import { useEffect, useMemo, useRef, useState } from 'react';
import { AccessibilityInfo, Animated, Easing, StyleSheet, View } from 'react-native';
import Svg, { Circle, Defs, Path, RadialGradient, Stop } from 'react-native-svg';

import { colors } from './theme';

const BOX = 110; // half the side of the drawing, in its own units
const STEPS = 144; // points along one outline
const LAP_MS = 120_000; // every ring is back where it began after this long

/** One wavy outline. `turns` is how many times it goes round in a lap: a whole number, so
 * the lap ends where it began and the loop shows no jump. */
const RINGS = [
  { radius: 72, lobes: 4, depth: 0.09, turns: -3, color: colors.accent, width: 1.2, opacity: 0.55 },
  { radius: 79, lobes: 5, depth: 0.07, turns: 4, color: colors.orbViolet, width: 2.4, opacity: 0.95 },
  { radius: 85, lobes: 7, depth: 0.05, turns: -6, color: colors.orbCyan, width: 1.7, opacity: 0.85 },
  { radius: 91, lobes: 9, depth: 0.035, turns: 9, color: colors.orbPink, width: 1.2, opacity: 0.7 },
];

/** A closed outline around a circle whose radius swells and sinks `lobes` times on the way
 * round, with a smaller second wave on top so that no two swells look the same. */
export function wavyPath(radius: number, lobes: number, depth: number): string {
  let d = '';
  for (let i = 0; i < STEPS; i++) {
    const angle = (i / STEPS) * Math.PI * 2;
    const r = radius * (1 + depth * Math.sin(lobes * angle) + (depth / 2) * Math.sin((lobes + 3) * angle + 1.3));
    d += `${i === 0 ? 'M' : 'L'}${(r * Math.cos(angle)).toFixed(2)} ${(r * Math.sin(angle)).toFixed(2)}`;
  }
  return `${d}Z`;
}

/** The dreaming light: wavy rings that turn against each other round a glowing core.
 * It stands still for someone who has asked their phone for less motion, and until the
 * phone has said whether they have. */
export function Orb({ size = 280 }: { size?: number }) {
  const lap = useRef(new Animated.Value(0)).current;
  const breath = useRef(new Animated.Value(0)).current;
  const [still, setStill] = useState<boolean | null>(null); // null: not known yet

  useEffect(() => {
    let alive = true;
    AccessibilityInfo.isReduceMotionEnabled()
      .then((reduced) => alive && setStill(reduced))
      .catch(() => alive && setStill(false));
    const changed = AccessibilityInfo.addEventListener('reduceMotionChanged', setStill);
    return () => {
      alive = false;
      changed.remove();
    };
  }, []);

  useEffect(() => {
    if (still !== false) {
      lap.setValue(0);
      breath.setValue(0);
      return;
    }
    const turning = Animated.loop(
      Animated.timing(lap, { toValue: 1, duration: LAP_MS, easing: Easing.linear, useNativeDriver: true }),
    );
    const breathing = Animated.loop(
      Animated.sequence([
        Animated.timing(breath, { toValue: 1, duration: 3200, easing: Easing.inOut(Easing.quad), useNativeDriver: true }),
        Animated.timing(breath, { toValue: 0, duration: 3200, easing: Easing.inOut(Easing.quad), useNativeDriver: true }),
      ]),
    );
    turning.start();
    breathing.start();
    return () => {
      turning.stop();
      breathing.stop();
    };
  }, [breath, lap, still]);

  const paths = useMemo(() => RINGS.map((ring) => wavyPath(ring.radius, ring.lobes, ring.depth)), []);
  const view = `${-BOX} ${-BOX} ${BOX * 2} ${BOX * 2}`;
  const swell = breath.interpolate({ inputRange: [0, 1], outputRange: [0.94, 1.06] });
  const glow = breath.interpolate({ inputRange: [0, 1], outputRange: [0.7, 1] });

  return (
    <View
      testID="orb"
      style={{ width: size, height: size }}
      accessibilityElementsHidden
      importantForAccessibility="no-hide-descendants"
    >
      <Animated.View style={[StyleSheet.absoluteFill, { opacity: glow, transform: [{ scale: swell }] }]}>
        <Svg width={size} height={size} viewBox={view}>
          <Defs>
            <RadialGradient id="halo" cx="0" cy="0" r={BOX} gradientUnits="userSpaceOnUse">
              <Stop offset="0" stopColor={colors.orbViolet} stopOpacity="0.55" />
              <Stop offset="0.55" stopColor={colors.orbViolet} stopOpacity="0.16" />
              <Stop offset="1" stopColor={colors.orbViolet} stopOpacity="0" />
            </RadialGradient>
            <RadialGradient id="core" cx="0" cy="0" r="44" gradientUnits="userSpaceOnUse">
              <Stop offset="0" stopColor={colors.text} stopOpacity="0.95" />
              <Stop offset="0.35" stopColor={colors.accent} stopOpacity="0.7" />
              <Stop offset="1" stopColor={colors.orbCyan} stopOpacity="0" />
            </RadialGradient>
          </Defs>
          <Circle cx="0" cy="0" r={BOX} fill="url(#halo)" />
          <Circle cx="0" cy="0" r="44" fill="url(#core)" />
        </Svg>
      </Animated.View>
      {RINGS.map((ring, index) => {
        const rotate = lap.interpolate({ inputRange: [0, 1], outputRange: ['0deg', `${ring.turns * 360}deg`] });
        return (
          <Animated.View key={ring.lobes} style={[StyleSheet.absoluteFill, { transform: [{ rotate }] }]}>
            <Svg width={size} height={size} viewBox={view}>
              <Path d={paths[index]} fill="none" stroke={ring.color} strokeWidth={ring.width} opacity={ring.opacity} />
            </Svg>
          </Animated.View>
        );
      })}
    </View>
  );
}
