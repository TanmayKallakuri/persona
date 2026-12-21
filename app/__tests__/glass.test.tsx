import { render, screen } from '@testing-library/react-native';
import { AccessibilityInfo, StyleSheet, Text } from 'react-native';

// An iPhone from before the glass.
jest.mock('expo-glass-effect', () => {
  const { View } = jest.requireActual('react-native');
  return { GlassView: View, GlassContainer: View, isLiquidGlassAvailable: () => false, isGlassEffectAPIAvailable: () => false };
});

import { Glass } from '../src/ui';

afterEach(() => jest.restoreAllMocks());

type Drawn = ReturnType<typeof screen.getByText>;
/** Everything that is drawn, from the top down, found from any one thing on the screen. */
const drawn = (from: Drawn): Drawn[] => {
  let top = from;
  while (top.parent) top = top.parent;
  const under = (at: Drawn): Drawn[] => [at, ...at.children.flatMap((part) => (typeof part === 'string' ? [] : under(part)))];
  return under(top);
};

test('an iPhone from before the glass gets a blur, clipped to the shape it is given', async () => {
  jest.spyOn(AccessibilityInfo, 'isReduceTransparencyEnabled').mockResolvedValue(false);
  await render(
    <Glass style={{ height: 64, borderRadius: 32 }}>
      <Text>Home</Text>
    </Glass>,
  );
  const blur = drawn(screen.getByText('Home')).filter((node) => node.props.tint === 'systemChromeMaterialDark');
  expect(blur.length).toBeGreaterThan(0);
  expect(blur[0].props.intensity).toBe(80);
  // A blur does not round its own corners: it is clipped.
  const clipped = drawn(screen.getByText('Home')).map((node) => StyleSheet.flatten(node.props.style) ?? {}).filter((style) => style.overflow === 'hidden');
  expect(clipped).toContainEqual(expect.objectContaining({ height: 64, borderRadius: 32 }));
  expect(screen.getByText('Home')).toBeOnTheScreen();
});

test('on an iPhone from before the glass the main button is its plain colour', async () => {
  jest.spyOn(AccessibilityInfo, 'isReduceTransparencyEnabled').mockResolvedValue(false);
  await render(
    <Glass tint="#6d7cff" style={{ height: 50, borderRadius: 25 }}>
      <Text>Start dreaming</Text>
    </Glass>,
  );
  expect(StyleSheet.flatten(screen.getByText('Start dreaming').parent!.props.style)).toMatchObject({ backgroundColor: '#6d7cff', height: 50, borderRadius: 25 });
});
