import { useEffect, useRef, useState, type ElementRef } from 'react';
import {
  ActivityIndicator, Animated, Keyboard, KeyboardAvoidingView, Platform, Pressable, ScrollView, StyleSheet, Text, TextInput, View,
} from 'react-native';

import { DoorError, MAX_MESSAGE, type ChatTurn, type Door } from '../door';
import { colors, radius, space, type } from '../theme';
import { Glass, Icon, Problem, tap, tick, useBar, Waiting } from '../ui';
import { CHAT_GREETING, CHAT_LOCKED, CHAT_MODELS, CHAT_NOTED, errorLine } from '../words';

/** One line as the screen keeps it. `noted`: the backend kept something from the message
 * this line answers. */
export type ChatLine = ChatTurn & { noted?: boolean };

/** The chat. The conversation is the app's to keep: it is handed in and handed back, so
 * it is still there after a look at another tab, and it is sent nowhere but with a
 * message. */
export function Chat(props: {
  door: Pick<Door, 'state' | 'chat'>;
  lines: ChatLine[];
  onLines: (lines: ChatLine[]) => void;
  model: string;
  onModel: (model: string) => void;
  onSessionEnded: () => void;
}) {
  const { door, lines, onLines, model, onModel } = props;
  const [open, setOpen] = useState<boolean | undefined>(undefined); // undefined: not known yet
  const [typed, setTyped] = useState('');
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const ended = useRef(props.onSessionEnded);
  ended.current = props.onSessionEnded;
  const list = useRef<ElementRef<typeof ScrollView>>(null);
  const bar = useBar();
  // The field floats over the talk, above the bar. With the keyboard up the bar is under
  // it, and the field sits on the keyboard.
  const [keys, setKeys] = useState(false);
  const [fieldHeight, setFieldHeight] = useState(FIELD);
  useEffect(() => {
    const up = Keyboard.addListener('keyboardWillShow', () => setKeys(true));
    const down = Keyboard.addListener('keyboardWillHide', () => setKeys(false));
    return () => {
      up.remove();
      down.remove();
    };
  }, []);
  const fieldFoot = keys ? space.s : bar.room - space.s;
  // The lighter piece under the chosen model slides to it.
  const chosen = Math.max(0, CHAT_MODELS.findIndex((choice) => choice.id === model));
  const [switchWidth, setSwitchWidth] = useState(0);
  const step = switchWidth > 0 ? (switchWidth + space.xs) / CHAT_MODELS.length : 0;
  const at = useRef(new Animated.Value(chosen)).current;
  useEffect(() => {
    const slide = Animated.spring(at, { toValue: chosen, speed: 18, bounciness: 6, useNativeDriver: true });
    slide.start();
    return () => slide.stop();
  }, [at, chosen]);

  // The chat opens once a dream has started.
  useEffect(() => {
    let alive = true;
    door.state().then(
      (state) => alive && setOpen(state.dream !== null),
      (error: unknown) => {
        if (!alive) return;
        const code = error instanceof DoorError ? error.code : 'unknown';
        setOpen(false);
        setProblem(errorLine(code));
        if (code === 'sign_in_first') ended.current();
      },
    );
    return () => {
      alive = false;
    };
  }, [door]);

  async function send() {
    const message = typed.trim();
    if (busy || message.length < 1) return;
    tap();
    const before = lines;
    const said: ChatLine[] = [...before, { role: 'user', text: message }];
    setBusy(true);
    setProblem(null);
    setTyped('');
    onLines(said);
    try {
      const answer = await door.chat(message, before.map(({ role, text }) => ({ role, text })), model);
      onLines([...said, { role: 'assistant', text: answer.reply, noted: answer.noted > 0 }]);
    } catch (error) {
      const code = error instanceof DoorError ? error.code : 'unknown';
      // Nothing was answered: the message goes back into the box, to send again.
      onLines(before);
      setTyped(message);
      setProblem(errorLine(code));
      if (code === 'no_dream_yet') setOpen(false);
      if (code === 'sign_in_first') ended.current();
    } finally {
      setBusy(false);
    }
  }

  if (open === undefined) return <Waiting label="Opening the chat" />;
  if (!open) {
    return (
      <View style={styles.locked}>
        <Text maxFontSizeMultiplier={3} style={styles.lockedText}>
          {problem ?? CHAT_LOCKED}
        </Text>
      </View>
    );
  }

  const empty = typed.trim().length < 1;
  return (
    <KeyboardAvoidingView style={styles.screen} behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
      {/* The talk fills the screen and scrolls under the two pieces of glass. */}
      <ScrollView
        ref={list}
        style={styles.grow}
        contentContainerStyle={[styles.talk, { paddingBottom: fieldFoot + fieldHeight + space.m }]}
        keyboardDismissMode="interactive"
        onContentSizeChange={() => list.current?.scrollToEnd({ animated: true })}
      >
        <Text maxFontSizeMultiplier={3} style={[styles.line, styles.theirs]}>
          {CHAT_GREETING}
        </Text>
        {lines.map((line, index) => (
          <View key={index} style={line.role === 'user' ? styles.mineRow : styles.theirsRow}>
            <Text maxFontSizeMultiplier={3} selectable style={[styles.line, line.role === 'user' ? styles.mine : styles.theirs]}>
              {line.text}
            </Text>
            {line.noted ? (
              <Text maxFontSizeMultiplier={3} style={styles.noted}>
                {CHAT_NOTED}
              </Text>
            ) : null}
          </View>
        ))}
        {busy ? <Waiting label="Persona is answering" /> : null}
      </ScrollView>

      <View pointerEvents="box-none" style={styles.top}>
        <Glass style={styles.models}>
          <View
            accessibilityRole="radiogroup"
            accessibilityLabel="Model"
            style={styles.modelRow}
            onLayout={(event) => setSwitchWidth(event.nativeEvent.layout.width)}
          >
            {step > 0 ? (
              <Animated.View
                testID="model-thumb"
                pointerEvents="none"
                style={[styles.thumb, { width: step - space.xs, transform: [{ translateX: Animated.multiply(at, step) }] }]}
              />
            ) : null}
            {CHAT_MODELS.map((choice) => (
              <Pressable
                key={choice.id}
                accessibilityRole="radio"
                accessibilityState={{ selected: model === choice.id }}
                onPress={() => {
                  if (model !== choice.id) tick();
                  onModel(choice.id);
                }}
                style={styles.model}
              >
                <Text maxFontSizeMultiplier={2} style={[styles.modelLabel, model === choice.id && styles.modelLabelOn]}>
                  {choice.name}
                </Text>
              </Pressable>
            ))}
          </View>
        </Glass>
      </View>

      <View pointerEvents="box-none" style={[styles.foot, { bottom: fieldFoot }]}>
        <Problem text={problem} />
        <Glass style={styles.entry}>
          <View style={styles.entryRow} onLayout={(event) => setFieldHeight(event.nativeEvent.layout.height)}>
            <TextInput
              accessibilityLabel="Message"
              value={typed}
              onChangeText={setTyped}
              editable={!busy}
              multiline
              maxLength={MAX_MESSAGE}
              placeholder="Message"
              placeholderTextColor={colors.dim}
              style={styles.input}
            />
            <Pressable
              accessibilityRole="button"
              accessibilityLabel="Send"
              accessibilityState={{ disabled: busy || empty, busy }}
              disabled={busy || empty}
              hitSlop={6}
              onPress={() => void send()}
              style={({ pressed }) => [styles.send, empty && !busy && styles.sendOff, pressed && styles.pressed]}
            >
              {busy ? (
                <ActivityIndicator color={colors.accentText} />
              ) : (
                <Icon name="arrow.up" size={17} color={empty ? colors.dim : colors.accentText} />
              )}
            </Pressable>
          </View>
        </Glass>
      </View>
    </KeyboardAvoidingView>
  );
}

