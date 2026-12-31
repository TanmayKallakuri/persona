import { act, fireEvent, render, screen, within } from '@testing-library/react-native';
import { AccessibilityInfo, Animated } from 'react-native';

import { DoorError, type Door, type Site, type Picks, type State, type ChatTurn } from '../src/door';
import type { GoogleOutcome } from '../src/google';
import type { FoundSite } from '../src/logins';
import { Home } from '../src/screens/Home';
import { type } from '../src/theme';
import * as ui from '../src/ui';

jest.mock('../src/Orb', () => ({
  // A stand-in that keeps the size it was asked for.
  Orb: ({ size = 280 }: { size?: number }) => {
    const { View } = jest.requireActual('react-native');
    return <View testID="orb" style={{ width: size, height: size }} />;
  },
}));

const NO_GOOGLE = { status: 'not_connected', email: null } as const;
const NO_BANK = { status: 'not_connected', name: null } as const;
/** Google connected: without it no dream can start (step BD). */
const WITH_GOOGLE = { status: 'connected', email: 'ada@example.com' } as const;
/** What the screen is handed for a bank. Each test that taps the button sets what it gives. */
const bank = jest.fn(async (): Promise<State> => RESTING);
/** What the screen is handed for Google's sign-in. Each test that taps the button sets what it gives. */
const google = jest.fn(async (): Promise<GoogleOutcome> => 'cancelled');

const RESTING: State = {
  sites: [
    { site: 'amazon', status: 'signed_in', paused: false },
    { site: 'ebay', status: 'not_connected', paused: false },
    { site: 'walmart', status: 'new', paused: false },
    { site: 'fandango', status: 'signed_in', paused: true },
  ],
  dream: null,
  name: null, google: WITH_GOOGLE, bank: NO_BANK,
};
/** The same with nothing on its way: no sign-in is being made for any site. */
const SETTLED: State = {
  ...RESTING,
  sites: RESTING.sites.map((site) => (site.status === 'new' ? { ...site, status: 'signed_in' as const } : site)),
};
/** A dream with no sign-in on its way. */
const DREAMING: State = {
  ...SETTLED,
  dream: { status: 'open', startedAt: null, finishedAt: null, sites: 1, sitesRead: 0, itemsKept: 0, reads: [], kept: null },
};
const FINISHED: State = {
  ...SETTLED,
  dream: { status: 'finished', startedAt: null, finishedAt: null, sites: 1, sitesRead: 1, itemsKept: 12, reads: [], kept: null },
  name: 'Jane Doe',
};
/** A dream the pipeline took: its site is read, the calendar is done and the mail is being read. */
const READING: State = {
  ...RESTING,
  bank: { status: 'connected', name: 'Made-up Bank' },
  dream: {
    status: 'open', startedAt: null, finishedAt: null, sites: 1, sitesRead: 1, itemsKept: 3,
    reads: [
      { name: 'calendar', state: 'done' }, { name: 'mail', state: 'running' },
      { name: 'bank', state: 'waiting' }, { name: 'traits', state: 'waiting' },
    ],
    kept: { calendarEvents: 224, mailPurchases: 2, bankPurchases: 0, siteItems: 3, traits: null },
  },
};
/** What a row of the steps says to a screen reader: its name and where it stands. */
const steps = () =>
  within(screen.getByTestId('steps')).getAllByLabelText(/: /).map((step) => step.props.accessibilityLabel as string);

function setUp(first: State | DoorError = RESTING) {
  const door: jest.Mocked<Door> = {
    state: jest.fn(async () => {
      if (first instanceof DoorError) throw first;
      return first;
    }),
    connect: jest.fn(async (_site: string) => undefined),
    putLogins: jest.fn(async (_found: FoundSite[]) => 0),
    logins: jest.fn(async (): Promise<Picks> => ({ sites: [], usernames: [], putAside: 0 })),
    ownLogins: jest.fn(async (_usernames: string[]) => undefined),
    forgetLogins: jest.fn(async (_site?: string) => undefined),
    sortAgain: jest.fn(async () => undefined),
    signinSaved: jest.fn(async (_login: string) => undefined),
    signinCode: jest.fn(async (_site: string, _typed: string) => true),
    signinView: jest.fn(async (_site: string) => 'https://kernel.invalid/live/1'),
    signinDone: jest.fn(async (_site: string) => undefined),
    startDream: jest.fn(async () => DREAMING),
    skipDream: jest.fn(async () => SETTLED),
    deleteEverything: jest.fn(async () => undefined),
    googleBegin: jest.fn(async (_returnTo: string) => 'a'.repeat(64)),
    googleFinish: jest.fn(async (_code: string) => true),
    bankBegin: jest.fn(async (_returnTo: string) => 'b'.repeat(64)),
    bankFinish: jest.fn(async (_code: string) => true),
    githubBegin: jest.fn(async (_returnTo: string) => 'b'.repeat(64)),
    githubFinish: jest.fn(async (_code: string) => true),
    chat: jest.fn(async (_message: string, _history: ChatTurn[], _model?: string) => ({ reply: 'made up', model: 'unknown', noted: 0 })),
  };
  const ended = jest.fn();
  return { door, ended };
}

/** A read that stays unanswered until the test answers it. */
function held(door: jest.Mocked<Door>) {
  let answer: (state: State) => void = () => undefined;
  door.state.mockImplementationOnce(() => new Promise<State>((resolve) => (answer = resolve)));
  return { answer: (state: State) => act(async () => answer(state)) };
}

/** What sits inside one element, top to bottom: each line's words, or the name a test gave it. */
const inside = (element: ReturnType<typeof screen.getByText>) =>
  element.children.map((part) => (typeof part === 'string' ? part : part.props.testID ?? part.props.children));

/** Whether the pull's own spinner is turning. */
const pulling = () => screen.getByTestId('home').props.refreshControl.props.refreshing;

let said: jest.SpyInstance;
let queued: jest.SpyInstance;
beforeEach(() => {
  said = jest.spyOn(AccessibilityInfo, 'announceForAccessibility');
  said.mockClear();
  // What is said with options is listed with the rest, in the order it was said.
  queued = jest
    .spyOn(AccessibilityInfo, 'announceForAccessibilityWithOptions')
    .mockImplementation((text) => AccessibilityInfo.announceForAccessibility(text));
  queued.mockClear();
});
afterEach(() => {
  jest.restoreAllMocks();
  jest.useRealTimers();
});

test('after a finished dream the screen greets the user by name and says what is true today', async () => {
  const { door, ended } = setUp(FINISHED);
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  // The greeting is the screen's heading, with the first name the site showed.
  expect(screen.getByRole('header', { name: 'Welcome, Jane' })).toBeOnTheScreen();
  expect(screen.queryByText('Persona')).toBeNull();
  expect(screen.getByText('Persona finished a dream. It read 1 site and kept 12 things from it.')).toBeOnTheScreen();
  expect(screen.getByText('What you can do now')).toBeOnTheScreen();
  expect(screen.getByText('\u2022 Start another dream 24 hours after the last one began. It keeps what is new.')).toBeOnTheScreen();
  expect(screen.getByText('\u2022 Connect more sites as they are added.')).toBeOnTheScreen();
  expect(screen.getByText('Persona does not act for you yet.')).toBeOnTheScreen();
  // The rest of the screen is as it was: the last dream, and the sites.
  expect(screen.getByText('Last dream finished')).toBeOnTheScreen();
  expect(screen.getByText('Amazon')).toBeOnTheScreen();
  // The family name is not on the screen.
  expect(screen.queryByText(/Doe/)).toBeNull();
});

test('a test account is not told to wait a day for its next dream', async () => {
  const { door, ended } = setUp({ ...FINISHED, testing: true });
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  expect(screen.getByText('\u2022 Start another dream when you like. It keeps what is new.')).toBeOnTheScreen();
  expect(screen.queryByText(/24 hours after the last one began/)).toBeNull();
});

test('with no name the greeting has none, and with no finished dream there is no greeting', async () => {
  const { door, ended } = setUp({ ...FINISHED, name: null, google: NO_GOOGLE, bank: NO_BANK });
  const view = await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  expect(screen.getByRole('header', { name: 'Welcome' })).toBeOnTheScreen();
  await view.unmount();

  for (const dream of [null, { ...FINISHED.dream!, status: 'stopped' as const }, { ...FINISHED.dream!, sitesRead: 0, itemsKept: 0 }]) {
    const other = setUp({ ...FINISHED, dream });
    const shown = await render(<Home door={other.door} onSessionEnded={other.ended} connectGoogle={google} connectBank={bank} />);
    expect(screen.getByRole('header', { name: 'Persona' })).toBeOnTheScreen();
    expect(screen.queryByText('What you can do now')).toBeNull();
    expect(screen.queryByText(/Welcome/)).toBeNull();
    await shown.unmount();
  }
});

test('the sites are shown with what each needs', async () => {
  const { door, ended } = setUp();
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  expect(screen.getByText('Amazon')).toBeOnTheScreen();
  expect(screen.getByText('Signed in')).toBeOnTheScreen();
  expect(screen.getByText('Not connected')).toBeOnTheScreen();
  expect(screen.getByText('Signing you in. This can take a few minutes.')).toBeOnTheScreen();
  expect(screen.getByText('Paused. Persona hit a problem on this site and stopped reading it.')).toBeOnTheScreen();
  // Only the site that is not connected has a connect button. Google and the bank have their own.
  expect(screen.getAllByRole('button', { name: /^Connect (?!Google|a bank)/ })).toHaveLength(1);
  expect(screen.getByText('No dream yet')).toBeOnTheScreen();
  expect(door.state).toHaveBeenCalledTimes(1);
});

