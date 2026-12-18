import { act, fireEvent, render, screen } from '@testing-library/react-native';
import { useState } from 'react';

import { Animated, StyleSheet } from 'react-native';

import { DoorError, type State } from '../src/door';
import { Chat, type ChatLine } from '../src/screens/Chat';
import { colors, radius, type } from '../src/theme';
import { CHAT_GREETING, CHAT_LOCKED, CHAT_MODELS, CHAT_NOTED } from '../src/words';

const NO_DREAM: State = {
  sites: [],
  dream: null,
  name: null,
  google: { status: 'not_connected', email: null },
  bank: { status: 'not_connected', name: null },
};
const DREAMING: State = { ...NO_DREAM, dream: { status: 'open', startedAt: null, finishedAt: null, sites: 1, sitesRead: 0, itemsKept: 0 } };

function setUp(state: State | DoorError = DREAMING) {
  const door = {
    state: jest.fn(async () => {
      if (state instanceof DoorError) throw state;
      return state;
    }),
    chat: jest.fn(async (_message: string, _history: unknown[], _model?: string) => ({ reply: 'Good habit.', model: 'deepseek-v4-1-flash', noted: 0 })),
  };
  const ended = jest.fn();
  const kept: { lines: ChatLine[]; model: string } = { lines: [], model: CHAT_MODELS[0].id };
  function Holder() {
    const [lines, setLines] = useState<ChatLine[]>([]);
    const [model, setModel] = useState(CHAT_MODELS[0].id);
    kept.lines = lines;
    kept.model = model;
    return <Chat door={door} lines={lines} onLines={setLines} model={model} onModel={setModel} onSessionEnded={ended} />;
  }
  return { door, ended, kept, Holder };
}

async function say(text: string) {
  await fireEvent.changeText(screen.getByLabelText('Message'), text);
  await fireEvent.press(screen.getByRole('button', { name: 'Send' }));
}

test('the chat is closed until a dream has started', async () => {
  const { Holder, door } = setUp(NO_DREAM);
  await render(<Holder />);
  expect(screen.getByText(CHAT_LOCKED)).toBeOnTheScreen();
  expect(screen.queryByLabelText('Message')).toBeNull();
  expect(door.chat).not.toHaveBeenCalled();
});

test('once a dream has started it greets, takes a message and shows the answer', async () => {
  const { Holder, door, kept } = setUp();
  await render(<Holder />);
  expect(screen.getByText(CHAT_GREETING)).toBeOnTheScreen();
  expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();
  await say('  I run every morning  ');
  expect(door.chat).toHaveBeenCalledWith('I run every morning', [], CHAT_MODELS[0].id);
  expect(screen.getByText('I run every morning')).toBeOnTheScreen();
  expect(screen.getByText('Good habit.')).toBeOnTheScreen();
  expect(screen.queryByText(CHAT_NOTED)).toBeNull();
  expect(screen.getByLabelText('Message').props.value).toBe('');
  // The next message goes with the conversation so far, and nothing but roles and texts.
  door.chat.mockResolvedValueOnce({ reply: 'Noted that.', model: 'deepseek-v4-1-flash', noted: 1 });
  await say('I have asthma');
  expect(door.chat).toHaveBeenLastCalledWith(
    'I have asthma',
    [
      { role: 'user', text: 'I run every morning' },
      { role: 'assistant', text: 'Good habit.' },
    ],
    CHAT_MODELS[0].id,
  );
  expect(screen.getByText(CHAT_NOTED)).toBeOnTheScreen();
  expect(kept.lines).toHaveLength(4);
});

test('the person picks the model, and the pick goes with the next message', async () => {
  const { Holder, door, kept } = setUp();
  await render(<Holder />);
  expect(screen.getByRole('radio', { name: 'DeepSeek' })).toBeSelected();
  await fireEvent.press(screen.getByRole('radio', { name: 'Kimi' }));
  expect(screen.getByRole('radio', { name: 'Kimi' })).toBeSelected();
  expect(screen.getByRole('radio', { name: 'DeepSeek' })).not.toBeSelected();
  expect(kept.model).toBe('kimi-k3-1-pro');
  await say('hi');
  expect(door.chat).toHaveBeenCalledWith('hi', [], 'kimi-k3-1-pro');
});