// The field with one line in it, and the round button that fits inside it.
const FIELD = 48;
const SEND = 36;
const SWITCH = 44;

const styles = StyleSheet.create({
  screen: { flex: 1 },
  grow: { flex: 1 },
  locked: { flex: 1, padding: space.l, justifyContent: 'center' },
  lockedText: { ...type.lead, color: colors.dim, textAlign: 'center' },
  top: { position: 'absolute', top: space.s, left: space.m, right: space.m },
  models: { height: SWITCH, borderRadius: SWITCH / 2, padding: space.xs },
  modelRow: { flex: 1, flexDirection: 'row', gap: space.xs },
  // One inset inside the glass, so the two curves run together.
  model: { flex: 1, alignItems: 'center', justifyContent: 'center', borderRadius: (SWITCH - 2 * space.xs) / 2 },
  thumb: { position: 'absolute', left: 0, top: 0, bottom: 0, borderRadius: (SWITCH - 2 * space.xs) / 2, backgroundColor: 'rgba(255, 255, 255, 0.16)' },
  modelLabel: { ...type.small, color: colors.dim, fontWeight: '600' },
  modelLabelOn: { color: colors.text },
  talk: { paddingTop: space.s + SWITCH + space.m, paddingHorizontal: space.m, gap: space.m },
  mineRow: { alignItems: 'flex-end' },
  theirsRow: { alignItems: 'flex-start' },
  line: { ...type.lead },
  // The person's own words stand in a bubble. Persona's are plain text on the page.
  mine: {
    maxWidth: '82%', paddingVertical: 9, paddingHorizontal: 14, borderRadius: radius.bubble, borderCurve: 'continuous',
    overflow: 'hidden', backgroundColor: colors.raised, color: colors.text,
  },
  theirs: { color: colors.text, alignSelf: 'flex-start', paddingHorizontal: space.xs },
  noted: { ...type.small, color: colors.dim, paddingTop: space.xs, paddingHorizontal: space.xs },
  foot: { position: 'absolute', left: space.m, right: space.m, gap: space.s },
  entry: { borderRadius: FIELD / 2 },
  entryRow: { flexDirection: 'row', alignItems: 'flex-end', minHeight: FIELD, padding: (FIELD - SEND) / 2, gap: space.s },
  input: {
    ...type.lead, flex: 1, minHeight: SEND, maxHeight: 132, color: colors.text,
    paddingLeft: space.m - (FIELD - SEND) / 2, paddingTop: 7, paddingBottom: 7,
  },
  // The one filled thing on the screen.
  send: { width: SEND, height: SEND, borderRadius: SEND / 2, alignItems: 'center', justifyContent: 'center', backgroundColor: colors.accent },
  sendOff: { backgroundColor: colors.fill },
  pressed: { opacity: 0.6 },
});
