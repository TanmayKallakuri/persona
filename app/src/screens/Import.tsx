import { useState } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';

import type { Site } from '../door';
import { loginsFrom, type Chosen, type FromFile } from '../logins';
import { colors, CONTROL_HEIGHT, radius, space, type } from '../theme';
import { Button, Card, Icon, Problem, tick } from '../ui';
import { connectLabel, IMPORT, importLabel, noneFoundLine, othersLine, siteName, statusLine } from '../words';

/** The password file (step CI): the user picks it, sees which of their logins are for a site
 * Persona can read, and picks those to sign in with. No password is ever on the screen. */
export function Import({ sites, busy, disabled, pick, onSignIn }: {
  /** The sites a login can be handed over for. */
  sites: Site[];
  busy: boolean;
  disabled: boolean;
  /** The phone's file picker. Gives the file's text, or null when the user closed it. */
  pick: () => Promise<string | null>;
  onSignIn: (chosen: Chosen[]) => void;
}) {
  const [file, setFile] = useState<FromFile | null>(null);
  // The login picked for each site, by its place in the list. None: that site is left alone.
  const [picked, setPicked] = useState<Record<string, number | undefined>>({});
  const [problem, setProblem] = useState<string | null>(null);
  const [picking, setPicking] = useState(false);
  const [done, setDone] = useState(false);

  async function choose() {
    setPicking(true);
    setProblem(null);
    try {
      const text = await pick();
      if (text === null) return;
      const read = loginsFrom(text, sites);
      setDone(read !== null); // it was a password file: it should not stay on the phone
      if (!read) return setProblem(IMPORT.notAPasswordFile);
      if (read.found.length === 0) return setProblem(noneFoundLine(sites));
      setFile(read);
      setPicked(Object.fromEntries(read.found.map(({ site }) => [site.site, 0])));
    } catch {
      setProblem(IMPORT.notRead); // nothing of the error is shown: it can name the file
    } finally {
      setPicking(false);
    }
  }

  // Each site as it stands now: the state is read again while the user looks at the list.
  const found = (file?.found ?? []).map(({ site, logins }) => ({ site: sites.find((now) => now.site === site.site) ?? site, logins }));
  const chosen: Chosen[] = found.flatMap(({ site, logins }) => {
    const login = logins[picked[site.site] ?? -1];
    return login ? [{ site, login }] : [];
  });

  if (!file) {
    return (
      <Card>
        <View accessible style={styles.pair}>
          <Text style={styles.title}>{IMPORT.title}</Text>
          <Text style={styles.dim}>{IMPORT.detail}</Text>
        </View>
        <Button label={IMPORT.button} onPress={() => void choose()} busy={picking || busy} disabled={disabled || picking} kind="quiet" />
        <Problem text={problem} />
        {done ? <Text style={styles.dim}>{IMPORT.deleteFile}</Text> : null}
      </Card>
    );
  }
  return (
    <Card>
      <Text accessibilityRole="header" style={styles.title}>{IMPORT.found}</Text>
      {found.map(({ site, logins }) =>
        logins.map((login, index) => {
          const on = picked[site.site] === index;
          return (
            <Pressable
              key={`${site.site}:${index}`}
              accessibilityRole="checkbox"
              accessibilityLabel={`${siteName(site)}, ${login.username}, saved for ${login.host}`}
              accessibilityState={{ checked: on, disabled }}
              disabled={disabled}
              onPress={() => {
                tick();
                // One login a site: picking another takes the first one's mark.
                setPicked((all) => ({ ...all, [site.site]: on ? undefined : index }));
              }}
              style={({ pressed }) => [styles.login, pressed && styles.pressed]}
            >
              <Icon name={on ? 'checkmark.circle.fill' : 'circle'} color={on ? colors.accent : colors.dim} />
              <View style={styles.words}>
                <Text style={styles.site}>{siteName(site)}</Text>
                <Text style={styles.dim}>{login.username}</Text>
                {logins.length > 1 ? <Text style={styles.small}>{login.host}</Text> : null}
                {connectLabel(site) ? null : <Text style={styles.small}>{statusLine(site)}</Text>}
              </View>
            </Pressable>
          );
        }),
      )}
      <Text style={styles.dim}>{othersLine(file.others)}</Text>
      <Button
        label={importLabel(chosen.map(({ site }) => site).filter(connectLabel))}
        onPress={() => {
          setFile(null); // the file's logins are let go here: Home has the picked ones
          onSignIn(chosen);
        }}
        disabled={disabled || chosen.length === 0}
      />
      <Button label="Cancel" onPress={() => setFile(null)} kind="quiet" disabled={disabled} />
    </Card>
  );
}

const styles = StyleSheet.create({
  pair: { gap: space.xs },
  title: { color: colors.text, ...type.lead, fontWeight: '600' },
  dim: { color: colors.dim, ...type.body },
  login: {
    flexDirection: 'row', alignItems: 'center', gap: space.m, minHeight: CONTROL_HEIGHT,
    borderRadius: radius.control, backgroundColor: colors.fill, paddingHorizontal: space.m, paddingVertical: space.s,
  },
  pressed: { opacity: 0.6 },
  words: { flex: 1 },
  site: { color: colors.text, ...type.body, fontWeight: '600' },
  small: { color: colors.dim, ...type.small },
});
