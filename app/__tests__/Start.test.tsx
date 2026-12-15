import { act, fireEvent, render, screen } from '@testing-library/react-native';

import { Start } from '../src/screens/Start';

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
  await render(<Start auth={auth} notice="Everything is deleted." />);
  expect(screen.getByText('Everything is deleted.')).toBeOnTheScreen();
  expect(auth.start).not.toHaveBeenCalled();
  await fireEvent.press(screen.getByRole('button', { name: 'Start again' }));
  expect(auth.start).toHaveBeenCalledTimes(1);
});

test('a start that failed after a notice keeps the notice and says why', async () => {
  const auth = setUp('Persona could not start. Try again.');
  await render(<Start auth={auth} notice="Everything is deleted." />);
  await fireEvent.press(screen.getByRole('button', { name: 'Start again' }));
  expect(screen.getByText('Everything is deleted.')).toBeOnTheScreen();
  expect(screen.getByRole('alert')).toHaveTextContent('Persona could not start. Try again.');
  expect(screen.getByRole('button', { name: 'Try again' })).toBeEnabled();
});

test('a second tap while a start runs does nothing', async () => {
  let finish: (reply: string | null) => void = () => undefined;
  const auth = { start: jest.fn(() => new Promise<string | null>((resolve) => (finish = resolve))) };
  await render(<Start auth={auth} notice="Everything is deleted." />);
  await fireEvent.press(screen.getByRole('button', { name: 'Start again' }));
  expect(screen.getByRole('button', { name: 'Start again' })).toBeDisabled();
  await fireEvent.press(screen.getByRole('button', { name: 'Start again' }));
  expect(auth.start).toHaveBeenCalledTimes(1);
  await act(async () => finish('Persona could not start. Try again.'));
  expect(screen.getByRole('button', { name: 'Try again' })).toBeEnabled();
});
