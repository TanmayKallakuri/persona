import { act, fireEvent, render, screen } from '@testing-library/react-native';

import { DoorError } from '../src/door';
import { Account } from '../src/screens/Account';

function setUp() {
  const order: string[] = [];
  const door = { deleteEverything: jest.fn(async () => void order.push('deleted')) };
  const auth = { signOut: jest.fn(async () => void order.push('signed out')) };
  const gone = jest.fn(() => void order.push('gone'));
  const ended = jest.fn();
  return { door, auth, gone, ended, order };
}

test('the email is shown and signing out leaves', async () => {
  const { door, auth, gone, ended, order } = setUp();
  await render(<Account email="sam@example.com" door={door} auth={auth} onGone={gone} onSessionEnded={ended} />);
  expect(screen.getByText('sam@example.com')).toBeOnTheScreen();
  await fireEvent.press(screen.getByRole('button', { name: 'Sign out' }));
  expect(order).toEqual(['signed out', 'gone']);
  expect(door.deleteEverything).not.toHaveBeenCalled();
});

test('delete everything is off until the word is typed', async () => {
  const { door, auth, gone, ended } = setUp();
  await render(<Account email="sam@example.com" door={door} auth={auth} onGone={gone} onSessionEnded={ended} />);
  const button = screen.getByRole('button', { name: 'Delete everything' });
  expect(button).toBeDisabled();
  for (const typed of ['delete', 'DELET', 'DELETE everything']) {
    await fireEvent.changeText(screen.getByLabelText('Type DELETE to confirm'), typed);
    expect(button).toBeDisabled();
    await fireEvent.press(button);
  }
  expect(door.deleteEverything).not.toHaveBeenCalled();
});

test('with the word typed everything is deleted, then the phone signs out', async () => {
  const { door, auth, gone, ended, order } = setUp();
  await render(<Account email="sam@example.com" door={door} auth={auth} onGone={gone} onSessionEnded={ended} />);
  await fireEvent.changeText(screen.getByLabelText('Type DELETE to confirm'), 'DELETE');
  await fireEvent.press(screen.getByRole('button', { name: 'Delete everything' }));
  expect(order).toEqual(['deleted', 'signed out', 'gone']);
});

test('a delete that failed says so and keeps the user signed in', async () => {
  const { door, auth, gone, ended } = setUp();
  door.deleteEverything.mockRejectedValueOnce(new DoorError('offline'));
  await render(<Account email="sam@example.com" door={door} auth={auth} onGone={gone} onSessionEnded={ended} />);
  await fireEvent.changeText(screen.getByLabelText('Type DELETE to confirm'), 'DELETE');
  await fireEvent.press(screen.getByRole('button', { name: 'Delete everything' }));
  expect(screen.getByRole('alert')).toHaveTextContent('No connection. Check the internet and try again.');
  expect(auth.signOut).not.toHaveBeenCalled();
  expect(gone).not.toHaveBeenCalled();
});

test('a delete the backend did not take as signed in deletes nothing here either', async () => {
  const { door, auth, gone, ended } = setUp();
  door.deleteEverything.mockRejectedValueOnce(new DoorError('sign_in_first'));
  await render(<Account email={null} door={door} auth={auth} onGone={gone} onSessionEnded={ended} />);
  await fireEvent.changeText(screen.getByLabelText('Type DELETE to confirm'), 'DELETE');
  await fireEvent.press(screen.getByRole('button', { name: 'Delete everything' }));
  expect(screen.getByRole('alert')).toHaveTextContent('We could not confirm your sign-in. Try again.');
  // The app is asked to look at the session. The stored session is not thrown away here.
  expect(ended).toHaveBeenCalledTimes(1);
  expect(auth.signOut).not.toHaveBeenCalled();
  expect(gone).not.toHaveBeenCalled();
});

test('a second tap while the delete runs does nothing', async () => {
  const { door, auth, gone, ended } = setUp();
  let finish: () => void = () => undefined;
  door.deleteEverything.mockImplementationOnce(() => new Promise<undefined>((resolve) => (finish = () => resolve(undefined))));
  await render(<Account email="sam@example.com" door={door} auth={auth} onGone={gone} onSessionEnded={ended} />);
  await fireEvent.changeText(screen.getByLabelText('Type DELETE to confirm'), 'DELETE');
  await fireEvent.press(screen.getByRole('button', { name: 'Delete everything' }));
  await fireEvent.press(screen.getByRole('button', { name: 'Delete everything' }));
  await fireEvent.press(screen.getByRole('button', { name: 'Sign out' }));
  expect(door.deleteEverything).toHaveBeenCalledTimes(1);
  expect(auth.signOut).not.toHaveBeenCalled();
  await act(async () => finish());
  expect(auth.signOut).toHaveBeenCalledTimes(1);
  expect(gone).toHaveBeenCalledTimes(1);
});