test('connecting a site calls the door and reads the state again', async () => {
  const { door, ended } = setUp();
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  await fireEvent.press(screen.getByRole('button', { name: 'Connect eBay' }));
  expect(door.connect).toHaveBeenCalledWith('ebay');
  expect(door.state).toHaveBeenCalledTimes(2);
});

test('starting a dream shows it running and takes the start button away', async () => {
  const { door, ended } = setUp();
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  await fireEvent.press(screen.getByRole('button', { name: 'Start dreaming' }));
  expect(door.startDream).toHaveBeenCalledTimes(1);
  expect(screen.getByText('Dreaming')).toBeOnTheScreen();
  expect(screen.queryByRole('button', { name: 'Start dreaming' })).toBeNull();
});

test('while a dream runs the screen is the dream: the light, what it is doing, and nothing to tap', async () => {
  const { door, ended } = setUp(DREAMING);
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  expect(screen.getByTestId('orb')).toBeOnTheScreen();
  expect(screen.getByText('Dreaming')).toBeOnTheScreen();
  // The pipeline has not taken it yet: there is no step to show, and no made-up time.
  expect(screen.getByText('Starting in a minute or two.')).toBeOnTheScreen();
  expect(screen.queryByTestId('steps')).toBeNull();
  expect(screen.queryByText(/Ends in/)).toBeNull();
  expect(screen.getByText('You can close the app.')).toBeOnTheScreen();
  expect(screen.queryByText('Your Sites')).toBeNull();
  expect(screen.queryByText('Amazon')).toBeNull();
  expect(screen.queryByRole('button')).toBeNull();
});

test('a dream that is being read says what it reads now and shows every step with where it stands', async () => {
  const { door, ended } = setUp(READING);
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  expect(screen.getByText('Reading the receipts in your mail.')).toBeOnTheScreen();
  expect(steps()).toEqual([
    'Your sites: 1 of 1 read',
    'Calendar: 224 events',
    'Mail receipts: Reading now',
    'Bank: Waiting',
    'What it learned: Waiting',
  ]);
  // The step that runs turns, and nothing else does.
  const turning = (label: string) => within(screen.getByLabelText(label)).queryAllByTestId('step-running', { includeHiddenElements: true }).length;
  expect(turning('Mail receipts: Reading now')).toBe(1);
  expect(turning('Calendar: 224 events')).toBe(0);
});

test('the steps move on as the backend is looked at again, and the bank is left out when none is connected', async () => {
  jest.useFakeTimers();
  const { door, ended } = setUp({ ...READING, bank: NO_BANK });
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  expect(steps()).toEqual(['Your sites: 1 of 1 read', 'Calendar: 224 events', 'Mail receipts: Reading now', 'What it learned: Waiting']);
  door.state.mockResolvedValue({
    ...READING,
    bank: NO_BANK,
    dream: {
      ...READING.dream!,
      reads: [
        { name: 'calendar', state: 'done' }, { name: 'mail', state: 'done' },
        { name: 'bank', state: 'failed' }, { name: 'traits', state: 'running' },
      ],
    },
  });
  await act(async () => {
    jest.advanceTimersByTime(30_000);
  });
  expect(screen.getByText('Working out what it learned.')).toBeOnTheScreen();
  expect(steps()).toEqual(['Your sites: 1 of 1 read', 'Calendar: 224 events', 'Mail receipts: 2 new', 'What it learned: Reading now']);
});

test('a look at the backend that fails while a dream runs says nothing and leaves the steps', async () => {
  jest.useFakeTimers();
  const { door, ended } = setUp(READING);
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  door.state.mockRejectedValueOnce(new DoorError('offline'));
  await act(async () => {
    jest.advanceTimersByTime(30_000);
  });
  expect(screen.queryByRole('alert')).toBeNull();
  expect(steps()).toHaveLength(5);
});

test('the last dream says what it did, step by step, under when it ended', async () => {
  const { door, ended } = setUp({
    ...FINISHED,
    bank: { status: 'connected', name: 'Made-up Bank' },
    dream: {
      ...FINISHED.dream!,
      reads: [
        { name: 'calendar', state: 'done' }, { name: 'mail', state: 'done' },
        { name: 'bank', state: 'skipped' }, { name: 'traits', state: 'failed' },
      ],
      kept: { calendarEvents: 1, mailPurchases: 7, bankPurchases: 0, siteItems: 12, traits: null },
    },
  });
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  expect(screen.getByText('Last dream finished')).toBeOnTheScreen();
  expect(steps()).toEqual([
    'Your sites: 1 of 1 read',
    'Calendar: 1 event',
    'Mail receipts: 7 new',
    'Bank: Skipped',
    'What it learned: Could not be read',
  ]);
  // The count of sites stands in the steps and is not said twice.
  expect(screen.queryByText(/1 of 1 site read/)).toBeNull();
});

test('a dream from before the steps were told shows its sites as before', async () => {
  const { door, ended } = setUp(FINISHED);
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  expect(screen.queryByTestId('steps')).toBeNull();
  expect(screen.getByText('1 of 1 site read.')).toBeOnTheScreen();
});

test('a refusal is said in plain words and the screen stays', async () => {
  const { door, ended } = setUp();
  door.startDream.mockRejectedValueOnce(new DoorError('one_dream_a_day'));
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  await fireEvent.press(screen.getByRole('button', { name: 'Start dreaming' }));
  expect(screen.getByRole('alert')).toHaveTextContent('One dream a day. The next can start 24 hours after the last one began.');
  expect(screen.getByText('Amazon')).toBeOnTheScreen();
  expect(ended).not.toHaveBeenCalled();
});

test('a start whose answer was lost is not called a failure when the dream did start', async () => {
  for (const lost of ['unknown', 'offline'] as const) {
    const { door, ended } = setUp();
    await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
    door.startDream.mockRejectedValueOnce(new DoorError(lost));
    // The look that follows finds the dream running.
    door.state.mockResolvedValueOnce(DREAMING);
    await fireEvent.press(screen.getByRole('button', { name: 'Start dreaming' }));
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.getByText('Dreaming')).toBeOnTheScreen();
    await screen.unmount();
  }
});

test('a start that failed and started nothing is still said, and so is one the look could not settle', async () => {
  const { door, ended } = setUp();
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  // The look finds no dream running: the start did fail.
  door.startDream.mockRejectedValueOnce(new DoorError('unknown'));
  await fireEvent.press(screen.getByRole('button', { name: 'Start dreaming' }));
  expect(screen.getByRole('alert')).toHaveTextContent('That did not work. Try again.');
  // The look fails too: the first failure is the one said.
  door.startDream.mockRejectedValueOnce(new DoorError('offline'));
  door.state.mockRejectedValueOnce(new DoorError('unknown'));
  await fireEvent.press(screen.getByRole('button', { name: 'Start dreaming' }));
  expect(screen.getByRole('alert')).toHaveTextContent('No connection. Check the internet and try again.');
  // A refusal the backend gave is believed as it is, with no second look.
  const looks = door.state.mock.calls.length;
  door.startDream.mockRejectedValueOnce(new DoorError('one_dream_a_day'));
  await fireEvent.press(screen.getByRole('button', { name: 'Start dreaming' }));
  expect(door.state.mock.calls.length).toBe(looks);
});

test('a skip whose answer was lost is not called a failure when the dream did end', async () => {
  const { door, ended } = setUp({ ...DREAMING, testing: true });
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  door.skipDream.mockRejectedValueOnce(new DoorError('unknown'));
  door.state.mockResolvedValueOnce({ ...FINISHED, testing: true });
  await fireEvent.press(screen.getByRole('button', { name: 'Skip dreaming' }));
  expect(screen.queryByRole('alert')).toBeNull();
  expect(screen.getByText('Last dream finished')).toBeOnTheScreen();
});

test('without Google the start button is off and says why, whatever else is connected', async () => {
  const sites = [{ site: 'amazon', status: 'signed_in' as const, paused: false }];
  for (const state of [
    { sites: [], dream: null, name: null, google: NO_GOOGLE, bank: NO_BANK },
    // A signed-in site alone, and a bank alone, start no dream.
    { sites, dream: null, name: null, google: NO_GOOGLE, bank: NO_BANK },
    { sites: [], dream: null, name: null, google: NO_GOOGLE, bank: { status: 'connected', name: 'A Bank' } as const },
    // A Google account that needs a new sign-in is not a connected one.
    { sites, dream: null, name: null, google: { status: 'needs_sign_in', email: 'ada@example.com' } as const, bank: NO_BANK },
  ]) {
    const { door, ended } = setUp(state);
    const shown = await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
    expect(screen.getByRole('button', { name: 'Start dreaming' })).toBeDisabled();
    expect(screen.getByText('Dreaming needs your Google account. Connect Google first.')).toBeOnTheScreen();
    await shown.unmount();
  }
});

