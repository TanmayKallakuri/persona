import { act, fireEvent, render, screen } from '@testing-library/react-native';

import { DoorError, type Door, type State } from '../src/door';
import { Home } from '../src/screens/Home';

jest.mock('../src/Pulse', () => ({ Pulse: () => null }));
jest.mock('../src/Orb', () => ({
  Orb: () => {
    const { View } = jest.requireActual('react-native');
    return <View testID="orb" />;
  },
}));

const RESTING: State = {
  sites: [
    { site: 'amazon', status: 'signed_in', paused: false },
    { site: 'ebay', status: 'not_connected', paused: false },
    { site: 'walmart', status: 'new', paused: false },
    { site: 'fandango', status: 'signed_in', paused: true },
  ],
  dream: null,
};
const DREAMING: State = {
  ...RESTING,
  dream: { status: 'open', startedAt: null, finishedAt: null, sites: 1, sitesRead: 0 },
};

function setUp(first: State | DoorError = RESTING) {
  const door: jest.Mocked<Door> = {
    state: jest.fn(async () => {
      if (first instanceof DoorError) throw first;
      return first;
    }),
    connect: jest.fn(async (_site: string) => undefined),
    startDream: jest.fn(async () => DREAMING),
    deleteEverything: jest.fn(async () => undefined),
  };
  const ended = jest.fn();
  return { door, ended };
}

afterEach(() => jest.useRealTimers());

test('the sites are shown with what each needs', async () => {
  const { door, ended } = setUp();
  await render(<Home door={door} onSessionEnded={ended} />);
  expect(screen.getByText('Amazon')).toBeOnTheScreen();
  expect(screen.getByText('Signed in')).toBeOnTheScreen();
  expect(screen.getByText('Not connected')).toBeOnTheScreen();
  expect(screen.getByText('Connected. Waiting for your sign-in.')).toBeOnTheScreen();
  expect(screen.getByText('Paused. Something went wrong on this site, so we stopped.')).toBeOnTheScreen();
  // Only the site that is not connected has a connect button.
  expect(screen.getAllByRole('button', { name: /^Connect / })).toHaveLength(1);
  expect(screen.getByText('No dream yet')).toBeOnTheScreen();
  expect(door.state).toHaveBeenCalledTimes(1);
});

test('connecting a site calls the door and reads the state again', async () => {
  const { door, ended } = setUp();
  await render(<Home door={door} onSessionEnded={ended} />);
  await fireEvent.press(screen.getByRole('button', { name: 'Connect eBay' }));
  expect(door.connect).toHaveBeenCalledWith('ebay');
  expect(door.state).toHaveBeenCalledTimes(2);
});

test('starting a dream shows it running and takes the start button away', async () => {
  const { door, ended } = setUp();
  await render(<Home door={door} onSessionEnded={ended} />);
  await fireEvent.press(screen.getByRole('button', { name: 'Start dreaming' }));
  expect(door.startDream).toHaveBeenCalledTimes(1);
  expect(screen.getByText('Dreaming')).toBeOnTheScreen();
  expect(screen.queryByRole('button', { name: 'Start dreaming' })).toBeNull();
});

test('while a dream runs the screen is the dream: the light, the time left, and nothing to tap', async () => {
  jest.useFakeTimers();
  jest.setSystemTime(new Date('2026-12-14T20:00:00Z'));
  const { door, ended } = setUp({ ...DREAMING, dream: { ...DREAMING.dream!, startedAt: '2026-12-14T19:00:00Z' } });
  await render(<Home door={door} onSessionEnded={ended} />);
  expect(screen.getByTestId('orb')).toBeOnTheScreen();
  expect(screen.getByText('Dreaming')).toBeOnTheScreen();
  expect(screen.getByText('Ends in about 23 h')).toBeOnTheScreen();
  expect(screen.getByText('0 of 1 site read so far. You can close the app.')).toBeOnTheScreen();
  expect(screen.queryByText('Your sites')).toBeNull();
  expect(screen.queryByText('Amazon')).toBeNull();
  expect(screen.queryByRole('button')).toBeNull();
});

test('the time left moves on while the dream runs, also when a look at the backend fails', async () => {
  jest.useFakeTimers();
  jest.setSystemTime(new Date('2026-12-14T20:00:00Z'));
  const { door, ended } = setUp({ ...DREAMING, dream: { ...DREAMING.dream!, startedAt: '2026-12-14T20:00:00Z' } });
  await render(<Home door={door} onSessionEnded={ended} />);
  expect(screen.getByText('Ends in about 24 h')).toBeOnTheScreen();
  await act(async () => {
    jest.advanceTimersByTime(30_000);
  });
  expect(screen.getByText('Ends in about 24 h')).toBeOnTheScreen();
  door.state.mockRejectedValueOnce(new DoorError('offline'));
  await act(async () => {
    jest.advanceTimersByTime(30_000);
  });
  expect(screen.getByText('Ends in about 23 h 59 min')).toBeOnTheScreen();
  expect(screen.queryByRole('alert')).toBeNull();
});

