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
const DREAMING: State = { ...NO_DREAM, dream: { status: 'open', startedAt: null, finishedAt: null, sites: 1, sitesRead: 0, itemsKept: 0, reads: [], kept: null } };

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

test('the person picks the model from a list in the field, and the pick goes with the next message', async () => {
  const { Holder, door, kept } = setUp();
  await render(<Holder />);
  await screen.findByLabelText('Message');
  // The field names the model in use. The list is put away until it is asked for.
  const chip = () => screen.getByRole('button', { name: /^Model: / });
  expect(chip()).toBeCollapsed();
  expect(screen.getByRole('button', { name: 'Model: DeepSeek' })).toBeOnTheScreen();
  expect(screen.queryByTestId('model-menu')).toBeNull();
  expect(screen.queryByRole('radio')).toBeNull();
  await fireEvent.press(chip());
  expect(chip()).toBeExpanded();
  expect(screen.getAllByRole('menuitem')).toHaveLength(CHAT_MODELS.length);
  expect(screen.getByRole('menuitem', { name: 'DeepSeek' })).toBeSelected();
  expect(screen.getByRole('menuitem', { name: 'Kimi' })).not.toBeSelected();
  // A pick puts the list away and shows in the field.
  await fireEvent.press(screen.getByRole('menuitem', { name: 'Kimi' }));
  expect(screen.queryByTestId('model-menu')).toBeNull();
  expect(screen.getByRole('button', { name: 'Model: Kimi' })).toBeOnTheScreen();
  expect(kept.model).toBe('kimi-k3-1-pro');
  await say('hi');
  expect(door.chat).toHaveBeenCalledWith('hi', [], 'kimi-k3-1-pro');
  await fireEvent.press(chip());
  expect(screen.getByRole('menuitem', { name: 'Kimi' })).toBeSelected();
  expect(screen.getByRole('menuitem', { name: 'DeepSeek' })).not.toBeSelected();
});

test('the list is put away by a touch elsewhere or a second touch on the model, and nothing is picked', async () => {
  const { Holder, kept } = setUp();
  await render(<Holder />);
  await screen.findByLabelText('Message');
  const chip = () => screen.getByRole('button', { name: /^Model: / });
  await fireEvent.press(chip());
  expect(screen.getByTestId('model-menu')).toBeOnTheScreen();
  await fireEvent.press(screen.getByTestId('model-scrim', { includeHiddenElements: true }));
  expect(screen.queryByTestId('model-menu')).toBeNull();
  expect(screen.queryByTestId('model-scrim', { includeHiddenElements: true })).toBeNull();
  await fireEvent.press(chip());
  await fireEvent.press(chip());
  expect(screen.queryByTestId('model-menu')).toBeNull();
  // Picking the one in use puts it away too.
  await fireEvent.press(chip());
  await fireEvent.press(screen.getByRole('menuitem', { name: 'DeepSeek' }));
  expect(screen.queryByTestId('model-menu')).toBeNull();
  expect(kept.model).toBe(CHAT_MODELS[0].id);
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

test('the model in the field is as tall and round as the send button, and its list grows out of it', async () => {
  const spring = jest.spyOn(Animated, 'spring');
  const { Holder } = setUp();
  await render(<Holder />);
  await screen.findByLabelText('Message');
  const chip = screen.getByRole('button', { name: 'Model: DeepSeek' });
  expect(look(chip)).toMatchObject({ height: 36, borderRadius: 18, flexDirection: 'row', alignItems: 'center' });
  expect(look(screen.getByText('DeepSeek'))).toMatchObject({ ...type.small, color: colors.text, fontWeight: '600' });
  // It comes before the words in the field.
  const row = chip.parent!;
  expect(row.children[0]).toBe(chip);
  expect(spring).not.toHaveBeenCalled();
  await fireEvent.press(chip);
  // The list springs up from the field's left end.
  expect(spring.mock.calls.at(-1)?.[1]).toMatchObject({ toValue: 1, useNativeDriver: true });
  const menu = screen.getByTestId('model-menu');
  let place = menu.parent!;
  while (look(place).transformOrigin === undefined) place = place.parent!;
  expect(look(place)).toMatchObject({ alignSelf: 'flex-start', transformOrigin: 'left bottom' });
  // Each row is Apple's 44 high, and the one in use has the tick.
  for (const item of screen.getAllByRole('menuitem')) expect(look(item)).toMatchObject({ minHeight: 44 });
  const ticks = (name: string) => screen.getByRole('menuitem', { name }).children.length;
  expect(ticks('DeepSeek')).toBe(2);
  expect(ticks('Kimi')).toBe(1);
  spring.mockRestore();
});
