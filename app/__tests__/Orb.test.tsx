import { act, render, screen } from '@testing-library/react-native';
import { AccessibilityInfo, Animated } from 'react-native';

import { Orb, wavyPath } from '../src/Orb';

/** How far each point of an outline is from the middle. */
function radii(d: string): number[] {
  return [...d.matchAll(/[ML](-?[\d.]+) (-?[\d.]+)/g)].map(([, x, y]) => Math.hypot(Number(x), Number(y)));
}

afterEach(() => jest.restoreAllMocks());

test('a wavy outline is one closed line that waves and stays near its circle', () => {
  const d = wavyPath(80, 5, 0.07);
  expect(d.startsWith('M')).toBe(true);
  expect(d.endsWith('Z')).toBe(true);
  expect(d.match(/M/g)).toHaveLength(1);
  const all = radii(d);
  expect(all).toHaveLength(144);
  // The two waves together move the radius by at most one and a half times the depth.
  expect(Math.min(...all)).toBeGreaterThanOrEqual(80 * (1 - 0.105) - 0.01);
  expect(Math.max(...all)).toBeLessThanOrEqual(80 * (1 + 0.105) + 0.01);
  expect(Math.max(...all) - Math.min(...all)).toBeGreaterThan(80 * 0.07);
  expect(wavyPath(80, 7, 0.07)).not.toBe(d);
});

/** Watches the loops the light makes: which were started and which were stopped. */
function watchLoops() {
  const real = Animated.loop;
  const starts: jest.SpyInstance[] = [];
  const stops: jest.SpyInstance[] = [];
  const loop = jest.spyOn(Animated, 'loop').mockImplementation((...args: Parameters<typeof Animated.loop>) => {
    const made = real(...args);
    starts.push(jest.spyOn(made, 'start'));
    stops.push(jest.spyOn(made, 'stop'));
    return made;
  });
  const calls = (spies: jest.SpyInstance[]) => spies.map((spy) => spy.mock.calls.length);
  return { loop, started: () => calls(starts), stopped: () => calls(stops) };
}

test('the light turns and breathes until it leaves the screen, and a screen reader is not told about it', async () => {
  const loops = watchLoops();
  await render(<Orb />);
  expect(loops.started()).toEqual([1, 1]);
  expect(loops.stopped()).toEqual([0, 0]);
  const orb = screen.getByTestId('orb', { includeHiddenElements: true });
  expect(orb.props.accessibilityElementsHidden).toBe(true);
  expect(orb.props.importantForAccessibility).toBe('no-hide-descendants');
  await screen.unmount();
  expect(loops.stopped()).toEqual([1, 1]);
});

test('the light stops when less motion is asked for while it moves, and stops listening when it leaves', async () => {
  let tell: (reduced: boolean) => void = () => undefined;
  const remove = jest.fn();
  jest.spyOn(AccessibilityInfo, 'addEventListener').mockImplementation(((event: string, listener: (reduced: boolean) => void) => {
    if (event === 'reduceMotionChanged') tell = listener;
    return { remove };
  }) as never);
  const loops = watchLoops();
  await render(<Orb />);
  expect(loops.started()).toEqual([1, 1]);
  await act(async () => tell(true));
  expect(loops.stopped()).toEqual([1, 1]);
  expect(loops.loop).toHaveBeenCalledTimes(2);
  // Motion allowed again: the light moves again.
  await act(async () => tell(false));
  expect(loops.started()).toEqual([1, 1, 1, 1]);
  expect(remove).not.toHaveBeenCalled();
  await screen.unmount();
  expect(remove).toHaveBeenCalledTimes(1);
});

test('the light stands still for someone who asked their phone for less motion', async () => {
  jest.spyOn(AccessibilityInfo, 'isReduceMotionEnabled').mockResolvedValue(true);
  const loop = jest.spyOn(Animated, 'loop');
  await render(<Orb />);
  expect(screen.getByTestId('orb', { includeHiddenElements: true })).toBeOnTheScreen();
  expect(loop).not.toHaveBeenCalled();
});

test('a phone that cannot say whether less motion was asked for still gets the moving light', async () => {
  jest.spyOn(AccessibilityInfo, 'isReduceMotionEnabled').mockRejectedValue(new Error('made-up failure'));
  const loop = jest.spyOn(Animated, 'loop');
  await render(<Orb />);
  expect(loop).toHaveBeenCalledTimes(2);
  await screen.unmount();
});
