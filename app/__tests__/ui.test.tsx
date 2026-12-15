import { fireEvent, render, screen } from '@testing-library/react-native';
import { AccessibilityInfo, Animated, StyleSheet, Text } from 'react-native';

import { colors, CONTROL_HEIGHT, radius, space, type } from '../src/theme';
import { Button, Card, FadeIn, Problem, Waiting } from '../src/ui';

let said: jest.SpyInstance;
beforeEach(() => {
  said = jest.spyOn(AccessibilityInfo, 'announceForAccessibility');
  said.mockClear();
});
afterEach(() => jest.restoreAllMocks());

/** The styles an element ends up with, as one object. */
const look = (element: { props: { style?: unknown } }) => StyleSheet.flatten(element.props.style as never) as Record<string, unknown>;

test('a button that is off cannot be pressed and says so to a screen reader', async () => {
  const pressed = jest.fn();
  await render(<Button label="Start dreaming" onPress={pressed} disabled />);
  const button = screen.getByRole('button', { name: 'Start dreaming' });
  await fireEvent.press(button);
  expect(pressed).not.toHaveBeenCalled();
  expect(button).toBeDisabled();
  expect(button).not.toBeBusy();
});

test('a busy button cannot be pressed and says it is busy', async () => {
  const pressed = jest.fn();
  await render(<Button label="Start dreaming" onPress={pressed} busy />);
  const button = screen.getByRole('button', { name: 'Start dreaming' });
  await fireEvent.press(button);
  expect(pressed).not.toHaveBeenCalled();
  expect(button).toBeBusy();
  expect(button).toBeDisabled();
});

test('a button that is neither can be pressed', async () => {
  const pressed = jest.fn();
  await render(<Button label="Start dreaming" onPress={pressed} />);
  const button = screen.getByRole('button', { name: 'Start dreaming' });
  await fireEvent.press(button);
  expect(pressed).toHaveBeenCalledTimes(1);
  expect(button).toBeEnabled();
  expect(button).not.toBeBusy();
});

test('a button that is off goes grey, whatever its kind, and is not made see-through', async () => {
  await render(
    <>
      <Button label="Main" onPress={() => undefined} disabled />
      <Button label="Quiet" onPress={() => undefined} disabled kind="quiet" />
      <Button label="Danger" onPress={() => undefined} disabled kind="danger" />
    </>,
  );
  expect(look(screen.getByRole('button', { name: 'Main' }))).toMatchObject({ backgroundColor: colors.line });
  expect(look(screen.getByRole('button', { name: 'Quiet' }))).toMatchObject({ backgroundColor: 'transparent', borderColor: colors.line });
  expect(look(screen.getByRole('button', { name: 'Danger' }))).toMatchObject({ backgroundColor: 'transparent', borderColor: colors.line });
  for (const name of ['Main', 'Quiet', 'Danger']) {
    expect(look(screen.getByRole('button', { name })).opacity).toBeUndefined();
    expect(look(screen.getByText(name)).color).toBe(colors.dim);
  }
});

test('a button that can be used has its own colours, and the quiet one an outline that can be seen', async () => {
  await render(
    <>
      <Button label="Main" onPress={() => undefined} />
      <Button label="Quiet" onPress={() => undefined} kind="quiet" />
      <Button label="Danger" onPress={() => undefined} kind="danger" />
    </>,
  );
  expect(look(screen.getByRole('button', { name: 'Main' }))).toMatchObject({ backgroundColor: colors.accent, minHeight: CONTROL_HEIGHT });
  expect(look(screen.getByRole('button', { name: 'Quiet' })).borderColor).toBe(colors.dim);
  expect(look(screen.getByRole('button', { name: 'Danger' })).borderColor).toBe(colors.danger);
  expect(look(screen.getByText('Main')).color).toBe(colors.accentText);
  expect(look(screen.getByText('Quiet')).color).toBe(colors.text);
  expect(look(screen.getByText('Danger')).color).toBe(colors.danger);
  for (const name of ['Main', 'Quiet', 'Danger']) expect(look(screen.getByRole('button', { name })).opacity).toBeUndefined();
});

test('a busy button keeps its colours, and its spinner stands outside the row so the label does not move', async () => {
  await render(
    <>
      <Button label="Main" onPress={() => undefined} busy />
      {/* Off and busy at once is busy: the app turns every button off while one works. */}
      <Button label="Danger" onPress={() => undefined} busy disabled kind="danger" />
    </>,
  );
  const main = screen.getByRole('button', { name: 'Main' });
  expect(look(main)).toMatchObject({ backgroundColor: colors.accent, opacity: 0.7 });
  expect(look(screen.getByText('Main')).color).toBe(colors.accentText);
  const danger = screen.getByRole('button', { name: 'Danger' });
  expect(look(danger)).toMatchObject({ borderColor: colors.danger, opacity: 0.7 });
  expect(look(screen.getByText('Danger')).color).toBe(colors.danger);
  // The spinner is the button's first child, before the label.
  for (const button of [main, danger]) {
    const spinner = button.children[0];
    expect(typeof spinner === 'string' ? spinner : spinner.type).toBe('ActivityIndicator');
    expect(typeof spinner === 'string' ? {} : look(spinner)).toMatchObject({ position: 'absolute', left: space.m });
  }
});

