import { fireEvent, render, screen } from '@testing-library/react-native';
import { AccessibilityInfo, Animated, StyleSheet, Text } from 'react-native';

import { colors, CONTROL_HEIGHT, radius, space, type } from '../src/theme';
import { Button, Card, FadeIn, Glass, Group, Problem, Row, Waiting } from '../src/ui';

let said: jest.SpyInstance;
beforeEach(() => {
  said = jest.spyOn(AccessibilityInfo, 'announceForAccessibility');
  said.mockClear();
});
afterEach(() => jest.restoreAllMocks());

type Drawn = ReturnType<typeof screen.getByText>;
/** Everything that is drawn, from the top down, found from any one thing on the screen. */
const drawn = (from: Drawn): Drawn[] => {
  let top = from;
  while (top.parent) top = top.parent;
  const under = (at: Drawn): Drawn[] => [at, ...at.children.flatMap((part) => (typeof part === 'string' ? [] : under(part)))];
  return under(top);
};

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

/** The glass a button is made of: what the pressed part sits in. */
const glassOf = (button: Drawn) => button.parent!;

test('a button that is off loses its colour, whatever its kind, and is not made see-through', async () => {
  await render(
    <>
      <Button label="Main" onPress={() => undefined} disabled />
      <Button label="Quiet" onPress={() => undefined} disabled kind="quiet" />
      <Button label="Danger" onPress={() => undefined} disabled kind="danger" />
    </>,
  );
  for (const name of ['Main', 'Quiet', 'Danger']) {
    const button = screen.getByRole('button', { name });
    // Still glass, with no tint: glass that comes and goes is drawn worse each time.
    expect(glassOf(button).props.tintColor).toBeUndefined();
    expect(look(button).opacity).toBeUndefined();
    expect(look(screen.getByText(name)).color).toBe(colors.dim);
  }
});

test('every button is a capsule of glass, and only the main one is tinted', async () => {
  await render(
    <>
      <Button label="Main" onPress={() => undefined} />
      <Button label="Quiet" onPress={() => undefined} kind="quiet" />
      <Button label="Danger" onPress={() => undefined} kind="danger" />
    </>,
  );
  expect(glassOf(screen.getByRole('button', { name: 'Main' })).props.tintColor).toBe(colors.accent);
  // Deleting is never the tinted button.
  expect(glassOf(screen.getByRole('button', { name: 'Quiet' })).props.tintColor).toBeUndefined();
  expect(glassOf(screen.getByRole('button', { name: 'Danger' })).props.tintColor).toBeUndefined();
  // On glass the words are white. Only deleting says so in red.
  expect(look(screen.getByText('Main')).color).toBe(colors.text);
  expect(look(screen.getByText('Quiet')).color).toBe(colors.text);
  expect(look(screen.getByText('Danger')).color).toBe(colors.danger);
  for (const name of ['Main', 'Quiet', 'Danger']) {
    const button = screen.getByRole('button', { name });
    expect(look(button).opacity).toBeUndefined();
    // The glass has the shape: a capsule, its corners half its height. It answers a touch.
    expect(look(glassOf(button))).toMatchObject({ minHeight: CONTROL_HEIGHT, borderRadius: CONTROL_HEIGHT / 2 });
    expect(glassOf(button).props.isInteractive).toBe(true);
    // What is pressed is as tall as the glass and does not grow to fill: left to, it
    // stretched the glass down the screen.
    expect(look(button)).toMatchObject({ minHeight: CONTROL_HEIGHT });
    expect(look(button).flex).toBeUndefined();
  }
});

test('a small button shows fewer words, says them all to a screen reader, and can still be hit', async () => {
  const pressed = jest.fn();
  await render(<Button label="Connect Google" brief="Connect" onPress={pressed} kind="quiet" small />);
  const button = screen.getByRole('button', { name: 'Connect Google' });
  expect(screen.getByText('Connect')).toBeOnTheScreen();
  expect(screen.queryByText('Connect Google')).toBeNull();
  expect(look(glassOf(button))).toMatchObject({ minHeight: 34, borderRadius: 17, alignSelf: 'center' });
  expect(look(button)).toMatchObject({ minHeight: 34 });
  // 34 high and 6 more each way: Apple's 44.
  expect(button).toHaveProp('hitSlop', 6);
  await fireEvent.press(button);
  expect(pressed).toHaveBeenCalledTimes(1);
});