test('Google alone is enough to start a dream', async () => {
  const sites = [{ site: 'ebay', status: 'needs_sign_in' as const, paused: false }];
  const { door, ended } = setUp({ sites, dream: null, name: null, google: WITH_GOOGLE, bank: NO_BANK });
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  expect(screen.getByRole('button', { name: 'Start dreaming' })).toBeEnabled();
  expect(screen.queryByText('Dreaming needs your Google account. Connect Google first.')).toBeNull();
  await fireEvent.press(screen.getByRole('button', { name: 'Start dreaming' }));
  expect(door.startDream).toHaveBeenCalledTimes(1);
});

test('a call the backend did not take as signed in asks the app to look at the session', async () => {
  const { door, ended } = setUp(new DoorError('sign_in_first'));
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  expect(ended).toHaveBeenCalledTimes(1);
  expect(screen.getByRole('alert')).toHaveTextContent('Persona could not confirm your account. Try again.');
});

test('a parent that hands over a new function does not start a new read', async () => {
  const { door } = setUp();
  await render(<Home door={door} onSessionEnded={() => undefined} connectGoogle={google} connectBank={bank} />);
  await screen.rerender(<Home door={door} onSessionEnded={() => undefined} connectGoogle={google} connectBank={bank} />);
  await screen.rerender(<Home door={door} onSessionEnded={() => undefined} connectGoogle={google} connectBank={bank} />);
  expect(door.state).toHaveBeenCalledTimes(1);
});

test('a second tap while a site is being connected does nothing', async () => {
  const { door, ended } = setUp();
  let finish: () => void = () => undefined;
  door.connect.mockImplementationOnce(() => new Promise<undefined>((resolve) => (finish = () => resolve(undefined))));
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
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
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  let finish: (state: State) => void = () => undefined;
  door.state.mockImplementationOnce(() => new Promise<State>((resolve) => (finish = resolve)));
  await act(async () => screen.getByTestId('home').props.refreshControl.props.onRefresh());
  await act(async () => {
    jest.advanceTimersByTime(60_000);
  });
  expect(door.state).toHaveBeenCalledTimes(2);
  expect(pulling()).toBe(true);
  await act(async () => finish({ ...DREAMING, dream: { ...DREAMING.dream!, sites: 2, sitesRead: 1 } }));
  expect(pulling()).toBe(false);
  expect(screen.getByText('Reading your sites.')).toBeOnTheScreen();
  // The looks go on once it is done.
  await act(async () => {
    jest.advanceTimersByTime(30_000);
  });
  expect(door.state).toHaveBeenCalledTimes(3);
});

test('a quiet look does not take away what the user was told about their own pull', async () => {
  jest.useFakeTimers();
  const { door, ended } = setUp(DREAMING);
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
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
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  // The half-minute look goes out and stays unanswered.
  let late: (state: State) => void = () => undefined;
  door.state.mockImplementationOnce(() => new Promise<State>((resolve) => (late = resolve)));
  await act(async () => {
    jest.advanceTimersByTime(30_000);
  });
  // The user pulls, and that newer read says the dream is finished.
  const finished: State = { ...RESTING, dream: { status: 'finished', startedAt: null, finishedAt: null, sites: 1, sitesRead: 1, itemsKept: 0, reads: [], kept: null } };
  door.state.mockImplementationOnce(async () => finished);
  await act(async () => screen.getByTestId('home').props.refreshControl.props.onRefresh());
  expect(screen.getByText('Last dream finished')).toBeOnTheScreen();
  await act(async () => late(DREAMING));
  expect(screen.getByText('Last dream finished')).toBeOnTheScreen();
  expect(screen.queryByText('Dreaming')).toBeNull();
});

test('no connection is said, and nothing made up is shown', async () => {
  const { door, ended } = setUp(new DoorError('offline'));
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  expect(screen.getByRole('alert')).toHaveTextContent('No connection. Check the internet and try again.');
  // The screen does not know the dream or the sites, so it says nothing about either.
  expect(screen.queryByRole('button', { name: 'Start dreaming' })).toBeNull();
  expect(screen.queryByText('No dream yet')).toBeNull();
  expect(screen.queryByText('Your Sites')).toBeNull();
  expect(screen.queryByLabelText('Loading')).toBeNull();
  // The one thing to tap is the way to read again.
  expect(screen.getAllByRole('button')).toHaveLength(1);
  expect(screen.getByRole('button', { name: 'Try again' })).toBeEnabled();
});

test('while a dream runs the state is read again every half minute, and not otherwise', async () => {
  jest.useFakeTimers();
  const running = setUp(DREAMING);
  await render(<Home door={running.door} onSessionEnded={running.ended} connectGoogle={google} connectBank={bank} />);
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

  // With no dream and no sign-in on its way, nobody is at work and nothing is asked again.
  const resting = setUp(SETTLED);
  await render(<Home door={resting.door} onSessionEnded={resting.ended} connectGoogle={google} connectBank={bank} />);
  await act(async () => {
    jest.advanceTimersByTime(120_000);
  });
  expect(resting.door.state).toHaveBeenCalledTimes(1);
});

test('while a sign-in is on its way the state is read again, and the site changes without a pull', async () => {
  jest.useFakeTimers();
  const { door, ended } = setUp(RESTING); // walmart is being signed in
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  expect(screen.getByText('Signing you in. This can take a few minutes.')).toBeOnTheScreen();
  // Every five seconds: a site may ask for a code, and the user has three minutes for it.
  await act(async () => {
    jest.advanceTimersByTime(11_000);
  });
  expect(door.state).toHaveBeenCalledTimes(3);
  // The sign-in is done: the line changes by itself, and the watching ends with it.
  door.state.mockImplementation(async () => SETTLED);
  await act(async () => {
    jest.advanceTimersByTime(5_000);
  });
  expect(door.state).toHaveBeenCalledTimes(4);
  expect(screen.queryByText('Signing you in. This can take a few minutes.')).toBeNull();
  expect(screen.getAllByText('Signed in')).toHaveLength(2);
  await act(async () => {
    jest.advanceTimersByTime(120_000);
  });
  expect(door.state).toHaveBeenCalledTimes(4);
  // A sign-in that is on its way is not a dream: a screen reader is not told one started.
  expect(said).not.toHaveBeenCalled();
});

test('connecting a site shows the sign-in as on its way and starts the watching', async () => {
  jest.useFakeTimers();
  const { door, ended } = setUp(SETTLED);
  door.connect.mockImplementationOnce(async () => {
    door.state.mockImplementation(async () => ({
      ...SETTLED,
      sites: SETTLED.sites.map((site) => (site.site === 'ebay' ? { ...site, status: 'new' as const } : site)),
    }));
  });
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  await fireEvent.press(screen.getByRole('button', { name: 'Connect eBay' }));
  expect(screen.getByText('Signing you in. This can take a few minutes.')).toBeOnTheScreen();
  expect(screen.queryByRole('button', { name: /eBay/ })).toBeNull(); // nothing more to ask for
  expect(door.state).toHaveBeenCalledTimes(2);
  await act(async () => {
    jest.advanceTimersByTime(6_000);
  });
  expect(door.state).toHaveBeenCalledTimes(3);
});

const WANTS_CODE: State = {
  ...SETTLED,
  sites: SETTLED.sites.map((site) => (site.site === 'ebay' ? { ...site, status: 'new' as const, codeWanted: true } : site)),
};

test('a site that asked for a code gets a box, and the code the user types is sent once', async () => {
  const { door, ended } = setUp(WANTS_CODE);
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  expect(screen.getByText('eBay sent you a code')).toBeOnTheScreen();
  expect(screen.getByText('eBay sent you a code. Enter it above.')).toBeOnTheScreen();
  const field = screen.getByLabelText('Code from eBay');
  const send = () => screen.getByRole('button', { name: 'Send code' });
  // Nothing that is no code can be sent.
  expect(send()).toBeDisabled();
  await fireEvent.changeText(field, '48');
  expect(send()).toBeDisabled();
  await fireEvent.changeText(field, '482 913');
  expect(send()).toBeEnabled();
  // The backend took it: the next state has no code to ask for, and the box is gone.
  door.state.mockImplementation(async () => ({
    ...WANTS_CODE,
    sites: WANTS_CODE.sites.map((site) => ({ ...site, codeWanted: false })),
  }));
  await fireEvent.press(send());
  expect(door.signinCode).toHaveBeenCalledTimes(1);
  expect(door.signinCode).toHaveBeenCalledWith('ebay', '482 913');
  expect(screen.queryByText('eBay sent you a code')).toBeNull();
  expect(screen.getByText('Signing you in. This can take a few minutes.')).toBeOnTheScreen();
  expect(screen.queryByRole('alert')).toBeNull();
});

test('a code the backend did not take is said in one line, and the box is emptied', async () => {
  const { door, ended } = setUp(WANTS_CODE);
  door.signinCode.mockResolvedValueOnce(false);
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  await fireEvent.changeText(screen.getByLabelText('Code from eBay'), '482913');
  await fireEvent.press(screen.getByRole('button', { name: 'Send code' }));
  expect(screen.getByRole('alert')).toHaveTextContent('That code was not taken. The sign-in may have run out of time.');
  expect(screen.getByLabelText('Code from eBay').props.value).toBe('');
  expect(door.signinCode).toHaveBeenCalledTimes(1);
});

