import { useEffect, useRef } from 'react';
import { Animated, Easing, StyleSheet, View } from 'react-native';

import { colors } from './theme';

/** A slow breathing light: shown while a dream is running. */
export function Pulse({ on }: { on: boolean }) {
  const breath = useRef(new Animated.Value(0)).current;
  useEffect(() => {
    if (!on) {
      breath.setValue(0);
      return;
    }
    const loop = Animated.loop(
      Animated.sequence([
        Animated.timing(breath, { toValue: 1, duration: 2400, easing: Easing.inOut(Easing.quad), useNativeDriver: true }),
        Animated.timing(breath, { toValue: 0, duration: 2400, easing: Easing.inOut(Easing.quad), useNativeDriver: true }),
      ]),
    );
    loop.start();
    return () => loop.stop();
  }, [breath, on]);
  const scale = breath.interpolate({ inputRange: [0, 1], outputRange: [1, 1.9] });
  const fade = breath.interpolate({ inputRange: [0, 1], outputRange: [0.45, 0] });
  return (
    <View style={styles.box} accessibilityElementsHidden importantForAccessibility="no-hide-descendants">
      {on ? <Animated.View style={[styles.halo, { opacity: fade, transform: [{ scale }] }]} /> : null}
      <View style={[styles.dot, !on && styles.resting]} />
    </View>
  );
}

const styles = StyleSheet.create({
  box: { width: 56, height: 56, alignItems: 'center', justifyContent: 'center' },
  halo: { position: 'absolute', width: 28, height: 28, borderRadius: 14, backgroundColor: colors.accent },
  dot: { width: 22, height: 22, borderRadius: 11, backgroundColor: colors.accent },
  resting: { backgroundColor: colors.line },
});
