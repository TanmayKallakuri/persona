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
  // The model is picked from a small list that opens over the field.
  const chosen = CHAT_MODELS.find((choice) => choice.id === model) ?? CHAT_MODELS[0];
  const [picking, setPicking] = useState(false);
  const grown = useRef(new Animated.Value(0)).current;
  useEffect(() => {
    if (!picking) return undefined;
    grown.setValue(0);
    const grow = Animated.spring(grown, { toValue: 1, speed: 22, bounciness: 7, useNativeDriver: true });
    grow.start();
    return () => grow.stop();
  }, [grown, picking]);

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
      {/* The talk fills the screen and scrolls under the glass of the field. */}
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

      {/* A touch anywhere else puts the list away. */}
      {picking ? (
        <Pressable
          testID="model-scrim"
          accessible={false}
          importantForAccessibility="no"
          onPress={() => setPicking(false)}
          style={StyleSheet.absoluteFill}
        />
      ) : null}

      <View pointerEvents="box-none" style={[styles.foot, { bottom: fieldFoot }]}>
        <Problem text={problem} />
        {picking ? (
          <Animated.View
            style={[
              styles.menuPlace,
              { transform: [{ scale: grown.interpolate({ inputRange: [0, 1], outputRange: [0.86, 1] }) }] },
            ]}
          >
            <Glass style={styles.menu}>
              <View testID="model-menu" accessibilityRole="menu" accessibilityLabel="Model">
                {CHAT_MODELS.map((choice, index) => (
                  <Pressable
                    key={choice.id}
                    accessibilityRole="menuitem"
                    accessibilityLabel={choice.name}
                    accessibilityState={{ selected: model === choice.id }}
                    onPress={() => {
                      if (model !== choice.id) tick();
                      onModel(choice.id);
                      setPicking(false);
                    }}
                    style={({ pressed }) => [styles.choice, index > 0 && styles.choiceLine, pressed && styles.choicePressed]}
                  >
                    <Text maxFontSizeMultiplier={2} style={styles.choiceLabel}>
                      {choice.name}
                    </Text>
                    {model === choice.id ? <Icon name="checkmark" size={15} color={colors.accent} /> : null}
                  </Pressable>
                ))}
              </View>
            </Glass>
          </Animated.View>
        ) : null}
        <Glass style={styles.entry}>
          <View style={styles.entryRow} onLayout={(event) => setFieldHeight(event.nativeEvent.layout.height)}>
            <Pressable
              accessibilityRole="button"
              accessibilityLabel={`Model: ${chosen.name}`}
              accessibilityHint="Opens the list of models"
              accessibilityState={{ expanded: picking }}
              hitSlop={4}
              onPress={() => {
                tick();
                setPicking((now) => !now);
              }}
              style={({ pressed }) => [styles.chip, pressed && styles.pressed]}
            >
              <Text maxFontSizeMultiplier={1.5} numberOfLines={1} style={styles.chipLabel}>
                {chosen.name}
              </Text>
              <Icon name="chevron.up.chevron.down" size={11} color={colors.dim} />
            </Pressable>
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
const MENU_ROW = 44;

const styles = StyleSheet.create({
  screen: { flex: 1 },
  grow: { flex: 1 },
  locked: { flex: 1, padding: space.l, justifyContent: 'center' },
  lockedText: { ...type.lead, color: colors.dim, textAlign: 'center' },
  // The chosen model, inside the field, as tall and as round as the send button.
  chip: {
    height: SEND, borderRadius: SEND / 2, paddingHorizontal: 12, flexDirection: 'row', alignItems: 'center', gap: 5,
    backgroundColor: 'rgba(255, 255, 255, 0.12)',
  },
  chipLabel: { ...type.small, color: colors.text, fontWeight: '600' },
  // The list grows out of the chip: from the field's left end, upward.
  menuPlace: { alignSelf: 'flex-start', transformOrigin: 'left bottom' },
  menu: { width: 220, borderRadius: 22, overflow: 'hidden' },
  choice: { minHeight: MENU_ROW, paddingHorizontal: space.m, flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' },
  choiceLine: { borderTopWidth: StyleSheet.hairlineWidth, borderTopColor: colors.edge },
  choicePressed: { backgroundColor: 'rgba(255, 255, 255, 0.1)' },
  choiceLabel: { ...type.lead, color: colors.text },
  talk: { paddingTop: space.m, paddingHorizontal: space.m, gap: space.m },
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
    paddingLeft: space.xs, paddingTop: 7, paddingBottom: 7,
  },
  // The one filled thing on the screen.
  send: { width: SEND, height: SEND, borderRadius: SEND / 2, alignItems: 'center', justifyContent: 'center', backgroundColor: colors.accent },
  sendOff: { backgroundColor: colors.fill },
  pressed: { opacity: 0.6 },
});