const PAGE_WAITS: State = {
  ...SETTLED,
  sites: SETTLED.sites.map((site) => (site.site === 'ebay' ? { ...site, status: 'new' as const, viewWanted: true } : site)),
};

const BEING_CHECKED: State = { ...PAGE_WAITS, sites: PAGE_WAITS.sites.map((site) => ({ ...site, viewWanted: false })) };

test('a waiting sign-in page is opened with a tap, can be opened again, and ends when the user says they are signed in', async () => {
  const { door, ended } = setUp(PAGE_WAITS);
  const signIn = jest.fn(async (_site: string): Promise<State> => PAGE_WAITS);
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} signInOnSite={signIn} />);
  expect(screen.getByText('Sign in to eBay')).toBeOnTheScreen();
  expect(screen.getByText('Waiting for you to sign in to eBay. Use the button above.')).toBeOnTheScreen();
  expect(screen.getByText(/Persona keeps nothing you type there\./)).toBeOnTheScreen();
  // Nobody asked for this sign-in on this screen: the page does not open by itself.
  expect(signIn).not.toHaveBeenCalled();
  expect(screen.queryByRole('button', { name: "I'm signed in" })).toBeNull();
  await fireEvent.press(screen.getByRole('button', { name: 'Open eBay' }));
  expect(signIn).toHaveBeenCalledTimes(1);
  expect(signIn).toHaveBeenCalledWith('ebay');
  // The page is closed, for a code perhaps: the sign-in still waits, and it opens again.
  expect(door.signinDone).not.toHaveBeenCalled();
  await fireEvent.press(screen.getByRole('button', { name: 'Open eBay again' }));
  expect(signIn).toHaveBeenCalledTimes(2);
  expect(door.signinDone).not.toHaveBeenCalled();
  // Only the user's word ends it: the card is gone and the site is being checked.
  door.state.mockResolvedValue(BEING_CHECKED);
  await fireEvent.press(screen.getByRole('button', { name: "I'm signed in" }));
  expect(door.signinDone).toHaveBeenCalledTimes(1);
  expect(door.signinDone).toHaveBeenCalledWith('ebay');
  expect(screen.queryByText('Sign in to eBay')).toBeNull();
  expect(screen.getByText('Signing you in. This can take a few minutes.')).toBeOnTheScreen();
  expect(screen.queryByRole('alert')).toBeNull();
});

test('the page of a sign-in the user has just asked for opens by itself once it is ready, and once only', async () => {
  jest.useFakeTimers();
  const asked: State = { ...SETTLED, sites: SETTLED.sites.map((site) => ({ ...site, status: 'new' as const })) };
  const { door, ended } = setUp({ ...SETTLED, sites: SETTLED.sites.map((site) => ({ ...site, status: 'signin_retry' as const })) });
  const ready: State = {
    ...asked,
    sites: asked.sites.map((site) => (site.site === 'ebay' ? { ...site, viewWanted: true } : site)),
  };
  const signIn = jest.fn(async (_site: string): Promise<State> => ready);
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} signInOnSite={signIn} />);
  door.state.mockResolvedValue(asked);
  await fireEvent.press(screen.getByRole('button', { name: 'Try eBay again' }));
  expect(signIn).not.toHaveBeenCalled(); // not ready yet
  // How to type there is said before the page opens: it covers the screen then.
  expect(screen.getByText(/^If eBay's own sign-in page opens, finish signing in there\. If the keyboard does not come up/)).toBeOnTheScreen();
  door.state.mockResolvedValue(ready);
  await act(async () => {
    await jest.advanceTimersByTimeAsync(5_000);
  });
  expect(signIn).toHaveBeenCalledTimes(1);
  expect(signIn).toHaveBeenCalledWith('ebay');
  expect(screen.queryByText(/^If eBay's own sign-in page opens/)).toBeNull();
  // Closed again: it stays closed until the user taps.
  await act(async () => {
    await jest.advanceTimersByTimeAsync(15_000);
  });
  expect(signIn).toHaveBeenCalledTimes(1);
  expect(door.signinDone).not.toHaveBeenCalled();
  expect(screen.getByRole('button', { name: "I'm signed in" })).toBeOnTheScreen();
});

test('a dream that waits for the sign-ins shows their pages above the light, opens the ones asked for, and takes codes', async () => {
  jest.useFakeTimers();
  const sites = (more: Partial<Site>): Site[] => SETTLED.sites.map((site) => (site.site === 'ebay' ? { ...site, status: 'new' as const, ...more } : site));
  const { door, ended } = setUp({ ...SETTLED, sites: SETTLED.sites.map((site) => ({ ...site, status: 'signin_retry' as const })) });
  const page: State = { ...DREAMING, sites: sites({ viewWanted: true }) };
  const signIn = jest.fn(async (_site: string): Promise<State> => page);
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} signInOnSite={signIn} />);
  // The dream was started while the sign-in is still on its way.
  door.state.mockResolvedValue({ ...DREAMING, sites: sites({}) });
  await fireEvent.press(screen.getByRole('button', { name: 'Try eBay again' }));
  expect(screen.getByText('Dreaming')).toBeOnTheScreen();
  expect(screen.getByText('Starting once your sign-ins are done.')).toBeOnTheScreen();
  door.state.mockResolvedValue(page);
  await act(async () => {
    await jest.advanceTimersByTimeAsync(5_000);
  });
  expect(signIn).toHaveBeenCalledTimes(1);
  expect(screen.getByText('Dreaming')).toBeOnTheScreen();
  door.state.mockResolvedValue({ ...DREAMING, sites: sites({ codeWanted: true }) });
  await fireEvent.press(screen.getByRole('button', { name: "I'm signed in" }));
  expect(door.signinDone).toHaveBeenCalledWith('ebay');
  expect(screen.getByLabelText('Code from eBay')).toBeOnTheScreen();
  // With no sign-in left the dream says what it said before.
  door.state.mockResolvedValue(DREAMING);
  await act(async () => {
    await jest.advanceTimersByTimeAsync(5_000);
  });
  expect(screen.getByText('Starting in a minute or two.')).toBeOnTheScreen();
});

/** What Home shows after a first import: one site that is signed in, and one of before it. */
const OWN: State = {
  ...SETTLED,
  google: { status: 'connected', email: 'ada@example.com' },
  sites: [{ site: 'amazon.com', status: 'signed_in', paused: false }, { site: 'ebay', status: 'not_connected', paused: false }],
  stored: { saved: 0, sites: 0, waiting: 0, givenUp: false, unsaid: 0, next: 0, again: 0 },
};
const PASSWORDS = [
  'name,url,username,password', 'a,https://www.hulu.com/login,ada@example.com,made-up-1', 'b,https://auth.hulu.com,bob@example.com,made-up-2',
  'c,https://login.etsy.com,ada@example.com,made-up-3', 'd,https://www.amazon.com,ada@example.com,made-up-4', 'e,https://mybank.example,ada@example.com,made-up-5',
  'f,https://accounts.google.com,ada@example.com,made-up-6', 'g,https://www.reddit.com,ada@example.com,made-up-7',
].join('\n');
const PICKS: Picks = {
  sites: [
    { site: 'hulu.com', read: true, logins: [{ id: 'hulu-ada', username: 'ada@example.com', host: 'www.hulu.com' }, { id: 'hulu-bob', username: 'bob@example.com', host: 'auth.hulu.com' }] },
    { site: 'amazon.com', read: true, logins: [{ id: 'amazon-ada', username: 'ada@example.com', host: 'www.amazon.com' }] },
    { site: 'etsy.com', read: true, logins: [{ id: 'etsy-ada', username: 'ada@example.com', host: 'login.etsy.com' }] },
    { site: 'reddit.com', read: false, logins: [{ id: 'reddit-ada', username: 'ada@example.com', host: null }] },
  ],
  usernames: [{ username: 'ada@example.com', sites: 5, own: null }, { username: 'bob@example.com', sites: 1, own: null }],
  putAside: 1,
};
/** The file is stored and the user said whose its logins are. */
const stored = (waiting = 0, givenUp = false, next = 2) => ({ saved: 6, sites: 5, waiting, givenUp, unsaid: 0, next, again: 0 });
/** Nobody said yet. */
const unsaid = (waiting = 0) => ({ ...stored(waiting), unsaid: 6, next: 0 });
const picksOf = (...own: boolean[]): Picks => ({ ...PICKS, usernames: PICKS.usernames.map((entry, n) => ({ ...entry, own: own[n] })) });
/** Home once the file is stored, with these sites asked for since. */
const withSites = (...sites: Site[]): State => ({ ...OWN, stored: stored(), sites: [...OWN.sites, ...sites] });
const on = (site: string, more: Partial<Site> = {}): Site => ({ site, status: 'new', paused: false, loginSaved: true, ...more });

async function withPasswords(file: () => Promise<string | null>, first: State = OWN) {
  const { door, ended } = setUp(first);
  door.logins.mockResolvedValue(PICKS);
  const signIn = jest.fn(async (_site: string): Promise<State> => door.state());
  const pick = jest.fn(file);
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} signInOnSite={signIn} pickPasswords={pick} />);
  return { door, signIn, pick };
}
const press = (name: string) => fireEvent.press(screen.getByRole('button', { name }));
const rows = () => screen.queryAllByRole('checkbox').map((row) => [row.props.accessibilityLabel, row.props.accessibilityState.checked]);

