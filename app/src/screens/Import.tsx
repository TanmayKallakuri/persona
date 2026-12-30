import { useEffect, useRef, useState } from 'react';
import { ActivityIndicator, Pressable, StyleSheet, Text, View } from 'react-native';

import { DoorError, type Picks, type Site, type Stored, type StoredLogin } from '../door';
import { loginsFrom, type FoundSite } from '../logins';
import { colors, CONTROL_HEIGHT, radius, space, type } from '../theme';
import { Button, Card, Icon, Problem, tick } from '../ui';
import { connectLabel, errorLine, IMPORT, importLabel, moreSitesLabel, putAsideLine, siteName, sortingLine, statusLine, storedLine } from '../words';

/** How many of the sites worth reading are picked to begin with. A dream reads no more. */
const PICKED = 20;

/** The stored login the user picked for a site. */
export type Chosen = { site: string; login: string };

/** Whether a sign-in to this site can be asked for now. One that is not on Home yet comes
 * there with its first login. */
function canSignIn(sites: Site[], key: string): boolean {
  const known = sites.find((site) => site.site === key);
  return !known || connectLabel(known) !== null;
}

/** The password file (steps CI and CK). It is stored first, before anything else is done with
 * it. Then the model looks through the names of its sites, which goes on with the app closed.
 * Then the user signs in to those it picked with one tap, or changes the picks first. No
 * password is ever on the screen. */
