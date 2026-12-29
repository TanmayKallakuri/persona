import { act, fireEvent, render, screen } from '@testing-library/react-native';

import { DoorError } from '../src/door';
import { Account } from '../src/screens/Account';
import { colors, CONTROL_HEIGHT, radius, space, type } from '../src/theme';

const ASK = 'Type DELETE to confirm';

/** Where an element comes on the screen, counted from the top. */
const place = (element: ReturnType<typeof screen.getByText>) => screen.container.queryAll(() => true).indexOf(element);

function setUp() {
  const order: string[] = [];
  const door = { deleteEverything: jest.fn(async () => void order.push('deleted')) };
  const auth = { signOut: jest.fn(async () => void order.push('signed out')) };
  const deleted = jest.fn(() => void order.push('told'));
  const ended = jest.fn();
  return { door, auth, deleted, ended, order };
}

test('the screen says where the account lives, and there is no signing out of it', async () => {
  const { door, auth, deleted, ended } = setUp();
  await render(<Account door={door} auth={auth} onDeleted={deleted} onSessionEnded={ended} />);
  expect(screen.getByText('Only this phone can open your account')).toBeOnTheScreen();
  expect(
    screen.getByText(
      'Persona has no sign-up and no password. What it learns is stored online, and only this phone can open it. ' +
        'If you delete the app or change phones, you cannot get this account back, so use Delete everything first.',
    ),
  ).toBeOnTheScreen();
  expect(screen.queryByRole('button', { name: 'Sign out' })).toBeNull();
  expect(screen.getAllByRole('button')).toHaveLength(1);
});

test('the delete card says what is deleted now and what is removed later', async () => {
  const { door, auth, deleted, ended } = setUp();
  await render(<Account door={door} auth={auth} onDeleted={deleted} onSessionEnded={ended} />);
  expect(
    screen.getByText(
      'This deletes your account and everything Persona learned about you, and the logins you imported from this phone. ' +
        'The sign-ins it keeps for your sites are removed later. It cannot be undone.',
    ),
  ).toBeOnTheScreen();
});

test('what to type is said in a line that stays, before and after typing', async () => {
  const { door, auth, deleted, ended } = setUp();
  await render(<Account door={door} auth={auth} onDeleted={deleted} onSessionEnded={ended} />);
  expect(screen.getByText(ASK)).toBeOnTheScreen();
  expect(screen.getByText(ASK)).toHaveStyle({ ...type.body, color: colors.dim });
  // Read once: the line is for the eye and the field carries the words for a screen reader.
  expect(screen.getByText(ASK)).toHaveProp('accessible', false);
  const field = screen.getByLabelText(ASK);
  expect(field).toHaveProp('placeholder', 'DELETE');
  // The line is above the field, and the field above the button.
  expect(place(screen.getByText(ASK))).toBeLessThan(place(field));
  expect(place(field)).toBeLessThan(place(screen.getByRole('button', { name: 'Delete everything' })));
  for (const typed of ['D', 'DELETE']) {
    await fireEvent.changeText(field, typed);
    expect(screen.getByText(ASK)).toBeOnTheScreen();
    expect(screen.getByLabelText(ASK)).toHaveDisplayValue(typed);
  }
});

test('the screen and both cards have a heading, and the sizes come from the scale', async () => {
  const { door, auth, deleted, ended } = setUp();
  await render(<Account door={door} auth={auth} onDeleted={deleted} onSessionEnded={ended} />);
  expect(screen.getByRole('header', { name: 'Account' })).toHaveStyle({ ...type.title, fontWeight: '700' });
  const titles = ['Only this phone can open your account', 'Delete everything'].map((name) => screen.getByRole('header', { name }));
  expect(screen.getAllByRole('header')).toHaveLength(3);
  for (const title of titles) {
    expect(title).toHaveStyle({ ...type.lead, fontWeight: '600' });
    // A title and its text sit close together, in a block of their own.
    expect(title.parent).toHaveStyle({ gap: space.xs });
    expect(title.parent?.children).toHaveLength(2);
    expect(title.parent?.children[1]).toHaveStyle({ ...type.body, color: colors.dim });
  }
  expect(screen.getByLabelText(ASK)).toHaveStyle({
    minHeight: CONTROL_HEIGHT, borderRadius: radius.control, backgroundColor: colors.fill,
  });
});

test('delete everything is off until the word is typed', async () => {
  const { door, auth, deleted, ended } = setUp();
  await render(<Account door={door} auth={auth} onDeleted={deleted} onSessionEnded={ended} />);
  const button = screen.getByRole('button', { name: 'Delete everything' });
  expect(button).toBeDisabled();
  for (const typed of ['delete', 'DELET', 'DELETE everything']) {
    await fireEvent.changeText(screen.getByLabelText('Type DELETE to confirm'), typed);
    expect(button).toBeDisabled();
    await fireEvent.press(button);
  }
  expect(door.deleteEverything).not.toHaveBeenCalled();
});