test('the file is stored, one question is asked, and the start does the rest', async () => {
  jest.useFakeTimers();
  try {
    const { door } = await withPasswords(async () => PASSWORDS);
    door.putLogins.mockResolvedValue(1);
    door.state.mockResolvedValue({ ...OWN, stored: unsaid(5) });
    await press('Choose password file');
    // The whole file, the bank with it, and no account that has a page of its own.
    expect(door.putLogins.mock.calls[0][0].map(({ site, logins }) => [site, logins.length])).toEqual([
      ['hulu.com', 2], ['etsy.com', 1], ['amazon.com', 1], ['mybank.example', 1], ['reddit.com', 1],
    ]);
    expect(screen.getByText(/^Now delete the exported file/)).toBeOnTheScreen();
    // The question does not wait for the model. None of several usernames is ticked for the user.
    expect(screen.getByText('The AI has looked through 0 of 5 sites.')).toBeOnTheScreen();
    expect(screen.getByText('Which of these are yours?')).toBeOnTheScreen();
    expect(rows()).toEqual([['ada@example.com, 5 sites', false], ['bob@example.com, 1 site', false]]);
    expect(screen.queryByRole('switch')).toBeNull(); // nothing would be signed in to yet
    await fireEvent.press(screen.getAllByRole('checkbox')[0]);
    door.state.mockResolvedValue({ ...OWN, stored: stored(5, false, 0) });
    await press('These are mine');
    expect(door.ownLogins.mock.calls).toEqual([[['ada@example.com']]]);
    expect(rows()).toEqual([]);
    expect(screen.getByText(/^6 logins are stored, encrypted\. .* 2 rows of the file were left out/)).toBeOnTheScreen();
    expect(screen.getByText('You can start dreaming now. Persona signs in to the sites the AI finds worth reading.')).toBeOnTheScreen();
    // The screen looks again by itself.
    door.state.mockResolvedValue({ ...OWN, stored: stored(0, false, 3) });
    await act(async () => jest.advanceTimersByTime(5_000));
    expect(screen.getByText('When you start dreaming, Persona signs in to 3 new sites by itself.')).toBeOnTheScreen();
    expect([...screen.queryAllByText(/made-up-/), ...screen.queryAllByLabelText(/made-up-/)]).toEqual([]);
    door.startDream.mockResolvedValue(DREAMING);
    await press('Start dreaming');
    expect(door.startDream.mock.calls).toEqual([[false, false]]);
    expect([door.signinSaved.mock.calls, door.connect.mock.calls]).toEqual([[], []]);
  } finally {
    jest.useRealTimers();
  }
});

test('before the start the user says once whether a site that needs them may stop it', async () => {
  const { door } = await withPasswords(async () => null, { ...OWN, stored: stored() });
  expect(screen.getByText('Persona goes on without you and lists those sites at the end.')).toBeOnTheScreen();
  await fireEvent(screen.getByRole('switch', { name: 'Ask me when a site needs me' }), 'valueChange', true);
  expect(screen.getByText('Persona waits up to seven minutes for you at a puzzle or a code.')).toBeOnTheScreen();
  door.startDream.mockResolvedValue(DREAMING);
  await press('Start dreaming');
  expect(door.startDream.mock.calls).toEqual([[true, false]]);
});

test('sites that did not work are tried again only when the user says so, and for that one start', async () => {
  const failed = { ...OWN, stored: { ...stored(0, false, 0), again: 3 } };
  const { door } = await withPasswords(async () => null, failed);
  const choice = () => screen.getByRole('switch', { name: 'Try 3 sites again' });
  expect(screen.queryByRole('switch', { name: 'Ask me when a site needs me' })).toBeNull();
  expect(choice().props.value).toBe(false);
  expect(screen.getByText('Persona tried before and got nothing there.')).toBeOnTheScreen();
  await fireEvent(choice(), 'valueChange', true);
  expect(screen.getByText('Persona signs in there once more, with the login you stored.')).toBeOnTheScreen();
  // Now there are sites to sign in to, so the other choice counts as well.
  expect(screen.getByRole('switch', { name: 'Ask me when a site needs me' })).toBeOnTheScreen();
  door.startDream.mockResolvedValue(failed);
  await press('Start dreaming');
  expect(door.startDream.mock.calls).toEqual([[false, true]]);
  expect(choice().props.value).toBe(false);
});

test('with no site to sign in to there is no such choice', async () => {
  await withPasswords(async () => null, { ...OWN, stored: stored(0, false, 0) });
  expect(screen.queryByRole('switch')).toBeNull();
  expect(screen.getByText('Persona has tried every site worth reading that has a login of yours.')).toBeOnTheScreen();
});

test('one username alone is ticked already, none may be theirs, and what was said can be changed', async () => {
  const { door } = await withPasswords(async () => null);
  const [ada, bob] = PICKS.usernames;
  door.logins.mockResolvedValue({ ...PICKS, usernames: [ada] });
  door.state.mockResolvedValue({ ...OWN, stored: unsaid() });
  await act(async () => screen.getByTestId('home').props.refreshControl.props.onRefresh());
  expect(rows()).toEqual([['ada@example.com, 5 sites', true]]);
  await fireEvent.press(screen.getAllByRole('checkbox')[0]);
  door.logins.mockResolvedValue({ ...PICKS, usernames: [{ ...ada, own: false }, { ...bob, own: true }] });
  door.state.mockResolvedValue({ ...OWN, stored: stored() });
  await press('None of these are mine');
  expect(door.ownLogins.mock.calls).toEqual([[[]]]);
  await press('Change which are mine');
  expect(rows()).toEqual([['ada@example.com, 5 sites', false], ['bob@example.com, 1 site', true]]);
  await fireEvent.press(screen.getAllByRole('checkbox')[0]);
  await press('These are mine');
  expect(door.ownLogins).toHaveBeenLastCalledWith(['bob@example.com', 'ada@example.com']);
});

test('of many usernames the first ones are shown, and the others on a tap', async () => {
  const { door } = await withPasswords(async () => null);
  door.logins.mockResolvedValue({ ...PICKS, usernames: Array.from({ length: 9 }, (_, n) => ({ username: `user-${n}`, sites: 1, own: null })) });
  door.state.mockResolvedValue({ ...OWN, stored: unsaid() });
  await act(async () => screen.getByTestId('home').props.refreshControl.props.onRefresh());
  expect(rows()).toHaveLength(6);
  await press('Show 3 more usernames');
  expect(rows()).toHaveLength(9);
});

test('the user can choose the sites by hand, and none is picked for them', async () => {
  const { door } = await withPasswords(async () => null, withSites(on('hulu.com', { status: 'signin_retry' })));
  door.logins.mockResolvedValue(picksOf(true, false));
  expect(door.logins).not.toHaveBeenCalled();
  await press('Choose sites myself');
  expect(rows()).toEqual([
    ['hulu.com, ada@example.com, saved for www.hulu.com', false],
    ['hulu.com, bob@example.com, saved for auth.hulu.com', false],
    ['amazon.com, ada@example.com', false], // signed in already
    ['etsy.com, ada@example.com', false],
  ]);
  expect(screen.getByRole('checkbox', { name: /^amazon\.com/ })).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Sign in' })).toBeDisabled();
  expect(screen.getByText('1 other site is never signed in to, such as those of banks and mail.')).toBeOnTheScreen();
  // Those with a login of theirs can be picked together. The ones that are signed in stay as they are.
  await press('Pick those of mine');
  expect(rows().map(([, picked]) => picked)).toEqual([true, false, false, true]);
  // The other login of the same site takes the first one's place.
  await fireEvent.press(screen.getAllByRole('checkbox')[1]);
  door.state.mockResolvedValue(withSites(on('etsy.com'), on('hulu.com')));
  await press('Sign in to 2 sites');
  expect(door.signinSaved.mock.calls).toEqual([['hulu-bob'], ['etsy-ada']]);
  expect(door.connect).not.toHaveBeenCalled();
  expect(screen.getAllByText('Signing you in. This can take a few minutes.')).toHaveLength(2);
  expect(screen.getByText(/^Persona signs in to 2 sites, one after another\./)).toBeOnTheScreen();
  expect(rows()).toEqual([]);
});

test('twenty sites are picked at most with one tap, and the user can add from the others', async () => {
  const names = Array.from({ length: 22 }, (_, n) => `site-${n}.example`);
  const { door } = await withPasswords(async () => null, { ...OWN, stored: stored() });
  door.logins.mockResolvedValue({
    sites: names.map((site, n) => ({ site, read: n < 21, logins: [{ id: site, username: ' Ada', host: null }] })), usernames: [{ username: 'ada', sites: 22, own: true }], putAside: 0,
  });
  await press('Choose sites myself');
  await press('Pick those of mine');
  expect(rows().map(([, picked]) => picked)).toEqual([...Array(20).fill(true), false]);
  await press('Show 1 more site');
  await fireEvent.press(screen.getByRole('checkbox', { name: /^site-21\.example/ }));
  await press('Sign in to 21 sites');
  expect(door.signinSaved).toHaveBeenCalledTimes(21);
  expect(door.signinSaved).not.toHaveBeenCalledWith('site-20.example');
});

