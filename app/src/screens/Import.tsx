import { useEffect, useRef, useState } from 'react';
import { ActivityIndicator, Pressable, StyleSheet, Text, View } from 'react-native';

import { DoorError, type Picks, type Site, type Stored, type StoredLogin } from '../door';
import { loginsFrom, type FoundSite } from '../logins';
import { colors, CONTROL_HEIGHT, radius, space, type } from '../theme';
import { Button, Card, Icon, Problem, tick } from '../ui';
import {
  connectLabel, errorLine, IMPORT, importLabel, moreSitesLabel, moreUsernamesLabel, nextLine, putAsideLine, siteName, sortingLine, statusLine,
  storedLine, usernameLine,
} from '../words';

/** How many of the sites worth reading are picked with one tap. A dream reads no more. */
const PICKED = 20;
/** How many usernames are shown to begin with, the ones on the most sites first. */
const USERNAMES = 6;

/** The stored login the user picked for a site. */
export type Chosen = { site: string; login: string };

/** Whether a sign-in to this site can be asked for now. One that is not on Home yet comes
 * there with its first login. */
function canSignIn(sites: Site[], key: string): boolean {
  const known = sites.find((site) => site.site === key);
  return !known || connectLabel(known) !== null;
}

/** One name for a username however the file spells it, as the backend has it. */
const nameOf = (username: string) => username.trim().toLowerCase();

/** The sites worth reading that can be signed in to now and hold a login of the user's own,
 * each with that login. */
function best(offered: Picks, sites: Site[]): Record<string, string> {
  const mine = offered.usernames.filter(({ own }) => own).map(({ username }) => nameOf(username));
  const found = offered.sites.filter(({ site, read }) => read && canSignIn(sites, site)).flatMap(({ site, logins }) => {
    const login = logins.find(({ username }) => mine.includes(nameOf(username)));
    return login ? [[site, login.id] as const] : [];
  });
  return Object.fromEntries(found.slice(0, PICKED));
}

/** The password file (steps CI, CK and CL). It is stored first, before anything else is done
 * with it. A file can hold logins of other people, so the user says once which usernames in it
 * are theirs. That is all: the model looks through the names of the sites with the app closed,
 * and the next dream signs in to those it found worth reading. The user can also pick sites by
 * hand. No password is ever on the screen. */