test('a message that got no answer goes back into the box and the reason is said', async () => {
  const { Holder, door, kept, ended } = setUp();
  await render(<Holder />);
  door.chat.mockRejectedValueOnce(new DoorError('chat_cap_reached'));
  await say('hello there');
  expect(screen.getByText('That is all the chat can do today. It opens again tomorrow.')).toBeOnTheScreen();
  expect(screen.getByLabelText('Message').props.value).toBe('hello there');
  expect(kept.lines).toEqual([]);
  door.chat.mockRejectedValueOnce(new DoorError('offline'));
  await fireEvent.press(screen.getByRole('button', { name: 'Send' }));
  expect(screen.getByText('No connection. Check the internet and try again.')).toBeOnTheScreen();
  expect(ended).not.toHaveBeenCalled();
  // A session the backend did not take is for the app to look into.
  door.chat.mockRejectedValueOnce(new DoorError('sign_in_first'));
  await fireEvent.press(screen.getByRole('button', { name: 'Send' }));
  expect(ended).toHaveBeenCalledTimes(1);
});

test('a backend that says there is no dream yet closes the chat again', async () => {
  const { Holder, door } = setUp();
  await render(<Holder />);
  door.chat.mockRejectedValueOnce(new DoorError('no_dream_yet'));
  await say('hi');
  expect(screen.getByText(CHAT_LOCKED)).toBeOnTheScreen();
  expect(screen.queryByLabelText('Message')).toBeNull();
});

test('a state that could not be read says so and asks nothing of the chat', async () => {
  const { Holder, door, ended } = setUp(new DoorError('sign_in_first'));
  await render(<Holder />);
  await act(async () => {});
  expect(screen.getByText('Persona could not confirm your account. Try again.')).toBeOnTheScreen();
  expect(ended).toHaveBeenCalledTimes(1);
  expect(door.chat).not.toHaveBeenCalled();
});

/** The styles an element ends up with, as one object. */
const look = (element: { props: { style?: unknown } }) => {
  const style = element.props.style;
  return StyleSheet.flatten((typeof style === 'function' ? style({ pressed: false }) : style) as never) as Record<string, unknown>;
};

test('the send button is round, grey with nothing to send and the one filled thing when there is', async () => {
  const { Holder } = setUp();
  await render(<Holder />);
  await screen.findByLabelText('Message');
  const send = () => screen.getByRole('button', { name: 'Send' });
  expect(send()).toBeDisabled();
  expect(look(send())).toMatchObject({ width: 36, height: 36, borderRadius: 18, backgroundColor: colors.fill });
  // 36 across and 6 more each way: Apple's 44, and then some.
  expect(send()).toHaveProp('hitSlop', 6);
  await fireEvent.changeText(screen.getByLabelText('Message'), '  ');
  expect(send()).toBeDisabled();
  await fireEvent.changeText(screen.getByLabelText('Message'), 'I run on Sundays.');
  expect(send()).toBeEnabled();
  expect(look(send())).toMatchObject({ backgroundColor: colors.accent });
});

test('the person\'s words stand in a bubble and Persona\'s are plain text', async () => {
  const { Holder } = setUp();
  await render(<Holder />);
  await screen.findByLabelText('Message');
  await say('I run on Sundays.');
  await screen.findByText('Good habit.');
  expect(look(screen.getByText('I run on Sundays.'))).toMatchObject({ ...type.lead, backgroundColor: colors.raised, borderRadius: radius.bubble });
  for (const words of [CHAT_GREETING, 'Good habit.']) {
    expect(look(screen.getByText(words))).toMatchObject({ ...type.lead, color: colors.text });
    expect(look(screen.getByText(words)).backgroundColor).toBeUndefined();
  }
});

test('a lighter piece slides under the model the person picked', async () => {
  const spring = jest.spyOn(Animated, 'spring');
  const { Holder } = setUp();
  await render(<Holder />);
  await screen.findByLabelText('Message');
  const radios = screen.getAllByRole('radio');
  expect(radios).toHaveLength(CHAT_MODELS.length);
  // Until the switch knows how wide it is there is no piece to place.
  expect(screen.queryByTestId('model-thumb', { includeHiddenElements: true })).toBeNull();
  await fireEvent(screen.getByLabelText('Model'), 'layout', { nativeEvent: { layout: { width: 300, height: 36, x: 0, y: 0 } } });
  const thumb = screen.getByTestId('model-thumb', { includeHiddenElements: true });
  // Three equal pieces with a small gap between: (300 + 4) / 3 each step, less the gap.
  expect(look(thumb)).toMatchObject({ position: 'absolute', backgroundColor: 'rgba(255, 255, 255, 0.16)' });
  expect(look(thumb).width).toBeCloseTo((300 + 4) / 3 - 4);
  expect(thumb).toHaveProp('pointerEvents', 'none');
  expect(spring.mock.calls.at(-1)?.[1]).toMatchObject({ toValue: 0, useNativeDriver: true });
  await fireEvent.press(radios[1]);
  expect(spring.mock.calls.at(-1)?.[1]).toMatchObject({ toValue: 1, useNativeDriver: true });
  expect(screen.getAllByRole('radio')[1]).toBeSelected();
  spring.mockRestore();
});
