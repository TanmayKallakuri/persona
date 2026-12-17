import { useEffect, useRef, useState, type ElementRef } from 'react';
import { KeyboardAvoidingView, Platform, Pressable, ScrollView, StyleSheet, Text, TextInput, View } from 'react-native';

import { DoorError, MAX_MESSAGE, type ChatTurn, type Door } from '../door';
import { colors, CONTROL_HEIGHT, radius, space, type } from '../theme';
import { Button, Problem, Waiting } from '../ui';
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

  return (
    <KeyboardAvoidingView style={styles.screen} behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
      <View accessibilityRole="radiogroup" accessibilityLabel="Model" style={styles.models}>
        {CHAT_MODELS.map((choice) => (
          <Pressable
            key={choice.id}
            accessibilityRole="radio"
            accessibilityState={{ selected: model === choice.id }}
            onPress={() => onModel(choice.id)}
            style={[styles.model, model === choice.id && styles.modelOn]}
          >
            <Text maxFontSizeMultiplier={2} style={[styles.modelLabel, model === choice.id && styles.modelLabelOn]}>
              {choice.name}
            </Text>
          </Pressable>
        ))}
      </View>
      <ScrollView
        ref={list}
        style={styles.grow}
        contentContainerStyle={styles.talk}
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
      <Problem text={problem} />
      <View style={styles.entry}>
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
        <Button label="Send" onPress={() => void send()} disabled={busy || typed.trim().length < 1} busy={busy} />
      </View>
    </KeyboardAvoidingView>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1 },
  grow: { flex: 1 },
  locked: { flex: 1, padding: space.l, justifyContent: 'center' },
  lockedText: { ...type.lead, color: colors.dim, textAlign: 'center' },
  models: { flexDirection: 'row', gap: space.s, paddingHorizontal: space.m, paddingTop: space.m },
  model: {
    flex: 1, minHeight: 44, alignItems: 'center', justifyContent: 'center',
    borderRadius: radius.control, borderWidth: 1, borderColor: colors.line,
  },
  modelOn: { borderColor: colors.accent },
  modelLabel: { ...type.small, color: colors.dim, fontWeight: '600' },
  modelLabelOn: { color: colors.accent },
  talk: { padding: space.m, gap: space.s },
  mineRow: { alignItems: 'flex-end' },
  theirsRow: { alignItems: 'flex-start' },
  line: { ...type.body, maxWidth: '88%', paddingVertical: space.s, paddingHorizontal: space.m, borderRadius: radius.card, overflow: 'hidden' },
  mine: { backgroundColor: colors.accent, color: colors.accentText },
  theirs: { backgroundColor: colors.card, color: colors.text, alignSelf: 'flex-start' },
  noted: { ...type.small, color: colors.dim, paddingTop: space.xs, paddingHorizontal: space.s },
  entry: { flexDirection: 'row', alignItems: 'flex-end', gap: space.s, padding: space.m, borderTopWidth: 1, borderTopColor: colors.line },
  input: {
    ...type.body, flex: 1, minHeight: CONTROL_HEIGHT, maxHeight: 140, color: colors.text, backgroundColor: colors.card,
    borderRadius: radius.control, paddingHorizontal: space.m, paddingVertical: space.s,
  },
});
