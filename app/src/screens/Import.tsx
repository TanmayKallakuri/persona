import { useState } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';

import { DoorError, type Site, type Sorted } from '../door';
import { loginsFrom, type Chosen, type FoundSite } from '../logins';
import { colors, CONTROL_HEIGHT, radius, space, type } from '../theme';
import { Button, Card, Icon, Problem, tick } from '../ui';
import { connectLabel, errorLine, IMPORT, importLabel, moreSitesLabel, othersLine, siteName, statusLine } from '../words';

/** How many of the sites worth reading are picked to begin with. A dream reads no more. */
const PICKED = 20;

/** Whether a sign-in to this site can be asked for now. One that is not on Home yet comes
 * there with its first login. */
export function canSignIn(sites: Site[], key: string): boolean {
  const known = sites.find((site) => site.site === key);
  return !known || connectLabel(known) !== null;
}

/** The password file (step CI): the user picks it, the model picks the sites worth reading by
 * their names, and the user signs in to those with one tap, or changes the picks first. No
 * password is ever on the screen. */
export function Import({ sites, google, busy, disabled, pick, sort, onSignIn }: {
  /** The sites on Home as they stand now. */
  sites: Site[];
  /** Whether a Google account is connected. Without one no login is taken. */
  google: boolean;
  busy: boolean;
  disabled: boolean;
  /** The phone's file picker. Gives the file's text, or null when the user closed it. */
  pick: () => Promise<string | null>;
  sort: (domains: string[]) => Promise<Sorted>;
  onSignIn: (chosen: Chosen[]) => void;
}) {
  const [file, setFile] = useState<{ read: FoundSite[]; more: FoundSite[]; others: number } | null>(null);
  // The login picked for each site, by its place in the list. None: that site is left alone.
  const [picked, setPicked] = useState<Record<string, number | undefined>>({});
  const [all, setAll] = useState(false); // whether the sites that were not picked are shown
  const [problem, setProblem] = useState<string | null>(null);
  const [picking, setPicking] = useState(false);
  const [done, setDone] = useState(false);

  async function choose() {
    setPicking(true);
    setProblem(null);
    try {
      const text = await pick().catch(() => undefined);
      if (text === null) return;
      if (text === undefined) return setProblem(IMPORT.notRead); // the error can name the file
      const found = loginsFrom(text);
      setDone(found !== null); // it was a password file: it should not stay on the phone
      if (!found) return setProblem(IMPORT.notAPasswordFile);
      const sorted = found.found.length > 0 ? await sort(found.found.map(({ site }) => site)) : { read: [], other: [] };
      const these = (names: string[]) => names.flatMap((name) => found.found.filter(({ site }) => site === name));
      const [read, more] = [these(sorted.read), these(sorted.other)];
      if (read.length + more.length === 0) return setProblem(IMPORT.noneFound);
      const offered = [...read, ...more].reduce((sum, { logins }) => sum + logins.length, 0);
      setFile({ read, more, others: found.others + found.found.reduce((sum, { logins }) => sum + logins.length, 0) - offered });
      setAll(read.length === 0);
      const first = read.filter(({ site }) => canSignIn(sites, site)).slice(0, PICKED);
      setPicked(Object.fromEntries(first.map(({ site }) => [site, 0])));
    } catch (error) {
      const code = error instanceof DoorError ? error.code : 'unknown';
      setProblem(['offline', 'google_first', 'sign_in_first'].includes(code) ? errorLine(code) : IMPORT.notSorted);
    } finally {
      setPicking(false);
    }
  }

  if (!file) {
    return (
      <Card>
        <View accessible style={styles.pair}>
          <Text style={styles.title}>{IMPORT.title}</Text>
          <Text style={styles.dim}>{IMPORT.detail}</Text>
        </View>
        <Button label={IMPORT.button} onPress={() => void choose()} busy={picking || busy} disabled={disabled || picking || !google} />
        {google ? null : <Text style={[styles.dim, styles.centered]}>{IMPORT.needsGoogle}</Text>}
        <Problem text={problem} />
        {done ? <Text style={styles.dim}>{IMPORT.deleteFile}</Text> : null}
      </Card>
    );
  }
  const chosen: Chosen[] = [...file.read, ...file.more].flatMap(({ site, logins }) => {
    const login = logins[picked[site] ?? -1];
    return login ? [{ site, login }] : [];
  });
  return (
    <Card>
      <Text accessibilityRole="header" style={styles.title}>{IMPORT.found}</Text>
      {[...file.read, ...(all ? file.more : [])].map(({ site, logins }) => {
        const known = sites.find((now) => now.site === site);
        return logins.map((login, index) => {
          const on = picked[site] === index;
          return (
            <Pressable
              key={`${site}:${index}`}
              accessibilityRole="checkbox"
              accessibilityLabel={`${siteName(site)}, ${login.username}, saved for ${login.host}`}
              accessibilityState={{ checked: on, disabled }}
              disabled={disabled}
              onPress={() => {
                tick();
                // One login a site: picking another takes the first one's mark.
                setPicked((now) => ({ ...now, [site]: on ? undefined : index }));
              }}
              style={({ pressed }) => [styles.login, pressed && styles.pressed]}
            >
              <Icon name={on ? 'checkmark.circle.fill' : 'circle'} color={on ? colors.accent : colors.dim} />
              <View style={styles.words}>
                <Text style={styles.site}>{siteName(site)}</Text>
                <Text style={styles.dim}>{login.username}</Text>
                {logins.length > 1 ? <Text style={styles.small}>{login.host}</Text> : null}
                {known && !canSignIn(sites, site) ? <Text style={styles.small}>{statusLine(known)}</Text> : null}
              </View>
            </Pressable>
          );
        });
      })}
      {all || file.more.length === 0 ? null : (
        <Button label={moreSitesLabel(file.more.length)} onPress={() => setAll(true)} kind="quiet" disabled={disabled} />
      )}
      <Text style={styles.dim}>{othersLine(file.others)}</Text>
      <Button
        label={importLabel(chosen.map(({ site }) => site).filter((site) => canSignIn(sites, site)))}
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
  centered: { textAlign: 'center' },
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