test('a button under a finger dims enough to be seen', async () => {
  await render(<Button label="Quiet" onPress={() => undefined} kind="quiet" />);
  const button = screen.getByRole('button', { name: 'Quiet' });
  expect(look(button).opacity).toBeUndefined();
  // The touch as the phone hands it over: a finger down and not yet up.
  await fireEvent(button, 'responderGrant', {
    nativeEvent: { pageX: 0, pageY: 0, timestamp: 0 },
    persist: () => undefined,
    dispatchConfig: { registrationName: 'onResponderGrant' },
  });
  expect(look(screen.getByRole('button', { name: 'Quiet' })).opacity).toBe(0.6);
});

test('a button with nothing running has no spinner', async () => {
  await render(<Button label="Main" onPress={() => undefined} />);
  expect(screen.getByRole('button', { name: 'Main' }).children).toHaveLength(1);
});

test('a card keeps its parts a full step apart, and sizes come from the one scale', async () => {
  await render(
    <Card>
      <Text>Amazon</Text>
      <Button label="Connect Amazon" onPress={() => undefined} kind="quiet" />
      <Problem text="This site is paused." />
    </Card>,
  );
  expect(look(screen.getByText('Amazon').parent!)).toMatchObject({ gap: space.m, padding: space.m, borderRadius: radius.card });
  expect(look(screen.getByRole('button'))).toMatchObject({ minHeight: CONTROL_HEIGHT, borderRadius: radius.control });
  expect(look(screen.getByText('Connect Amazon'))).toMatchObject({ ...type.lead, fontWeight: '600' });
  expect(look(screen.getByRole('alert'))).toMatchObject({ ...type.body, color: colors.danger });
});

test('an error is said when it comes and again when its words change, and nothing is said without one', async () => {
  await render(<Problem text={null} />);
  expect(screen.queryByRole('alert')).toBeNull();
  expect(said).not.toHaveBeenCalled();

  await screen.rerender(<Problem text="No connection. Check the internet and try again." />);
  expect(screen.getByRole('alert')).toHaveTextContent('No connection. Check the internet and try again.');
  expect(said).toHaveBeenCalledTimes(1);
  expect(said).toHaveBeenLastCalledWith('No connection. Check the internet and try again.');

  // Drawn again with the same words, it is not said again.
  await screen.rerender(<Problem text="No connection. Check the internet and try again." />);
  expect(said).toHaveBeenCalledTimes(1);

  await screen.rerender(<Problem text="That did not work. Try again." />);
  expect(said).toHaveBeenCalledTimes(2);
  expect(said).toHaveBeenLastCalledWith('That did not work. Try again.');

  await screen.rerender(<Problem text={null} />);
  expect(screen.queryByRole('alert')).toBeNull();
  expect(said).toHaveBeenCalledTimes(2);
});

test('an error that is there from the start is said too', async () => {
  await render(<Problem text="That did not work. Try again." />);
  expect(said).toHaveBeenCalledTimes(1);
  expect(said).toHaveBeenCalledWith('That did not work. Try again.');
});

test('what fades in is on the screen from the start', async () => {
  await render(
    <FadeIn ms={250}>
      <Text>Your sites</Text>
    </FadeIn>,
  );
  expect(screen.getByText('Your sites')).toBeOnTheScreen();
});

test('a fade goes from nothing to full over the time given, once, and is stopped when it leaves the screen', async () => {
  const real = Animated.timing;
  const starts: jest.SpyInstance[] = [];
  const stops: jest.SpyInstance[] = [];
  const timing = jest.spyOn(Animated, 'timing').mockImplementation((...args: Parameters<typeof Animated.timing>) => {
    const made = real(...args);
    starts.push(jest.spyOn(made, 'start'));
    stops.push(jest.spyOn(made, 'stop'));
    return made;
  });
  await render(
    <FadeIn ms={600} style={{ gap: space.s }}>
      <Text>Dreaming</Text>
    </FadeIn>,
  );
  expect(timing).toHaveBeenCalledTimes(1);
  expect(timing.mock.calls[0][1]).toMatchObject({ toValue: 1, duration: 600, useNativeDriver: true });
  expect(starts[0]).toHaveBeenCalledTimes(1);
  expect(stops[0]).not.toHaveBeenCalled();
  // The style it was given is on the same view as the fade, which starts at nothing.
  const view = screen.getByText('Dreaming').parent!;
  expect(look(view)).toMatchObject({ gap: space.s, opacity: 0 });
  // Drawn again, it does not start over.
  await screen.rerender(
    <FadeIn ms={600} style={{ gap: space.s }}>
      <Text>Dreaming</Text>
    </FadeIn>,
  );
  expect(timing).toHaveBeenCalledTimes(1);
  await screen.unmount();
  expect(stops[0]).toHaveBeenCalledTimes(1);
});

test('a wait is a spinner with a name a screen reader can say', async () => {
  await render(<Waiting label="Loading" />);
  const spinner = screen.getByLabelText('Loading');
  expect(spinner.type).toBe('ActivityIndicator');
  expect(spinner.props.color).toBe(colors.dim);
  expect(look(spinner.parent!)).toMatchObject({ flex: 1, alignItems: 'center', justifyContent: 'center', padding: space.xl });
});