test('the sites that need the user stand together, before everything else, each with one tap', async () => {
  const { door } = await withPasswords(async () => null, withSites(on('hulu.com', { status: 'needs_you' }), on('etsy.com', { status: 'signed_in' }), on('x.com', { status: 'needs_you', paused: true })));
  expect(screen.getByText('These Need You')).toBeOnTheScreen();
  expect(screen.getAllByText('hulu.com')).toHaveLength(1);
  expect(screen.getByText('This site wants you: a puzzle, a code or a question. Sign in to finish.')).toBeOnTheScreen();
  await press('Sign in to hulu.com');
  expect(door.connect.mock.calls).toEqual([['hulu.com']]);
});

test('one tap takes out the stored logins of a site, and one takes out all of them', async () => {
  const { door } = await withPasswords(async () => null, { ...OWN, stored: stored() });
  await press('Choose sites myself');
  await press('Remove the stored logins for hulu.com');
  expect(door.forgetLogins.mock.calls).toEqual([['hulu.com']]);
  door.state.mockResolvedValue(OWN);
  await press('Remove all stored logins');
  expect(door.forgetLogins).toHaveBeenLastCalledWith(undefined);
  expect(rows()).toEqual([]);
  expect(screen.getByText('Import your passwords')).toBeOnTheScreen();
});

test('when the model gave no answer for some sites the user can have it look again, and sign in to the rest', async () => {
  const { door } = await withPasswords(async () => null, { ...OWN, stored: stored(2, true) });
  expect(screen.getByText('The AI gave no answer for 2 sites.')).toBeOnTheScreen();
  await press('Choose sites myself');
  expect(rows()).toHaveLength(4);
  door.state.mockResolvedValue({ ...OWN, stored: stored(2) });
  await press('Look again');
  expect(door.sortAgain).toHaveBeenCalledTimes(1);
  expect(screen.getByText('The AI has looked through 3 of 5 sites.')).toBeOnTheScreen();
});

test('a list that did not come is said in one line and can be asked for again', async () => {
  const { door } = await withPasswords(async () => null, { ...OWN, stored: stored() });
  door.logins.mockRejectedValueOnce(new DoorError('offline'));
  await press('Choose sites myself');
  expect(screen.getByRole('alert')).toHaveTextContent(/^No connection\./);
  await press('Try again');
  expect(rows()).toHaveLength(4);
  expect(screen.queryByRole('alert')).toBeNull();
});

test('a site the backend refuses does not hold up the others, and is said after them', async () => {
  const { door } = await withPasswords(async () => null, { ...OWN, stored: stored() });
  door.logins.mockResolvedValue(picksOf(true, false));
  door.signinSaved.mockRejectedValueOnce(new DoorError('site_stopped'));
  door.state.mockResolvedValue(withSites(on('etsy.com')));
  await press('Choose sites myself');
  await press('Pick those of mine');
  await press('Sign in to 2 sites');
  expect(door.signinSaved.mock.calls).toEqual([['hulu-ada'], ['etsy-ada']]);
  expect(screen.getByRole('alert')).toHaveTextContent('This site is paused.');
  expect(screen.getByText(/^If etsy\.com's own sign-in page opens/)).toBeOnTheScreen();
});

test('"Sign in again" asks for the site alone: the backend knows whether a login is stored for it', async () => {
  const { door } = await withPasswords(async () => null, withSites(on('hulu.com', { status: 'needs_sign_in' }), on('etsy.com', { status: 'signin_retry', loginSaved: false })));
  await press('Sign in to hulu.com again');
  await press('Try etsy.com again');
  await press('Connect eBay');
  expect(door.connect.mock.calls).toEqual([['hulu.com'], ['etsy.com'], ['ebay']]);
  expect(door.signinSaved).not.toHaveBeenCalled();
});

test('what is no password file, has no login for a site, or cannot be read or stored is said in one line', async () => {
  const { door, pick } = await withPasswords(async () => null);
  await press('Choose password file'); // closed: nothing to say
  expect(screen.queryByRole('alert')).toBeNull();
  for (const [file, line] of [
    [async () => 'Title,Date', 'That is not a password file. Choose the CSV file your browser or password manager exported.'],
    [async () => 'url,username,password\nhttps://accounts.google.com,ada,x', 'That file has no login for a site Persona can use.'],
    [async () => { throw new Error('made-up failure'); }, 'That file could not be read. Try again.'],
  ] as const) {
    pick.mockImplementationOnce(file);
    await press('Choose password file');
    expect(screen.getByRole('alert')).toHaveTextContent(line);
  }
  expect(door.putLogins).not.toHaveBeenCalled();
  pick.mockResolvedValue(PASSWORDS);
  for (const [code, line] of [
    ['unknown', /^Your logins could not all be stored just now\./], ['offline', /^No connection\./], ['google_first', /^Connect Google first\.$/],
  ] as const) {
    door.putLogins.mockRejectedValueOnce(new DoorError(code));
    await press('Choose password file');
    expect(screen.getByRole('alert')).toHaveTextContent(line);
  }
  expect(door.signinSaved).not.toHaveBeenCalled();
});

test('a backend that stores no logins yet is offered none', async () => {
  const { stored: _none, ...before } = OWN;
  await withPasswords(async () => PASSWORDS, before);
  expect(screen.queryByRole('button', { name: 'Choose password file' })).toBeNull();
});

test('without Google no file can be chosen, and the card says what comes first', async () => {
  const { pick } = await withPasswords(async () => PASSWORDS, { ...OWN, google: { status: 'not_connected', email: null } });
  expect(screen.getByRole('button', { name: 'Choose password file' })).toBeDisabled();
  expect(screen.getAllByText('Connect Google first.')).not.toHaveLength(0);
  await press('Choose password file');
  expect(pick).not.toHaveBeenCalled();
});

test('two pages do not open over each other', async () => {
  jest.useFakeTimers();
  const { door, signIn } = await withPasswords(async () => null, { ...OWN, stored: stored() });
  const page = { viewWanted: true };
  door.state.mockResolvedValue(withSites(on('hulu.com', page), on('etsy.com', page)));
  door.logins.mockResolvedValue(picksOf(true, false));
  await press('Choose sites myself');
  await press('Pick those of mine');
  await press('Sign in to 2 sites');
  // The first page was opened and closed, for a code perhaps: the second waits for the user.
  await act(async () => {
    await jest.advanceTimersByTimeAsync(15_000);
  });
  expect(signIn.mock.calls).toEqual([['hulu.com']]);
  door.state.mockResolvedValue(withSites(on('hulu.com', { status: 'signed_in' }), on('etsy.com', page)));
  await act(async () => {
    await jest.advanceTimersByTimeAsync(5_000);
  });
  expect(signIn.mock.calls).toEqual([['hulu.com'], ['etsy.com']]);
});

test('a page that no longer waits is said in one line', async () => {
  const { door, ended } = setUp(PAGE_WAITS);
  const signIn = jest.fn(async (_site: string): Promise<State> => {
    throw new DoorError('signin_page_gone');
  });
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} signInOnSite={signIn} />);
  await fireEvent.press(screen.getByRole('button', { name: 'Open eBay' }));
  expect(screen.getByRole('alert')).toHaveTextContent('That sign-in page is no longer open. Ask for the sign-in again.');
});

test('no page is offered for a paused site, one whose sign-in is not running, or with nothing to open it', async () => {
  const sites = [
    { site: 'ebay', status: 'signed_in' as const, paused: false, viewWanted: true },
    { site: 'walmart', status: 'new' as const, paused: true, viewWanted: true },
    { site: 'target', status: 'new' as const, paused: false },
  ];
  const signIn = jest.fn(async (_site: string): Promise<State> => SETTLED);
  const first = setUp({ ...SETTLED, sites });
  const shown = await render(<Home door={first.door} onSessionEnded={first.ended} connectGoogle={google} connectBank={bank} signInOnSite={signIn} />);
  expect(screen.queryByText(/^Sign in to /)).toBeNull();
  await shown.unmount();
  const second = setUp(PAGE_WAITS);
  await render(<Home door={second.door} onSessionEnded={second.ended} connectGoogle={google} connectBank={bank} />);
  expect(screen.queryByRole('button', { name: 'Open eBay' })).toBeNull();
});

test('no box for a site that is paused or whose sign-in is not running', async () => {
  const sites = [
    { site: 'ebay', status: 'signed_in' as const, paused: false, codeWanted: true },
    { site: 'walmart', status: 'new' as const, paused: true, codeWanted: true },
    { site: 'target', status: 'new' as const, paused: false },
  ];
  const { door, ended } = setUp({ ...SETTLED, sites });
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  expect(screen.queryByText(/sent you a code/)).toBeNull();
  expect(screen.queryByRole('button', { name: 'Send code' })).toBeNull();
});