export function Import({ stored, sites, google, busy, disabled, pick, store, picks, onOwn, onSignIn, onSortAgain, onForget }: {
  /** What the backend holds of the file, as counts. */
  stored: Stored;
  /** The sites on Home as they stand now. */
  sites: Site[];
  /** Whether a Google account is connected. Without one no login is taken. */
  google: boolean;
  /** What the user asked for on this card and is running, or null. */
  busy: 'import' | 'own' | 'sort' | 'forget' | null;
  disabled: boolean;
  /** The phone's file picker. Gives the file's text, or null when the user closed it. */
  pick: () => Promise<string | null>;
  /** Stores the file's logins and gives how many the backend left out. */
  store: (found: FoundSite[]) => Promise<number>;
  /** The stored logins the user can pick from. */
  picks: () => Promise<Picks>;
  /** The user said which usernames are theirs. */
  onOwn: (usernames: string[]) => void;
  onSignIn: (chosen: Chosen[]) => void;
  onSortAgain: () => void;
  /** Take out the logins of one site, or with none all of them. */
  onForget: (site?: string) => void;
}) {
  const [offered, setOffered] = useState<Picks | null>(null);
  // The login picked for each site, by its id. None: that site is left alone.
  const [picked, setPicked] = useState<Record<string, string | undefined>>({});
  const [all, setAll] = useState(false); // whether the sites the model did not pick are shown
  const [mine, setMine] = useState<string[]>([]); // the usernames that are ticked as the user's
  const [allNames, setAllNames] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [picking, setPicking] = useState(false);
  const [leftOut, setLeftOut] = useState<number | null>(null); // set once a password file was read here
  const [opened, setOpened] = useState<'names' | 'sites' | null>(null); // what the user opened
  const [tries, setTries] = useState(0);
  const asked = useRef(picks);
  asked.current = picks;

  const { saved, waiting, unsaid } = stored;
  // Until every login is said to be the user's or not, that is the question on the card.
  const open = saved === 0 ? null : unsaid > 0 ? 'names' : opened;
  useEffect(() => {
    if (!open) return setOffered(null);
    let alive = true;
    asked.current().then(
      (told) => {
        if (!alive) return;
        // One username alone in the file is ticked already. Of several none is.
        setMine(told.usernames.filter(({ own }) => own ?? told.usernames.length === 1).map(({ username }) => username));
        setPicked({});
        setAll(!told.sites.some(({ read }) => read));
        setOffered(told);
        setProblem(null);
      },
      (error) => alive && setProblem(errorLine(error instanceof DoorError ? error.code : 'unknown')),
    );
    return () => {
      alive = false;
    };
  }, [open, saved, waiting, unsaid, tries]);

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
  const names = open === 'names' && offered ? offered.usernames : [];
  const listed = open === 'sites' && offered ? offered.sites : [];
  const more = listed.filter(({ read }) => !read).length;
  const chosen = listed.flatMap(({ site, logins }) => logins.filter(({ id }) => picked[site] === id).map(({ id }) => ({ site, login: id })));
  const title = open === 'names' ? IMPORT.whose : open === 'sites' ? IMPORT.found : 'Your passwords';
  return (
    <Card>
      <View accessible style={styles.pair}>
        <Text accessibilityRole="header" style={styles.title}>{title}</Text>
        <Text style={styles.dim}>{open === 'names' ? IMPORT.whoseDetail : storedLine(saved, leftOut)}</Text>
      </View>
      {told}
      {waiting > 0 ? (
        <View style={styles.sorting}>
          {stored.givenUp ? null : <ActivityIndicator size="small" color={colors.accent} />}
          <View accessible style={styles.words}>
            <Text style={styles.site}>{sortingLine(stored)}</Text>
            {stored.givenUp ? null : <Text style={styles.dim}>{IMPORT.looking}</Text>}
          </View>
        </View>
      ) : null}
      {stored.givenUp ? <Button label="Look again" onPress={onSortAgain} busy={busy === 'sort'} disabled={off} kind="quiet" /> : null}
      {names.length > 0 ? (
        <>
          <View style={styles.names}>
            {names.slice(0, allNames ? undefined : USERNAMES).map(({ username, sites: many }) => {
              const on = mine.includes(username);
              return (
                <Pressable
                  key={username}
                  accessibilityRole="checkbox"
                  accessibilityLabel={`${username}, ${usernameLine(many)}`}
                  accessibilityState={{ checked: on, disabled: off }}
                  disabled={off}
                  onPress={() => {
                    tick();
                    setMine((before) => (on ? before.filter((one) => one !== username) : [...before, username]));
                  }}
                  style={({ pressed }) => [styles.login, pressed && styles.pressed]}
                >
                  <Icon name={on ? 'checkmark.circle.fill' : 'circle'} color={on ? colors.accent : colors.dim} />
                  <View style={styles.words}>
                    <Text style={styles.site}>{username}</Text>
                    <Text style={styles.dim}>{usernameLine(many)}</Text>
                  </View>
                </Pressable>
              );
            })}
          </View>
          {allNames || names.length <= USERNAMES ? null : (
            <Button label={moreUsernamesLabel(names.length - USERNAMES)} onPress={() => setAllNames(true)} kind="quiet" disabled={off} />
          )}
          <Button
            label={mine.length > 0 ? IMPORT.mine : IMPORT.noneMine}
            onPress={() => {
              setOpened(null);
              onOwn(mine);
            }}
            busy={busy === 'own'}
            disabled={off}
            kind={mine.length > 0 ? 'main' : 'quiet'}
          />
        </>
      ) : null}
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
      {open === 'sites' && offered ? (
        <>
          <Button label={IMPORT.pickMine} onPress={() => setPicked(best(offered, sites))} kind="quiet" disabled={off} />
          {all || more === 0 ? null : <Button label={moreSitesLabel(more)} onPress={() => setAll(true)} kind="quiet" disabled={off} />}
          {offered.putAside > 0 ? <Text style={styles.dim}>{putAsideLine(offered.putAside)}</Text> : null}
          <Button
            label={importLabel(chosen.map(({ site }) => site))}
            onPress={() => {
              setOpened(null);
              onSignIn(chosen);
            }}
            disabled={off || chosen.length === 0}
          />
        </>
      ) : null}
      <Problem text={problem} />
      {open && !offered && problem ? <Button label="Try again" onPress={() => setTries(tries + 1)} disabled={off} /> : null}
      {open ? null : (
        <>
          <Text style={styles.dim}>{nextLine(stored)}</Text>
          <Button label={IMPORT.byHand} onPress={() => setOpened('sites')} disabled={off || (waiting > 0 && !stored.givenUp)} kind="quiet" />
          <Button label={IMPORT.changeMine} onPress={() => setOpened('names')} disabled={off} kind="quiet" />
        </>
      )}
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
  names: { gap: space.xs },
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