test('a dream that starts while the screen has been open counts from now, not from when the screen opened', async () => {
  jest.useFakeTimers();
  jest.setSystemTime(new Date('2026-12-14T20:00:00Z'));
  const { door, ended } = setUp();
  await render(<Home door={door} onSessionEnded={ended} />);
  // The user looks at the screen for two hours, then starts a dream.
  jest.setSystemTime(new Date('2026-12-14T22:00:00Z'));
  door.startDream.mockResolvedValueOnce({ ...DREAMING, dream: { ...DREAMING.dream!, startedAt: '2026-12-14T21:00:00Z' } });
  await fireEvent.press(screen.getByRole('button', { name: 'Start dreaming' }));
  expect(screen.getByText('Ends in about 23 h')).toBeOnTheScreen();
});

test('a dream whose start is not known says how long one takes', async () => {
  const { door, ended } = setUp(DREAMING);
  await render(<Home door={door} onSessionEnded={ended} />);
  expect(screen.getByText('This takes about a day.')).toBeOnTheScreen();
});

test('a refusal is said in plain words and the screen stays', async () => {
  const { door, ended } = setUp();
  door.startDream.mockRejectedValueOnce(new DoorError('one_dream_a_day'));
  await render(<Home door={door} onSessionEnded={ended} />);
  await fireEvent.press(screen.getByRole('button', { name: 'Start dreaming' }));
  expect(screen.getByRole('alert')).toHaveTextContent('One dream a day. Try again tomorrow.');
  expect(screen.getByText('Amazon')).toBeOnTheScreen();
  expect(ended).not.toHaveBeenCalled();
});

test('with no site signed in the start button is off and says why', async () => {
  const { door, ended } = setUp({ sites: [{ site: 'ebay', status: 'not_connected', paused: false }], dream: null });
  await render(<Home door={door} onSessionEnded={ended} />);
  expect(screen.getByRole('button', { name: 'Start dreaming' })).toBeDisabled();
  expect(screen.getByText('Sign in to a site first. Dreaming reads the sites you are signed in to.')).toBeOnTheScreen();
});

test('a call the backend did not take as signed in asks the app to look at the session', async () => {
  const { door, ended } = setUp(new DoorError('sign_in_first'));
  await render(<Home door={door} onSessionEnded={ended} />);
  expect(ended).toHaveBeenCalledTimes(1);
  expect(screen.getByRole('alert')).toHaveTextContent('We could not confirm your account. Try again.');
});

test('a parent that hands over a new function does not start a new read', async () => {
  const { door } = setUp();
  await render(<Home door={door} onSessionEnded={() => undefined} />);
  await screen.rerender(<Home door={door} onSessionEnded={() => undefined} />);
  await screen.rerender(<Home door={door} onSessionEnded={() => undefined} />);
  expect(door.state).toHaveBeenCalledTimes(1);
});

test('a second tap while a site is being connected does nothing', async () => {
  const { door, ended } = setUp();
  let finish: () => void = () => undefined;
  door.connect.mockImplementationOnce(() => new Promise<undefined>((resolve) => (finish = () => resolve(undefined))));
  await render(<Home door={door} onSessionEnded={ended} />);
  await fireEvent.press(screen.getByRole('button', { name: 'Connect eBay' }));
  await fireEvent.press(screen.getByRole('button', { name: 'Connect eBay' }));
  await fireEvent.press(screen.getByRole('button', { name: 'Start dreaming' }));
  // A pull while something runs is ignored too.
  await act(async () => screen.getByTestId('home').props.refreshControl.props.onRefresh());
  expect(door.connect).toHaveBeenCalledTimes(1);
  expect(door.startDream).not.toHaveBeenCalled();
  expect(door.state).toHaveBeenCalledTimes(1);
  await act(async () => finish());
  expect(door.state).toHaveBeenCalledTimes(2);
});

