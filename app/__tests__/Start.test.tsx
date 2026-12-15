import { act, fireEvent, render, screen } from '@testing-library/react-native';
import { StyleSheet } from 'react-native';

import { Start } from '../src/screens/Start';
import { colors, space, type } from '../src/theme';

const DELETED = 'Your account is deleted.';

type Element = ReturnType<typeof screen.getByText>;

/** The first thing round an element for which `fits` holds, if there is one. */
function around(element: Element, fits: (at: Element) => boolean): Element | null {
  for (let at = element.parent; at; at = at.parent) if (fits(at)) return at;
  return null;
}

/** The block that holds the spinner, or the error and its button. It is one error line,
 * the gap and a button tall: 21 + 16 + 50. */
const block = (element: Element) => around(element, (at) => StyleSheet.flatten(at.props.style)?.minHeight === 87);

const setUp = (...replies: (string | null)[]) => {
  const start = jest.fn(async (): Promise<string | null> => null);
  for (const reply of replies) start.mockResolvedValueOnce(reply);
  return { start };
};

test('with no notice the account is started at once, with nothing to fill in or tap', async () => {
  const auth = setUp();
  await render(<Start auth={auth} notice={null} />);
  expect(auth.start).toHaveBeenCalledTimes(1);
  expect(screen.getByText('Persona')).toBeOnTheScreen();
  expect(screen.getByLabelText('Starting')).toBeOnTheScreen();
  expect(screen.queryByRole('button')).toBeNull();
  expect(screen.queryByRole('alert')).toBeNull();
});

test('a start that failed says why and can be tried again', async () => {
  const auth = setUp('No connection. Check the internet and try again.');
  await render(<Start auth={auth} notice={null} />);
  expect(screen.getByRole('alert')).toHaveTextContent('No connection. Check the internet and try again.');
  await fireEvent.press(screen.getByRole('button', { name: 'Try again' }));
  expect(auth.start).toHaveBeenCalledTimes(2);
  expect(screen.queryByRole('alert')).toBeNull();
});

test('with a notice nothing is started until the user taps', async () => {
  const auth = setUp();
  await render(<Start auth={auth} notice={DELETED} />);
  expect(screen.getByText(DELETED)).toBeOnTheScreen();
  expect(auth.start).not.toHaveBeenCalled();
  await fireEvent.press(screen.getByRole('button', { name: 'Start a new account' }));
  expect(auth.start).toHaveBeenCalledTimes(1);
});

test('under a notice the one button says what it does: it starts a new account', async () => {
  const auth = setUp();
  await render(<Start auth={auth} notice={DELETED} />);
  expect(screen.getAllByRole('button')).toHaveLength(1);
  expect(screen.getByRole('button')).toHaveTextContent('Start a new account');
  expect(screen.queryByRole('button', { name: 'Start again' })).toBeNull();
  expect(screen.queryByLabelText('Starting')).toBeNull();
});

test('the name is the heading, and the name, the lede and the notice take their sizes from the scale', async () => {
  const auth = setUp();
  await render(<Start auth={auth} notice={DELETED} />);
  expect(screen.getByRole('header', { name: 'Persona' })).toHaveStyle({ ...type.title, fontWeight: '700' });
  expect(screen.getByText('It learns how you do things, so it can do them for you.')).toHaveStyle(type.lead);
  expect(screen.getByText(DELETED)).toHaveStyle({ ...type.lead, color: colors.text });
});

test('the spinner stands on the left edge of the text, and an error with its button takes no more room', async () => {
  const auth = { start: jest.fn(() => new Promise<string | null>(() => undefined)) };
  await render(<Start auth={auth} notice={null} />);
  const spinner = screen.getByLabelText('Starting');
  expect(spinner).toHaveStyle({ alignSelf: 'flex-start' });
  expect(block(spinner)).toHaveStyle({ minHeight: 87, gap: space.m });
});

test('the block keeps its height when the spinner gives way to an error and a button', async () => {
  const auth = setUp('Persona could not start. Try again.');
  await render(<Start auth={auth} notice={null} />);
  expect(block(screen.getByRole('alert'))).not.toBeNull();
  expect(block(screen.getByRole('button', { name: 'Try again' }))).toBe(block(screen.getByRole('alert')));
});

test('the screen scrolls, so large text cannot push the button off it', async () => {
  const auth = setUp();
  await render(<Start auth={auth} notice={DELETED} />);
  const view = around(screen.getByRole('button', { name: 'Start a new account' }), (at) => at.type === 'RCTScrollView');
  expect(view).not.toBeNull();
  expect(around(screen.getByRole('header', { name: 'Persona' }), (at) => at.type === 'RCTScrollView')).toBe(view);
  expect(StyleSheet.flatten(view?.props.contentContainerStyle)).toEqual({
    flexGrow: 1, justifyContent: 'center', padding: space.l, gap: space.xl,
  });
});

test('a start that failed after a notice keeps the notice and says why', async () => {
  const auth = setUp('Persona could not start. Try again.');
  await render(<Start auth={auth} notice={DELETED} />);
  await fireEvent.press(screen.getByRole('button', { name: 'Start a new account' }));
  expect(screen.getByText(DELETED)).toBeOnTheScreen();
  expect(screen.getByRole('alert')).toHaveTextContent('Persona could not start. Try again.');
  expect(screen.getByRole('button', { name: 'Try again' })).toBeEnabled();
});

test('a second tap while a start runs does nothing', async () => {
  let finish: (reply: string | null) => void = () => undefined;
  const auth = { start: jest.fn(() => new Promise<string | null>((resolve) => (finish = resolve))) };
  await render(<Start auth={auth} notice={DELETED} />);
  await fireEvent.press(screen.getByRole('button', { name: 'Start a new account' }));
  expect(screen.getByRole('button', { name: 'Start a new account' })).toBeDisabled();
  await fireEvent.press(screen.getByRole('button', { name: 'Start a new account' }));
  expect(auth.start).toHaveBeenCalledTimes(1);
  await act(async () => finish('Persona could not start. Try again.'));
  expect(screen.getByRole('button', { name: 'Try again' })).toBeEnabled();
});
