import { act, fireEvent, render, screen } from '@testing-library/react-native';

import { DoorError } from '../src/door';
import { Account } from '../src/screens/Account';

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
  expect(screen.getByText('Your account lives on this phone')).toBeOnTheScreen();
  expect(screen.getByText(/this account cannot be reached\s+again/)).toBeOnTheScreen();
  expect(screen.queryByRole('button', { name: 'Sign out' })).toBeNull();
  expect(screen.getAllByRole('button')).toHaveLength(1);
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

test('a delete the backend did not take as signed in deletes nothing here either', async () => {
  const { door, auth, deleted, ended } = setUp();
  door.deleteEverything.mockRejectedValueOnce(new DoorError('sign_in_first'));
  await render(<Account door={door} auth={auth} onDeleted={deleted} onSessionEnded={ended} />);
  await fireEvent.changeText(screen.getByLabelText('Type DELETE to confirm'), 'DELETE');
  await fireEvent.press(screen.getByRole('button', { name: 'Delete everything' }));
  expect(screen.getByRole('alert')).toHaveTextContent('We could not confirm your account. Try again.');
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
