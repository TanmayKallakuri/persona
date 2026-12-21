import { useEffect, useRef, useState } from 'react';
import { AccessibilityInfo, Animated, Easing, StyleSheet, View } from 'react-native';
import Svg, { Defs, RadialGradient, Rect, Stop } from 'react-native-svg';

import { colors } from './theme';

const DRIFT_MS = 26_000; // one way across; then back

/** One soft light: where it rests, how big it is, and how far it wanders. Sizes and
 * places are parts of the screen's width, so it looks the same on every iPhone. */
const LIGHTS = [
  { key: 'indigo', color: '#4c46e8', size: 1.5, x: -0.55, y: -0.5, dx: 0.3, dy: 0.16, strength: 0.6 },
  { key: 'violet', color: '#9a3df2', size: 1.25, x: 0.35, y: 0.15, dx: -0.34, dy: 0.2, strength: 0.42 },
  { key: 'cyan', color: '#1f9fd6', size: 1.35, x: -0.3, y: 1.25, dx: 0.4, dy: -0.18, strength: 0.4 },
  { key: 'rose', color: '#d6478f', size: 1.0, x: 0.5, y: 1.55, dx: -0.3, dy: -0.12, strength: 0.3 },
];

/** What lies behind every screen: black, with slow lights drifting in it. Glass shows
 * what is behind it, bent: over plain black it would only be a grey panel. The lights
 * stand still for someone who has asked their phone for less motion. */
export function Backdrop({ width }: { width: number }) {
  const drift = useRef(new Animated.Value(0)).current;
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
      drift.setValue(0);
      return;
    }
    const easing = Easing.inOut(Easing.sin);
    const drifting = Animated.loop(
      Animated.sequence([
        Animated.timing(drift, { toValue: 1, duration: DRIFT_MS, easing, useNativeDriver: true }),
        Animated.timing(drift, { toValue: 0, duration: DRIFT_MS, easing, useNativeDriver: true }),
      ]),
    );
    drifting.start();
    return () => drifting.stop();
  }, [drift, still]);

  return (
    <View testID="backdrop" pointerEvents="none" accessibilityElementsHidden importantForAccessibility="no-hide-descendants" style={styles.fill}>
      {LIGHTS.map((light) => {
        const size = light.size * width;
        const move = [
          { translateX: drift.interpolate({ inputRange: [0, 1], outputRange: [0, light.dx * width] }) },
          { translateY: drift.interpolate({ inputRange: [0, 1], outputRange: [0, light.dy * width] }) },
          { scale: drift.interpolate({ inputRange: [0, 1], outputRange: [1, 1.18] }) },
        ];
        return (
          <Animated.View
            key={light.key}
            style={{ position: 'absolute', left: light.x * width, top: light.y * width, width: size, height: size, transform: move }}
          >
            <Svg width={size} height={size}>
              <Defs>
                <RadialGradient id={light.key} cx="50%" cy="50%" r="50%">
                  <Stop offset="0" stopColor={light.color} stopOpacity={light.strength} />
                  <Stop offset="0.55" stopColor={light.color} stopOpacity={light.strength * 0.35} />
                  <Stop offset="1" stopColor={light.color} stopOpacity="0" />
                </RadialGradient>
              </Defs>
              <Rect width={size} height={size} fill={`url(#${light.key})`} />
            </Svg>
          </Animated.View>
        );
      })}
    </View>
  );
}

const styles = StyleSheet.create({
  fill: { position: 'absolute', top: 0, right: 0, bottom: 0, left: 0, backgroundColor: colors.background, overflow: 'hidden' },
});
