import { act, fireEvent, render, screen } from '@testing-library/react-native';

import { SignIn } from '../src/screens/SignIn';

function setUp(replies: { send?: string | null; verify?: string | null } = {}) {
  const auth = {
    sendCode: jest.fn(async (_email: string) => replies.send ?? null),
    verify: jest.fn(async (_email: string, _code: string) => replies.verify ?? null),
  };
  return auth;
}

test('an email that is one gets a code sent, and the screen asks for the code', async () => {
  const auth = setUp();
  await render(<SignIn auth={auth} />);
  await fireEvent.changeText(screen.getByLabelText('Your email'), '  Sam@Example.com ');
  await fireEvent.press(screen.getByRole('button', { name: 'Send me a code' }));
  expect(auth.sendCode).toHaveBeenCalledWith('sam@example.com');
  expect(screen.getByText('The code we sent to sam@example.com')).toBeOnTheScreen();
  expect(screen.queryByLabelText('Your email')).toBeNull();
});

test('something that is no email is said so and nothing is sent', async () => {
  const auth = setUp();
  await render(<SignIn auth={auth} />);
  await fireEvent.changeText(screen.getByLabelText('Your email'), 'sam at example');
  await fireEvent.press(screen.getByRole('button', { name: 'Send me a code' }));
  expect(auth.sendCode).not.toHaveBeenCalled();
  expect(screen.getByRole('alert')).toHaveTextContent('That does not look like an email address.');
});

test('a code that could not be sent keeps the email screen and says why', async () => {
  const auth = setUp({ send: 'The code could not be sent. Try again.' });
  await render(<SignIn auth={auth} />);
  await fireEvent.changeText(screen.getByLabelText('Your email'), 'sam@example.com');
  await fireEvent.press(screen.getByRole('button', { name: 'Send me a code' }));
  expect(screen.getByRole('alert')).toHaveTextContent('The code could not be sent. Try again.');
  expect(screen.getByLabelText('Your email')).toBeOnTheScreen();
});

async function atTheCode(auth: ReturnType<typeof setUp>) {
  await render(<SignIn auth={auth} />);
  // Typed with a capital and spaces: the code has to go with the address it was sent to.
  await fireEvent.changeText(screen.getByLabelText('Your email'), ' Sam@Example.com ');
  await fireEvent.press(screen.getByRole('button', { name: 'Send me a code' }));
}

test('the code goes to the backend with the email it was sent to, spaces taken out', async () => {
  const auth = setUp();
  await atTheCode(auth);
  await fireEvent.changeText(screen.getByLabelText('The code from the email'), '123 456');
  await fireEvent.press(screen.getByRole('button', { name: 'Sign in' }));
  expect(auth.verify).toHaveBeenCalledWith('sam@example.com', '123456');
  expect(screen.queryByRole('alert')).toBeNull();
});

test('a wrong code is said in plain words', async () => {
  const auth = setUp({ verify: 'That code is not right, or it is too old. Ask for a new one.' });
  await atTheCode(auth);
  await fireEvent.changeText(screen.getByLabelText('The code from the email'), '000000');
  await fireEvent.press(screen.getByRole('button', { name: 'Sign in' }));
  expect(screen.getByRole('alert')).toHaveTextContent('That code is not right, or it is too old. Ask for a new one.');
});

test('something that is no code is not sent', async () => {
  const auth = setUp();
  await atTheCode(auth);
  await fireEvent.changeText(screen.getByLabelText('The code from the email'), '12ab');
  await fireEvent.press(screen.getByRole('button', { name: 'Sign in' }));
  expect(auth.verify).not.toHaveBeenCalled();
  expect(screen.getByRole('alert')).toHaveTextContent('The code is the number in the email we sent.');
});

test('another email starts over with nothing left of the first try', async () => {
  const auth = setUp({ verify: 'That code is not right, or it is too old. Ask for a new one.' });
  await atTheCode(auth);
  await fireEvent.changeText(screen.getByLabelText('The code from the email'), '000000');
  await fireEvent.press(screen.getByRole('button', { name: 'Sign in' }));
  await fireEvent.press(screen.getByRole('button', { name: 'Use another email' }));
  expect(screen.getByLabelText('Your email')).toBeOnTheScreen();
  expect(screen.queryByRole('alert')).toBeNull();
});

test('the send key of the keyboard pressed twice sends one code', async () => {
  const auth = setUp();
  let finish: () => void = () => undefined;
  auth.sendCode.mockImplementationOnce(() => new Promise<null>((resolve) => (finish = () => resolve(null))));
  await render(<SignIn auth={auth} />);
  await fireEvent.changeText(screen.getByLabelText('Your email'), 'sam@example.com');
  await fireEvent(screen.getByLabelText('Your email'), 'submitEditing');
  await fireEvent(screen.getByLabelText('Your email'), 'submitEditing');
  expect(auth.sendCode).toHaveBeenCalledTimes(1);
  await act(async () => finish());
  expect(screen.getByText('The code we sent to sam@example.com')).toBeOnTheScreen();
});

test('a new code goes to the address the first one went to', async () => {
  const auth = setUp();
  await atTheCode(auth);
  await fireEvent.press(screen.getByRole('button', { name: 'Send a new code' }));
  expect(auth.sendCode.mock.calls).toEqual([['sam@example.com'], ['sam@example.com']]);
  expect(screen.getByLabelText('The code from the email')).toBeOnTheScreen();
});

test('the done key of the keyboard pressed twice checks the code once', async () => {
  const auth = setUp();
  let finish: () => void = () => undefined;
  await atTheCode(auth);
  auth.verify.mockImplementationOnce(() => new Promise<null>((resolve) => (finish = () => resolve(null))));
  await fireEvent.changeText(screen.getByLabelText('The code from the email'), '123456');
  await fireEvent(screen.getByLabelText('The code from the email'), 'submitEditing');
  await fireEvent(screen.getByLabelText('The code from the email'), 'submitEditing');
  expect(auth.verify).toHaveBeenCalledTimes(1);
  await act(async () => finish());
});