test('with the word typed everything is deleted, the app is told, then the phone signs out', async () => {
  const { door, auth, deleted, ended, order } = setUp();
  await render(<Account door={door} auth={auth} onDeleted={deleted} onSessionEnded={ended} />);
  await fireEvent.changeText(screen.getByLabelText('Type DELETE to confirm'), 'DELETE');
  await fireEvent.press(screen.getByRole('button', { name: 'Delete everything' }));
  expect(order).toEqual(['deleted', 'told', 'signed out']);
});

test('a delete that failed says so and keeps the account on the phone', async () => {
  const { door, auth, deleted, ended } = setUp();
  door.deleteEverything.mockRejectedValueOnce(new DoorError('offline'));
  await render(<Account door={door} auth={auth} onDeleted={deleted} onSessionEnded={ended} />);
  await fireEvent.changeText(screen.getByLabelText('Type DELETE to confirm'), 'DELETE');
  await fireEvent.press(screen.getByRole('button', { name: 'Delete everything' }));
  expect(screen.getByRole('alert')).toHaveTextContent('No connection. Check the internet and try again.');
  expect(auth.signOut).not.toHaveBeenCalled();
  expect(deleted).not.toHaveBeenCalled();
});

test('a delete that failed says so below the button, and the button can be pressed again', async () => {
  const { door, auth, deleted, ended, order } = setUp();
  door.deleteEverything.mockRejectedValueOnce(new DoorError('offline'));
  await render(<Account door={door} auth={auth} onDeleted={deleted} onSessionEnded={ended} />);
  await fireEvent.changeText(screen.getByLabelText(ASK), 'DELETE');
  const button = screen.getByRole('button', { name: 'Delete everything' });
  const before = place(button);
  await fireEvent.press(button);
  // The error comes in under the button, and nothing new above it: the button stays
  // where the finger is.
  expect(place(screen.getByRole('alert'))).toBeGreaterThan(place(button));
  expect(place(button)).toBe(before);
  expect(screen.getByRole('button', { name: 'Delete everything' })).toBe(button);
  expect(screen.getByRole('button', { name: 'Delete everything' })).toBeEnabled();
  expect(screen.getByRole('button', { name: 'Delete everything' })).not.toBeBusy();
  await fireEvent.press(screen.getByRole('button', { name: 'Delete everything' }));
  expect(door.deleteEverything).toHaveBeenCalledTimes(2);
  expect(screen.queryByRole('alert')).toBeNull();
  expect(order).toEqual(['deleted', 'told', 'signed out']);
});

test('a delete the backend did not take as signed in deletes nothing here either', async () => {
  const { door, auth, deleted, ended } = setUp();
  door.deleteEverything.mockRejectedValueOnce(new DoorError('sign_in_first'));
  await render(<Account door={door} auth={auth} onDeleted={deleted} onSessionEnded={ended} />);
  await fireEvent.changeText(screen.getByLabelText('Type DELETE to confirm'), 'DELETE');
  await fireEvent.press(screen.getByRole('button', { name: 'Delete everything' }));
  expect(screen.getByRole('alert')).toHaveTextContent('Persona could not confirm your account. Try again.');
  // The app is asked to look at the session. The stored session is not thrown away here.
  expect(ended).toHaveBeenCalledTimes(1);
  expect(auth.signOut).not.toHaveBeenCalled();
  expect(deleted).not.toHaveBeenCalled();
});

test('a second tap while the delete runs does nothing', async () => {
  const { door, auth, deleted, ended } = setUp();
  let finish: () => void = () => undefined;
  door.deleteEverything.mockImplementationOnce(() => new Promise<undefined>((resolve) => (finish = () => resolve(undefined))));
  await render(<Account door={door} auth={auth} onDeleted={deleted} onSessionEnded={ended} />);
  await fireEvent.changeText(screen.getByLabelText('Type DELETE to confirm'), 'DELETE');
  await fireEvent.press(screen.getByRole('button', { name: 'Delete everything' }));
  await fireEvent.press(screen.getByRole('button', { name: 'Delete everything' }));
  expect(door.deleteEverything).toHaveBeenCalledTimes(1);
  expect(auth.signOut).not.toHaveBeenCalled();
  await act(async () => finish());
  expect(auth.signOut).toHaveBeenCalledTimes(1);
  expect(deleted).toHaveBeenCalledTimes(1);
});