test('a dream can be skipped on a test account only', async () => {
  // An ordinary account: the dreaming screen offers nothing to tap.
  const plain = setUp(DREAMING);
  const first = await render(<Home door={plain.door} onSessionEnded={plain.ended} connectGoogle={google} connectBank={bank} />);
  expect(screen.getByText('Dreaming')).toBeOnTheScreen();
  expect(screen.queryByRole('button', { name: 'Skip dreaming' })).toBeNull();
  await first.unmount();
  // A test account: one button, and a tap asks the backend to end the dream.
  const { door, ended } = setUp({ ...DREAMING, testing: true });
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  await fireEvent.press(screen.getByRole('button', { name: 'Skip dreaming' }));
  expect(door.skipDream).toHaveBeenCalledTimes(1);
  // The state that comes back has no open dream: the screen is the home screen again.
  expect(await screen.findByRole('button', { name: 'Start dreaming' })).toBeOnTheScreen();
  expect(screen.queryByRole('button', { name: 'Skip dreaming' })).toBeNull();
});

test('a sign-in that did not finish can be asked for again, and one that failed cannot', async () => {
  const { door, ended } = setUp({
    sites: [
      { site: 'ebay', status: 'signin_retry', paused: false },
      { site: 'walmart', status: 'signin_failed', paused: false },
      { site: 'target', status: 'needs_sign_in', paused: false },
      { site: 'bestbuy', status: 'signin_retry', paused: true },
    ],
    dream: null,
    name: null, google: NO_GOOGLE, bank: NO_BANK,
  });
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  expect(screen.getByText('The sign-in did not finish. You can try again.')).toBeOnTheScreen();
  expect(screen.getByText('Persona could not sign in to this site.')).toBeOnTheScreen();
  expect(screen.getByText('Persona was signed out of this site.')).toBeOnTheScreen();
  expect(screen.queryByText('Signing in again from the app is not built yet.')).toBeNull();
  // Four buttons besides the dream's: Google's, the bank's, the retry of the one site that may be retried,
  // and the new sign-in of the site Persona was signed out of.
  expect(screen.getAllByRole('button')).toHaveLength(5);
  expect(screen.getByRole('button', { name: 'Start dreaming' })).toBeDisabled();
  expect(screen.queryByRole('button', { name: /Walmart|Best Buy|^Connect (?!Google|a bank)/ })).toBeNull();
  await fireEvent.press(screen.getByRole('button', { name: 'Try eBay again' }));
  expect(door.connect).toHaveBeenCalledWith('ebay');
  expect(door.state).toHaveBeenCalledTimes(2);
  // A tap on the site Persona was signed out of asks the backend for a sign-in, as a first Connect does.
  await fireEvent.press(screen.getByRole('button', { name: 'Sign in to Target again' }));
  expect(door.connect).toHaveBeenLastCalledWith('target');
  expect(door.state).toHaveBeenCalledTimes(3);
});

test('before the first reply the screen only waits: it does not say there is no dream, and offers nothing to tap', async () => {
  const { door, ended } = setUp();
  const first = held(door);
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  expect(screen.getByText('Persona')).toBeOnTheScreen();
  expect(screen.getByLabelText('Loading')).toBeOnTheScreen();
  expect(screen.queryByText('No dream yet')).toBeNull();
  expect(screen.queryByText('Your Sites')).toBeNull();
  expect(screen.queryByRole('button')).toBeNull();
  expect(screen.queryByRole('alert')).toBeNull();
  // One spinner, not two: the pull's own stays away during the first read.
  expect(pulling()).toBe(false);
  await first.answer(RESTING);
  expect(screen.queryByLabelText('Loading')).toBeNull();
  expect(screen.getByText('No dream yet')).toBeOnTheScreen();
  expect(screen.getByRole('button', { name: 'Start dreaming' })).toBeEnabled();
  expect(door.state).toHaveBeenCalledTimes(1);
});

test('the screen waits from its very first frame: no button is drawn before the read has begun', async () => {
  const drawn = jest.spyOn(ui, 'Button');
  const { door, ended } = setUp();
  const first = held(door);
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  expect(screen.getByLabelText('Loading')).toBeOnTheScreen();
  expect(drawn).not.toHaveBeenCalled();
  await first.answer(RESTING);
  expect(drawn).toHaveBeenCalled();
});

test('a screen opened while a dream runs goes from waiting to the light, with no dream card between', async () => {
  const { door, ended } = setUp();
  const first = held(door);
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  expect(screen.getByLabelText('Loading')).toBeOnTheScreen();
  expect(screen.queryByText('No dream yet')).toBeNull();
  await first.answer(DREAMING);
  expect(screen.getByTestId('orb')).toBeOnTheScreen();
  expect(screen.queryByLabelText('Loading')).toBeNull();
});

test('a first read that failed shows the error and a way to try again, which reads again and shows the sites', async () => {
  const { door, ended } = setUp(new DoorError('offline'));
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  expect(screen.getByRole('alert')).toHaveTextContent('No connection. Check the internet and try again.');
  expect(door.state).toHaveBeenCalledTimes(1);
  // While the second read runs the screen waits again, and the old error is gone.
  const second = held(door);
  await fireEvent.press(screen.getByRole('button', { name: 'Try again' }));
  expect(door.state).toHaveBeenCalledTimes(2);
  expect(screen.getByLabelText('Loading')).toBeOnTheScreen();
  expect(screen.queryByRole('alert')).toBeNull();
  expect(screen.queryByRole('button')).toBeNull();
  expect(pulling()).toBe(false);
  await second.answer(RESTING);
  expect(screen.getByText('Amazon')).toBeOnTheScreen();
  expect(screen.getByText('Your Sites')).toBeOnTheScreen();
  expect(screen.queryByRole('alert')).toBeNull();
  expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
  expect(screen.queryByLabelText('Loading')).toBeNull();
});

test('a second read that fails too leaves the error and the way to try again', async () => {
  const { door, ended } = setUp(new DoorError('offline'));
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  await fireEvent.press(screen.getByRole('button', { name: 'Try again' }));
  expect(door.state).toHaveBeenCalledTimes(2);
  expect(screen.getByRole('alert')).toHaveTextContent('No connection. Check the internet and try again.');
  expect(screen.getByRole('button', { name: 'Try again' })).toBeEnabled();
  expect(screen.queryByText('No dream yet')).toBeNull();
});

test('with no site to connect the screen says so', async () => {
  const { door, ended } = setUp({ sites: [], dream: null, name: null, google: NO_GOOGLE, bank: NO_BANK });
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  expect(screen.getByText('No sites yet. They come from your password file.')).toBeOnTheScreen();
  expect(screen.getByRole('button', { name: 'Start dreaming' })).toBeDisabled();
});

test('the lines under the light are centred, so that one that wraps does not sit to the left', async () => {
  const { door, ended } = setUp(DREAMING);
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  for (const line of ['Dreaming', 'Starting in a minute or two.', 'You can close the app.']) {
    expect(screen.getByText(line)).toHaveStyle({ textAlign: 'center' });
  }
});

test('an error while a dream runs is shown under what was read, and the light stays', async () => {
  const { door, ended } = setUp(DREAMING);
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  door.state.mockRejectedValueOnce(new DoorError('offline'));
  await act(async () => screen.getByTestId('home').props.refreshControl.props.onRefresh());
  expect(screen.getByRole('alert')).toHaveTextContent('No connection. Check the internet and try again.');
  expect(screen.getByTestId('orb')).toBeOnTheScreen();
  expect(screen.getByText('Dreaming')).toBeOnTheScreen();
  expect(screen.queryByRole('button')).toBeNull();
  // The light first, then the three lines, then the error: it does not push the light down.
  expect(inside(screen.getByTestId('orb').parent!)).toEqual([
    'orb',
    'Dreaming',
    'Starting in a minute or two.',
    'You can close the app.',
    'No connection. Check the internet and try again.',
  ]);
});

test('a screen reader is told once when a dream starts, and not again at every look', async () => {
  jest.useFakeTimers();
  const { door, ended } = setUp();
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  expect(said).not.toHaveBeenCalled();
  await fireEvent.press(screen.getByRole('button', { name: 'Start dreaming' }));
  expect(screen.getByTestId('orb')).toBeOnTheScreen();
  expect(said.mock.calls).toEqual([['Dreaming']]);
  // Queued, so that it is not lost while the focus leaves the button that is gone.
  expect(queued.mock.calls).toEqual([['Dreaming', { queue: true }]]);
  door.state.mockImplementation(async () => ({ ...DREAMING, dream: { ...DREAMING.dream!, sites: 2, sitesRead: 1 } }));
  await act(async () => {
    jest.advanceTimersByTime(91_000);
  });
  expect(door.state).toHaveBeenCalledTimes(4);
  expect(screen.getByText('Reading your sites.')).toBeOnTheScreen();
  expect(said.mock.calls).toEqual([['Dreaming']]);
});

test('a screen opened while a dream runs tells a screen reader so, once', async () => {
  jest.useFakeTimers();
  const { door, ended } = setUp(DREAMING);
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  await act(async () => {
    jest.advanceTimersByTime(61_000);
  });
  expect(said.mock.calls).toEqual([['Dreaming']]);
});

test('an error is said to a screen reader, on the resting screen and on the dreaming one', async () => {
  const { door, ended } = setUp();
  door.startDream.mockRejectedValueOnce(new DoorError('one_dream_a_day'));
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  await fireEvent.press(screen.getByRole('button', { name: 'Start dreaming' }));
  expect(said.mock.calls).toEqual([['One dream a day. The next can start 24 hours after the last one began.']]);
  await fireEvent.press(screen.getByRole('button', { name: 'Start dreaming' }));
  door.state.mockRejectedValueOnce(new DoorError('offline'));
  await act(async () => screen.getByTestId('home').props.refreshControl.props.onRefresh());
  expect(said.mock.calls.map(([text]) => text)).toEqual([
    'One dream a day. The next can start 24 hours after the last one began.',
    'Dreaming',
    'No connection. Check the internet and try again.',
  ]);
});