test('a small busy button shows the spinner in place of its words, and keeps its width', async () => {
  await render(<Button label="Connect Google" brief="Connect" onPress={() => undefined} kind="quiet" small busy />);
  const button = screen.getByRole('button', { name: 'Connect Google' });
  expect(button).toBeBusy();
  // The words are still there, unseen, so the button does not shrink.
  expect(look(screen.getByText('Connect')).opacity).toBe(0);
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
  expect(look(main)).toMatchObject({ opacity: 0.7 });
  expect(glassOf(main).props.tintColor).toBe(colors.accent);
  expect(look(screen.getByText('Main')).color).toBe(colors.accentText);
  const danger = screen.getByRole('button', { name: 'Danger' });
  expect(look(danger)).toMatchObject({ opacity: 0.7 });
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
  expect(look(glassOf(screen.getByRole('button')))).toMatchObject({ minHeight: CONTROL_HEIGHT, borderRadius: radius.control });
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

test('a row says its two lines as one, and good news is a green tick with the words beside it', async () => {
  await render(
    <Group>
      <Row icon="envelope.fill" tile="#0a84ff" title="Google" detail="Connected as ada@example.com." good />
      <Row icon="bag.fill" tile="#ff9f0a" title="Amazon" detail="Not connected">
        <Button label="Connect Amazon" brief="Connect" onPress={() => undefined} kind="quiet" small />
      </Row>
    </Group>,
  );
  const google = screen.getByText('Google');
  expect(google).toHaveProp('accessibilityLabel', 'Google. Connected as ada@example.com.');
  expect(look(google)).toMatchObject({ ...type.lead, color: colors.text });
  // The words under it stay in the quiet colour: the tick carries the good news.
  const detail = screen.getByText('Connected as ada@example.com.');
  expect(look(detail)).toMatchObject({ ...type.small, color: colors.dim });
  expect(detail).toHaveProp('accessible', false);
  const ticks = drawn(google).filter((node) => node.props.name === 'checkmark.circle.fill' && node.props.tintColor === colors.good);
  expect(ticks.length).toBeGreaterThan(0);
  expect(ticks.every((tick) => tick.props.accessibilityElementsHidden === true)).toBe(true);
  // The row with something to ask for has its button, and no tick.
  expect(screen.getByRole('button', { name: 'Connect Amazon' })).toBeEnabled();
  expect(screen.getByText('Amazon')).toHaveProp('accessibilityLabel', 'Amazon. Not connected');
});

test('the rows of a group share one rounded box, with a hairline between two and none above the first', async () => {
  await render(
    <Group>
      <Row icon="envelope.fill" tile="#0a84ff" title="Google" detail="Not connected" />
      <Row icon="building.columns.fill" tile="#30d158" title="Bank" detail="Not connected" />
      <Row icon="bag.fill" tile="#ff9f0a" title="Amazon" detail="Not connected" />
    </Group>,
  );
  const lines = drawn(screen.getByText('Bank')).filter(
    (node) => look(node)?.height === StyleSheet.hairlineWidth && look(node)?.backgroundColor === colors.line,
  );
  expect(lines).toHaveLength(2);
  // Each starts where the words start, past the tile.
  for (const line of lines) expect(look(line).marginLeft).toBe(space.m + 30 + space.m);
});

test('the glass holds what is put in it, and is a plain surface for someone who asked for less transparency', async () => {
  const asked = jest.spyOn(AccessibilityInfo, 'isReduceTransparencyEnabled').mockResolvedValue(false);
  await render(
    <Glass style={{ height: 64 }}>
      <Text>Home</Text>
    </Glass>,
  );
  expect(screen.getByText('Home')).toBeOnTheScreen();
  expect(look(screen.getByText('Home').parent!).backgroundColor).toBeUndefined();
  await screen.unmount();

  asked.mockResolvedValue(true);
  await render(
    <Glass style={{ height: 64 }}>
      <Text>Home</Text>
    </Glass>,
  );
  await screen.findByText('Home');
  expect(look(screen.getByText('Home').parent!)).toMatchObject({ backgroundColor: colors.solid, height: 64 });
  await screen.unmount();

  // The tinted glass of the main button becomes its plain colour.
  await render(
    <Glass tint={colors.accent} style={{ height: 50 }}>
      <Text>Start dreaming</Text>
    </Glass>,
  );
  await screen.findByText('Start dreaming');
  expect(look(screen.getByText('Start dreaming').parent!)).toMatchObject({ backgroundColor: colors.accent, height: 50 });
});