test('no quiet look goes out while a pull is running, so its reply is the one shown', async () => {
  jest.useFakeTimers();
  const { door, ended } = setUp(DREAMING);
  await render(<Home door={door} onSessionEnded={ended} />);
  let finish: (state: State) => void = () => undefined;
  door.state.mockImplementationOnce(() => new Promise<State>((resolve) => (finish = resolve)));
  await act(async () => screen.getByTestId('home').props.refreshControl.props.onRefresh());
  await act(async () => {
    jest.advanceTimersByTime(60_000);
  });
  expect(door.state).toHaveBeenCalledTimes(2);
  await act(async () => finish({ ...DREAMING, dream: { ...DREAMING.dream!, sites: 2, sitesRead: 1 } }));
  expect(screen.getByText('1 of 2 sites read so far. You can close the app.')).toBeOnTheScreen();
  // The looks go on once it is done.
  await act(async () => {
    jest.advanceTimersByTime(30_000);
  });
  expect(door.state).toHaveBeenCalledTimes(3);
});

test('a quiet look does not take away what the user was told about their own pull', async () => {
  jest.useFakeTimers();
  const { door, ended } = setUp(DREAMING);
  await render(<Home door={door} onSessionEnded={ended} />);
  door.state.mockRejectedValueOnce(new DoorError('offline'));
  await act(async () => screen.getByTestId('home').props.refreshControl.props.onRefresh());
  expect(screen.getByRole('alert')).toHaveTextContent('No connection. Check the internet and try again.');
  await act(async () => {
    jest.advanceTimersByTime(30_000);
  });
  expect(door.state).toHaveBeenCalledTimes(3);
  expect(screen.getByRole('alert')).toHaveTextContent('No connection. Check the internet and try again.');
  // The user's next pull takes it away.
  await act(async () => screen.getByTestId('home').props.refreshControl.props.onRefresh());
  expect(screen.queryByRole('alert')).toBeNull();
});

test('an older reply that comes late does not replace a newer one', async () => {
  jest.useFakeTimers();
  const { door, ended } = setUp(DREAMING);
  await render(<Home door={door} onSessionEnded={ended} />);
  // The half-minute look goes out and stays unanswered.
  let late: (state: State) => void = () => undefined;
  door.state.mockImplementationOnce(() => new Promise<State>((resolve) => (late = resolve)));
  await act(async () => {
    jest.advanceTimersByTime(30_000);
  });
  // The user pulls, and that newer read says the dream is finished.
  const finished: State = { ...RESTING, dream: { status: 'finished', startedAt: null, finishedAt: null, sites: 1, sitesRead: 1 } };
  door.state.mockImplementationOnce(async () => finished);
  await act(async () => screen.getByTestId('home').props.refreshControl.props.onRefresh());
  expect(screen.getByText('Last dream finished')).toBeOnTheScreen();
  await act(async () => late(DREAMING));
  expect(screen.getByText('Last dream finished')).toBeOnTheScreen();
  expect(screen.queryByText('Dreaming')).toBeNull();
});

test('no connection is said, and nothing made up is shown', async () => {
  const { door, ended } = setUp(new DoorError('offline'));
  await render(<Home door={door} onSessionEnded={ended} />);
  expect(screen.getByRole('alert')).toHaveTextContent('No connection. Check the internet and try again.');
  expect(screen.queryByRole('button', { name: 'Start dreaming' })).toBeNull();
  expect(screen.getByText('Pull down to load.')).toBeOnTheScreen();
});

test('while a dream runs the state is read again every half minute, and not otherwise', async () => {
  jest.useFakeTimers();
  const running = setUp(DREAMING);
  await render(<Home door={running.door} onSessionEnded={running.ended} />);
  expect(running.door.state).toHaveBeenCalledTimes(1);
  await act(async () => {
    jest.advanceTimersByTime(61_000);
  });
  expect(running.door.state).toHaveBeenCalledTimes(3);
  // One look that fails while watching says nothing. A second in a row does, and the
  // next good look takes the message away.
  running.door.state.mockRejectedValueOnce(new DoorError('offline'));
  await act(async () => {
    jest.advanceTimersByTime(30_000);
  });
  expect(screen.queryByRole('alert')).toBeNull();
  running.door.state.mockRejectedValueOnce(new DoorError('offline'));
  await act(async () => {
    jest.advanceTimersByTime(30_000);
  });
  expect(screen.getByRole('alert')).toHaveTextContent('No connection. Check the internet and try again.');
  expect(screen.getByText('Dreaming')).toBeOnTheScreen();
  await act(async () => {
    jest.advanceTimersByTime(30_000);
  });
  expect(screen.queryByRole('alert')).toBeNull();
  await screen.unmount();

  const resting = setUp(RESTING);
  await render(<Home door={resting.door} onSessionEnded={resting.ended} />);
  await act(async () => {
    jest.advanceTimersByTime(120_000);
  });
  expect(resting.door.state).toHaveBeenCalledTimes(1);
});