export function Import({ stored, sites, google, busy, disabled, pick, store, picks, onSignIn, onSortAgain, onForget }: {
  /** What the backend holds of the file, as counts. */
  stored: Stored;
  /** The sites on Home as they stand now. */
  sites: Site[];
  /** Whether a Google account is connected. Without one no login is taken. */
  google: boolean;
  /** What the user asked for on this card and is running, or null. */
  busy: 'import' | 'sort' | 'forget' | null;
  disabled: boolean;
  /** The phone's file picker. Gives the file's text, or null when the user closed it. */
  pick: () => Promise<string | null>;
  /** Stores the file's logins and gives how many the backend left out. */
  store: (found: FoundSite[]) => Promise<number>;
  /** The stored logins the user can pick from. */
  picks: () => Promise<Picks>;
  onSignIn: (chosen: Chosen[]) => void;
  onSortAgain: () => void;
  /** Take out the logins of one site, or with none all of them. */
  onForget: (site?: string) => void;
}) {
  const [offered, setOffered] = useState<Picks | null>(null);
  // The login picked for each site, by its id. None: that site is left alone.
  const [picked, setPicked] = useState<Record<string, string | undefined>>({});
  const [all, setAll] = useState(false); // whether the sites that were not picked are shown
  const [problem, setProblem] = useState<string | null>(null);
  const [picking, setPicking] = useState(false);
  const [leftOut, setLeftOut] = useState<number | null>(null); // set once a password file was read here
  const [opened, setOpened] = useState<boolean | null>(null); // null: nobody said
  const [tries, setTries] = useState(0);
  const asked = useRef(picks);
  asked.current = picks;

  // Until a login of the file was used for the first time, the picks open by themselves.
  const first = !sites.some((site) => site.loginSaved);
  const sorted = stored.saved > 0 && (stored.waiting === 0 || stored.givenUp);
  const open = sorted && (opened ?? first);
  const { saved, waiting } = stored;
  const now = useRef({ first, sites });
  now.current = { first, sites };
  useEffect(() => {
    if (!open) return setOffered(null);
    let alive = true;
    asked.current().then(
      (told) => {
        if (!alive) return;
        const { first: begin, sites: known } = now.current;
        const best = told.sites.filter(({ site, read }) => read && canSignIn(known, site)).slice(0, PICKED);
        setPicked(begin ? Object.fromEntries(best.map(({ site, logins }) => [site, logins[0].id])) : {});
        setAll(!told.sites.some(({ read }) => read));
        setOffered(told);
        setProblem(null);
      },
      (error) => alive && setProblem(errorLine(error instanceof DoorError ? error.code : 'unknown')),
    );
    return () => {
      alive = false;
    };
  }, [open, saved, waiting, tries]);

  async function choose() {
    setPicking(true);
    setProblem(null);
    try {
      const text = await pick().catch(() => undefined);
      if (text === null) return;
      if (text === undefined) return setProblem(IMPORT.notRead); // the error can name the file
      const file = loginsFrom(text);
      if (!file) return setProblem(IMPORT.notAPasswordFile);
      setLeftOut(file.others); // it was a password file: it should not stay on the phone
      if (file.found.length === 0) return setProblem(IMPORT.noneFound);
      setLeftOut(file.others + (await store(file.found)));
      setOpened(true);
    } catch (error) {
      const code = error instanceof DoorError ? error.code : 'unknown';
      setProblem(['offline', 'google_first', 'sign_in_first'].includes(code) ? errorLine(code) : IMPORT.notStored);
    } finally {
      setPicking(false);
    }
  }

  const off = disabled || picking;
  const file = (kind: 'main' | 'quiet') => (
    <Button label={IMPORT.button} onPress={() => void choose()} busy={picking || busy === 'import'} disabled={off || !google} kind={kind} />
  );
  const told = leftOut === null ? null : <Text style={styles.dim}>{IMPORT.deleteFile}</Text>;
  if (stored.saved === 0) {
    return (
      <Card>
        <View accessible style={styles.pair}>
          <Text style={styles.title}>{IMPORT.title}</Text>
          <Text style={styles.dim}>{IMPORT.detail}</Text>
        </View>
        {file('main')}
        {google ? null : <Text style={[styles.dim, styles.centered]}>{IMPORT.needsGoogle}</Text>}
        <Problem text={problem} />
        {told}
      </Card>
    );
  }

  const row = (site: string, login: StoredLogin, several: boolean) => {
    const known = sites.find((one) => one.site === site);
    const can = canSignIn(sites, site);
    const on = picked[site] === login.id;
    return (
      <Pressable
        key={login.id}
        accessibilityRole="checkbox"
        accessibilityLabel={`${siteName(site)}, ${login.username}${several && login.host ? `, saved for ${login.host}` : ''}`}
        accessibilityState={{ checked: on, disabled: off || !can }}
        disabled={off || !can}
        onPress={() => {
          tick();
          // One login a site: picking another takes the first one's mark.
          setPicked((before) => ({ ...before, [site]: on ? undefined : login.id }));
        }}
        style={({ pressed }) => [styles.login, pressed && styles.pressed]}
      >
        <Icon name={on ? 'checkmark.circle.fill' : 'circle'} color={on ? colors.accent : colors.dim} />
        <View style={styles.words}>
          <Text style={styles.site}>{siteName(site)}</Text>
          <Text style={styles.dim}>{login.username}</Text>
          {several && login.host ? <Text style={styles.small}>{login.host}</Text> : null}
          {known && !can ? <Text style={styles.small}>{statusLine(known)}</Text> : null}
        </View>
      </Pressable>
    );
  };
  const listed = open && offered ? offered.sites : [];
  const more = listed.filter(({ read }) => !read).length;
  const chosen = listed.flatMap(({ site, logins }) => logins.filter(({ id }) => picked[site] === id).map(({ id }) => ({ site, login: id })));
  return (
    <Card>
      <View accessible style={styles.pair}>
        <Text accessibilityRole="header" style={styles.title}>{open ? IMPORT.found : 'Your passwords'}</Text>
        <Text style={styles.dim}>{storedLine(stored.saved, leftOut)}</Text>
      </View>
      {told}
      {stored.waiting > 0 ? (
        <View style={styles.sorting}>
          {stored.givenUp ? null : <ActivityIndicator size="small" color={colors.accent} />}
          <View accessible style={styles.words}>
            <Text style={styles.site}>{sortingLine(stored)}</Text>
            {stored.givenUp ? null : <Text style={styles.dim}>{IMPORT.looking}</Text>}
          </View>
        </View>
      ) : null}
      {stored.givenUp ? <Button label="Look again" onPress={onSortAgain} busy={busy === 'sort'} disabled={off} kind="quiet" /> : null}
      {listed.filter(({ read }) => read || all).map(({ site, logins }) => (
        <View key={site} style={styles.group}>
          <View style={styles.logins}>{logins.map((login) => row(site, login, logins.length > 1))}</View>
          <Pressable
            accessibilityRole="button"
            accessibilityLabel={`Remove the stored ${logins.length === 1 ? 'login' : 'logins'} for ${siteName(site)}`}
            disabled={off}
            onPress={() => onForget(site)}
            style={({ pressed }) => [styles.remove, pressed && styles.pressed]}
          >
            <Icon name="trash" size={18} color={colors.dim} />
          </Pressable>
        </View>
      ))}
      {open && offered ? (
        <>
          {all || more === 0 ? null : <Button label={moreSitesLabel(more)} onPress={() => setAll(true)} kind="quiet" disabled={off} />}
          {offered.putAside > 0 ? <Text style={styles.dim}>{putAsideLine(offered.putAside)}</Text> : null}
          <Button
            label={importLabel(chosen.map(({ site }) => site))}
            onPress={() => {
              setOpened(false);
              onSignIn(chosen);
            }}
            disabled={off || chosen.length === 0}
          />
        </>
      ) : null}
      <Problem text={problem} />
      {open && !offered && problem ? <Button label="Show the sites" onPress={() => setTries(tries + 1)} disabled={off} /> : null}
      {sorted && !open ? <Button label="Choose sites" onPress={() => setOpened(true)} disabled={off} /> : null}
      {file('quiet')}
      <Button label="Remove all stored logins" onPress={() => onForget()} busy={busy === 'forget'} disabled={off} kind="quiet" />
    </Card>
  );
}

const styles = StyleSheet.create({
  pair: { gap: space.xs },
  centered: { textAlign: 'center' },
  title: { color: colors.text, ...type.lead, fontWeight: '600' },
  dim: { color: colors.dim, ...type.body },
  sorting: { flexDirection: 'row', alignItems: 'center', gap: space.m },
  group: { flexDirection: 'row', alignItems: 'center', gap: space.xs },
  logins: { flex: 1, gap: space.xs },
  login: {
    flexDirection: 'row', alignItems: 'center', gap: space.m, minHeight: CONTROL_HEIGHT,
    borderRadius: radius.control, backgroundColor: colors.fill, paddingHorizontal: space.m, paddingVertical: space.s,
  },
  remove: { width: CONTROL_HEIGHT, height: CONTROL_HEIGHT, alignItems: 'center', justifyContent: 'center' },
  pressed: { opacity: 0.6 },
  words: { flex: 1 },
  site: { color: colors.text, ...type.body, fontWeight: '600' },
  small: { color: colors.dim, ...type.small },
});
