import { act, render, screen } from '@testing-library/react-native';
import { AccessibilityInfo, Animated, StyleSheet } from 'react-native';

import { Backdrop } from '../src/Backdrop';
import { colors } from '../src/theme';

afterEach(() => jest.restoreAllMocks());

const backdrop = () => screen.getByTestId('backdrop', { includeHiddenElements: true });

test('the lights lie behind everything: black under them, out of the finger\'s way and out of a screen reader\'s', async () => {
  jest.spyOn(AccessibilityInfo, 'isReduceMotionEnabled').mockResolvedValue(true);
  await render(<Backdrop width={390} />);
  expect(StyleSheet.flatten(backdrop().props.style)).toMatchObject({ position: 'absolute', top: 0, bottom: 0, left: 0, right: 0, backgroundColor: colors.background, overflow: 'hidden' });
  expect(backdrop()).toHaveProp('pointerEvents', 'none');
  expect(backdrop()).toHaveProp('accessibilityElementsHidden', true);
  expect(backdrop()).toHaveProp('importantForAccessibility', 'no-hide-descendants');
  // Four lights, each sized by the screen's width.
  expect(backdrop().children).toHaveLength(4);
  for (const light of backdrop().children) {
    const style = typeof light === 'string' ? {} : StyleSheet.flatten(light.props.style);
    expect(style).toMatchObject({ position: 'absolute' });
    expect(style.width).toBe(style.height);
    expect(style.width).toBeGreaterThanOrEqual(390);
  }
});

test('the lights drift, slowly and back again, and stand still for someone who asked for less motion', async () => {
  const loop = jest.spyOn(Animated, 'loop');
  const timing = jest.spyOn(Animated, 'timing');
  const reduced = jest.spyOn(AccessibilityInfo, 'isReduceMotionEnabled').mockResolvedValue(true);
  await render(<Backdrop width={390} />);
  await act(async () => undefined);
  // Asked for less motion: nothing was set going.
  expect(loop).not.toHaveBeenCalled();
  await screen.unmount();

  reduced.mockResolvedValue(false);
  await render(<Backdrop width={390} />);
  await act(async () => undefined);
  expect(loop).toHaveBeenCalledTimes(1);
  // One way and back, on the phone's own thread, taking most of a minute.
  const moves = timing.mock.calls.map(([, config]) => config);
  expect(moves.map((config) => config.toValue)).toEqual([1, 0]);
  for (const config of moves) {
    expect(config.useNativeDriver).toBe(true);
    expect(config.duration).toBeGreaterThanOrEqual(20_000);
  }
});