test('the light is on the resting screen too, small, above what the last dream did', async () => {
  const { door, ended } = setUp();
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  expect(screen.getByTestId('orb')).toHaveStyle({ width: 148, height: 148 });
  // The dream's two lines sit under it, in the middle.
  expect(screen.getByText('No dream yet')).toHaveStyle({ ...type.heading, fontWeight: '700', textAlign: 'center' });
  expect(screen.getByText('No dream yet').parent).toHaveStyle({ alignItems: 'center' });
  // A dream makes the light the whole screen.
  await fireEvent.press(screen.getByRole('button', { name: 'Start dreaming' }));
  expect(screen.getByTestId('orb')).toHaveStyle({ width: 280, height: 280 });
});

test('the titles are headings, and a site is read with its status as one thing', async () => {
  const { door, ended } = setUp();
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  expect(screen.getAllByRole('header').map((heading) => heading.props.children)).toEqual(['Persona', 'Your Accounts', 'Your Sites']);
  // Name and status share one stop. The card itself is not one, or its button could not be reached.
  const dream = screen.getByText('No dream yet').parent!;
  expect(dream.props.accessible).toBe(true);
  expect(inside(dream)).toEqual([
    'No dream yet',
    'In a dream, Persona reads your calendar, your receipts and your accounts to learn how you do things. You do nothing.',
  ]);
  // In a row the button stands between the two lines, so the name says both and the
  // status is no stop of its own.
  for (const [name, status] of [['Amazon', 'Signed in'], ['eBay', 'Not connected']]) {
    expect(screen.getByText(name)).toHaveProp('accessibilityLabel', `${name}. ${status}`);
    expect(screen.getByText(status)).toHaveProp('accessible', false);
  }
  expect(screen.getByRole('button', { name: 'Connect eBay' })).toBeEnabled();
  await fireEvent.press(screen.getByRole('button', { name: 'Start dreaming' }));
  expect(screen.getAllByRole('header').map((heading) => heading.props.children)).toEqual(['Dreaming']);
});

test('the cards come in softly when the first state arrives, and the light more slowly when a dream starts', async () => {
  const timing = jest.spyOn(Animated, 'timing');
  /** How long each fade started so far takes. */
  const fades = () => timing.mock.calls.map(([, config]) => config.duration);
  const { door, ended } = setUp();
  const first = held(door);
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  expect(fades()).toEqual([]);
  await first.answer(RESTING);
  expect(fades()).toEqual([250]);
  // A pull that brings the same screen back does not fade it in again.
  await act(async () => screen.getByTestId('home').props.refreshControl.props.onRefresh());
  expect(door.state).toHaveBeenCalledTimes(2);
  expect(fades()).toEqual([250]);
  await fireEvent.press(screen.getByRole('button', { name: 'Start dreaming' }));
  expect(fades()).toEqual([250, 600]);
  // The dream ends: the cards come back the way they first came.
  door.state.mockResolvedValueOnce({ ...RESTING, dream: { status: 'finished', startedAt: null, finishedAt: null, sites: 1, sitesRead: 1, itemsKept: 0, reads: [], kept: null } });
  await act(async () => screen.getByTestId('home').props.refreshControl.props.onRefresh());
  expect(screen.getByText('Last dream finished')).toBeOnTheScreen();
  expect(fades()).toEqual([250, 600, 250]);
});

// -- Google (step Z) ---------------------------------------------------------------------

describe('Google', () => {
  // The base state has Google connected (no dream starts without it): these start without.
  const UNCONNECTED: State = { ...RESTING, google: NO_GOOGLE };
  beforeEach(() => google.mockReset());

  test('an account that is not connected has its own card and button', async () => {
    const { door, ended } = setUp(UNCONNECTED);
    await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
    expect(screen.getByText('Google')).toBeOnTheScreen();
    expect(screen.getByText('Not connected. Google will ask to let Persona read your calendar and your mail.')).toBeOnTheScreen();
    expect(screen.getByRole('button', { name: 'Connect Google' })).toBeEnabled();
  });

  test('a tap runs one sign-in and then reads the state again', async () => {
    const { door, ended } = setUp(UNCONNECTED);
    google.mockResolvedValueOnce('connected');
    await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
    door.state.mockResolvedValueOnce({ ...RESTING, google: { status: 'connected', email: 'ada@example.com' } });
    await fireEvent.press(screen.getByRole('button', { name: 'Connect Google' }));
    expect(google).toHaveBeenCalledTimes(1);
    expect(door.state).toHaveBeenCalledTimes(2);
    expect(screen.getByText('Connected as ada@example.com.')).toBeOnTheScreen();
    expect(screen.queryByRole('button', { name: /Google/ })).toBeNull();
  });

  test('a user who closed the browser is told nothing, and one whose sign-in failed is told once', async () => {
    const { door, ended } = setUp(UNCONNECTED);
    google.mockResolvedValueOnce('cancelled');
    await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
    await fireEvent.press(screen.getByRole('button', { name: 'Connect Google' }));
    expect(screen.queryByText('Google did not connect. Try again.')).toBeNull();
    expect(door.state).toHaveBeenCalledTimes(2);

    google.mockResolvedValueOnce('failed');
    await fireEvent.press(screen.getByRole('button', { name: 'Connect Google' }));
    expect(screen.getByText('Google did not connect. Try again.')).toBeOnTheScreen();
    expect(screen.getByRole('button', { name: 'Connect Google' })).toBeEnabled();
  });

  test('an account Google no longer takes asks to be connected again', async () => {
    const { door, ended } = setUp({ ...RESTING, google: { status: 'needs_sign_in', email: 'ada@example.com' } });
    await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
    expect(screen.getByRole('button', { name: 'Connect Google again' })).toBeEnabled();
  });

  test('what the door refuses during a sign-in is said in the app\u2019s own words', async () => {
    const { door, ended } = setUp(UNCONNECTED);
    google.mockRejectedValueOnce(new DoorError('offline'));
    await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
    await fireEvent.press(screen.getByRole('button', { name: 'Connect Google' }));
    expect(screen.getByText('No connection. Check the internet and try again.')).toBeOnTheScreen();
  });
});

test('the bank card says what is true, and a tap runs one try and shows what the backend tells then', async () => {
  const { door, ended } = setUp(SETTLED);
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  expect(screen.getByText(/You pick your bank and sign in on a page made by Plaid/)).toBeOnTheScreen();
  bank.mockResolvedValueOnce({ ...SETTLED, bank: { status: 'connected', name: 'First Platypus Bank' } });
  await fireEvent.press(screen.getByRole('button', { name: 'Connect a bank' }));
  expect(bank).toHaveBeenCalledTimes(1);
  expect(await screen.findByText('Connected to First Platypus Bank.')).toBeOnTheScreen();
  expect(screen.queryByRole('button', { name: 'Connect a bank' })).toBeNull();
});

test('a bank that did not connect is said in one line', async () => {
  const { door, ended } = setUp(SETTLED);
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} />);
  bank.mockRejectedValueOnce(new DoorError('bank_failed'));
  await fireEvent.press(screen.getByRole('button', { name: 'Connect a bank' }));
  expect(await screen.findByText('The bank did not connect. Try again.')).toBeOnTheScreen();
});

// -- GitHub (step GH) --------------------------------------------------------------------

const NO_GITHUB = { status: 'not_connected', login: null } as const;

test('the GitHub row says what is true, and a tap runs one sign-in and shows what the backend tells then', async () => {
  const github = jest.fn(async (): Promise<State> => ({ ...SETTLED, github: { status: 'connected', login: 'made-up-login' } }));
  const { door, ended } = setUp({ ...SETTLED, github: NO_GITHUB });
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} connectGithub={github} />);
  expect(screen.getByText(/You sign in on GitHub\u2019s own page/)).toBeOnTheScreen();
  await fireEvent.press(screen.getByRole('button', { name: 'Connect GitHub' }));
  expect(github).toHaveBeenCalledTimes(1);
  expect(await screen.findByText('Connected as made-up-login.')).toBeOnTheScreen();
  expect(screen.queryByRole('button', { name: /GitHub/ })).toBeNull();
});

test('a GitHub sign-in that did not go through is said in one line', async () => {
  const github = jest.fn(async (): Promise<State> => {
    throw new DoorError('github_failed');
  });
  const { door, ended } = setUp({ ...SETTLED, github: NO_GITHUB });
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} connectGithub={github} />);
  await fireEvent.press(screen.getByRole('button', { name: 'Connect GitHub' }));
  expect(await screen.findByText('GitHub did not connect. Try again.')).toBeOnTheScreen();
});

test('with a backend that does not know GitHub yet, the app offers none', async () => {
  const { door, ended } = setUp(SETTLED);
  await render(<Home door={door} onSessionEnded={ended} connectGoogle={google} connectBank={bank} connectGithub={async () => SETTLED} />);
  expect(screen.getByText('Bank')).toBeOnTheScreen();
  expect(screen.queryByText('GitHub')).toBeNull();
});
