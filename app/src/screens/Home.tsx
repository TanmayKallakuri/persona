import { useCallback, useEffect, useRef, useState } from 'react';
import { AccessibilityInfo, ActivityIndicator, RefreshControl, ScrollView, StyleSheet, Switch, Text, TextInput, View, type ScrollViewInstance } from 'react-native';

import { DoorError, signinCodeOf, type Door, type Site, type State } from '../door';
import type { GoogleOutcome } from '../google';
import type { FoundSite } from '../logins';
import { Orb } from '../Orb';
import { colors, CONTROL_HEIGHT, radius, space, type } from '../theme';
import { Button, Card, FadeIn, Group, Icon, Problem, Row, useBar, Waiting, type IconName } from '../ui';
import { Import, type Chosen } from './Import';
import {
  ASK_ME, bankLabel, bankLine, briefLabel, canStartDream, codeLines, codesWanted, connectLabel, DREAM_NEEDS, dreamLines, dreamSteps, errorLine, githubLabel, githubLine, googleLabel, googleLine, needYou, pageComingLine, pageLines, pagesWaiting, signingIn,
  type DreamStep,
  siteName, statusLine, tryAgain, welcomeLines,
} from '../words';

const WATCH_MS = 30_000; // how often the state is read again while a dream runs
// While a sign-in is on its way the state is read more often: a site may ask for a code,
// and the user has three minutes to give it.
const SIGNIN_WATCH_MS = 5_000;

export function Home({ door, onSessionEnded, onDreaming, connectGoogle, connectBank, connectGithub, signInOnSite, pickPasswords }: {
  door: Door;
  onSessionEnded: () => void;
  /** Told each time a dream is seen running. The chat comes with it. */
  onDreaming?: () => void;
  /** One Google sign-in in the system browser, from the tap to its end. */
  connectGoogle: () => Promise<GoogleOutcome>;
  /** One try at connecting a bank on Plaid's page, from the tap to the closed browser.
   * Gives the state the backend tells then. */
  connectBank: () => Promise<State>;
  /** One GitHub sign-in in the system browser, from the tap to its end. Gives the state the
   * backend tells then. Without it GitHub is not offered. */
  connectGithub?: () => Promise<State>;
  /** A site's own sign-in page, from its opening until the user closes it. Gives the state
   * the backend tells then. Without it no such page is offered. */
  signInOnSite?: (site: string) => Promise<State>;
  /** The phone's file picker, for the password file the user exported. Gives its text. */
  pickPasswords?: () => Promise<string | null>;
}) {
  const [state, setState] = useState<State | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  // The bar floats over the foot of the screen: the last line stops above it.
  const foot = { paddingBottom: useBar().room };
  // What is being done: a site key, 'dream', 'google', 'bank', 'github' or 'refresh'. The first read starts with the screen.
  const [busy, setBusy] = useState<string | null>('refresh');
  // What the user has typed into a site's code box. It is on the screen and nowhere else.
  const [typed, setTyped] = useState<Record<string, string>>({});
  // The sites whose sign-in the user asked for on this screen: their pages open by themselves.
  const [asked, setAsked] = useState<string[]>([]);
  // Whether a dream that signs in by itself waits for the user when a site needs them.
  const [askMe, setAskMe] = useState(false);
  const [again, setAgain] = useState(false);
  // The site whose page was opened and closed: the user can say that they are signed in.
  const [opened, setOpened] = useState<string | null>(null);
  const screen = useRef<ScrollViewInstance>(null);
  const alive = useRef(true);
  const turn = useRef(0); // each call's number: only the newest reply is shown
  const working = useRef(false); // something the user asked for is running
  const quiet = useRef(false); // the message on the screen came from a quiet look
  const missed = useRef(0); // looks in a row that failed while a dream ran
  // Held in a ref, so that a parent that hands over a new function does not start a new read.
  const ended = useRef(onSessionEnded);
  ended.current = onSessionEnded;
  const dreamSeen = useRef(onDreaming);
  dreamSeen.current = onDreaming;

  const failed = useCallback((error: unknown, fromLook: boolean) => {
    const code = error instanceof DoorError ? error.code : 'unknown';
    if (code === 'sign_in_first') ended.current();
    if (!alive.current) return;
    quiet.current = fromLook;
    setProblem(errorLine(code));
  }, []);

  /** Run one call: something the user asked for (`what` names it), or a quiet look at the
   * state. One thing at a time: while one runs, a pull, a tap or a look is ignored. A reply
   * is shown only if no newer call was started meanwhile. */
  const run = useCallback(
    async (what: string | null, call: () => Promise<State>) => {
      if (working.current) return;
      const mine = ++turn.current;
      if (what) {
        working.current = true;
        setBusy(what);
        setProblem(null);
      }
      try {
        const next = await call();
        if (alive.current && mine === turn.current) {
          setState(next);
          // A quiet look takes away only a message that a quiet look put there: what the
          // user was told about their own tap stays until they do something.
          if (what || quiet.current) setProblem(null);
          missed.current = 0;
        }
      } catch (error) {
        // One missed look while a dream runs is not worth a message: the next comes soon.
        if (what || ++missed.current >= 2) failed(error, what === null);
      } finally {
        if (what) working.current = false;
        if (what && alive.current) setBusy(null);
      }
    },
    [failed],
  );

  useEffect(() => {
    alive.current = true;
    void run('refresh', () => door.state());
    return () => {
      alive.current = false;
    };
  }, [door, run]);

  const dreaming = state?.dream?.status === 'open';
  useEffect(() => {
    if (!dreaming) return;
    dreamSeen.current?.();
    // The light takes the screen without a sound, so a screen reader is told. Queued: the
    // button that had the focus is going away, and an iPhone drops what is said while it
    // moves the focus.
    AccessibilityInfo.announceForAccessibilityWithOptions('Dreaming', { queue: true });
  }, [dreaming]);

  // Somebody else is at work, a dream, a sign-in or the model, and the screen shows what the backend
  // last said. It is asked again every so often, so the user does not have to pull.
  const signing = state !== null && signingIn(state.sites);
  // The model is looking through the sites of the password file.
  const sorting = state?.stored !== undefined && state.stored.waiting > 0 && !state.stored.givenUp;
  const watching = dreaming || signing || sorting;
  useEffect(() => {
    if (!watching) return;
    // A dream alone wants nothing of the user: the slow watch.
    const timer = setInterval(() => void run(null, () => door.state()), signing || sorting ? SIGNIN_WATCH_MS : WATCH_MS);
    return () => clearInterval(timer);
  }, [watching, signing, sorting, door, run]);

  const pull = () => void run('refresh', () => door.state());
  const connect = (site: Site) =>
    void run(site.site, async () => {
      // With a stored login, code signs in with it. Without one they do it themselves.
      await door.connect(site.site);
      setAsked([site.site]);
      setOpened(null);
      return door.state();
    });
  // The file is stored before anything else is done with it. What can be picked of it comes
  // later, from what is stored.
  const store = async (found: FoundSite[]) => {
    const leftOut = await door.putLogins(found);
    await run('import', () => door.state());
    return leftOut;
  };
  const own = (usernames: string[]) =>
    void run('own', async () => {
      await door.ownLogins(usernames);
      return door.state();
    });
  const sortAgain = () =>
    void run('sort', async () => {
      await door.sortAgain();
      return door.state();
    });
  const forget = (site?: string) =>
    void run('forget', async () => {
      await door.forgetLogins(site);
      return door.state();
    });
  // Each picked site is asked for its sign-in with its stored login. One the backend refuses
  // does not hold up the others, and is said after them.
  const importLogins = (chosen: Chosen[]) =>
    void run('import', async () => {
      const going: string[] = [];
      let refused: unknown = null;
      for (const { site, login } of chosen) {
        try {
          await door.signinSaved(login);
          going.push(site);
        } catch (error) {
          refused ??= error;
        }
      }
      setAsked(going);
      setOpened(null);
      const next = await door.state();
      if (refused === null) return next;
      setState(next);
      throw refused;
    });
  // One code a sign-in: the box is emptied whatever the backend says, and a code that was
  // not taken is said in one line.
  const sendCode = (site: Site) =>
    void run(`code:${site.site}`, async () => {
      const taken = await door.signinCode(site.site, typed[site.site] ?? '');
      if (alive.current) setTyped((all) => ({ ...all, [site.site]: '' }));
      if (!taken) throw new DoorError('code_not_taken');
      return door.state();
    });
  // The user signs in on the site's own page and closes it. That alone ends nothing: they
  // may be fetching a code. The card at the top asks what is next.
  const openPage = (site: Site) => {
    if (!signInOnSite) return;
    void run(`page:${site.site}`, async () => {
      const next = await signInOnSite(site.site);
      if (alive.current) {
        setOpened(site.site);
        screen.current?.scrollTo({ y: 0 });
      }
      return next;
    });
  };
  // The user says that they are signed in. Whether they are is the site's to say: the
  // backend looks, and the state is read again.
  const signedIn = (site: Site) =>
    void run(`done:${site.site}`, async () => {
      await door.signinDone(site.site);
      return door.state();
    });
  // The page waits seven minutes from when it is ready, so it is opened then and not when
  // the user happens to see the card. Once: after that the card's button opens it.
  useEffect(() => {
    if (state === null || busy !== null) return;
    const waiting = pagesWaiting(state.sites);
    // One page at a time: the user may be back only to fetch a code for the one they opened.
    if (waiting.some((site) => site.site === opened)) return;
    const ready = waiting.find((site) => asked.includes(site.site));
    if (!ready) return;
    setAsked((all) => all.filter((site) => site !== ready.site));
    openPage(ready);
  });
  // A start or a skip can go through and its answer still be lost on the way back. So
  // when one fails for a reason the backend did not give, the state is looked at once: if
  // it shows what was asked for, that is the answer and nothing is said.
  const settled = async (call: () => Promise<State>, done: (now: State) => boolean): Promise<State> => {
    try {
      return await call();
    } catch (error) {
      if (!(error instanceof DoorError) || (error.code !== 'unknown' && error.code !== 'offline')) throw error;
      let now: State;
      try {
        now = await door.state();
      } catch {
        throw error;
      }
      if (!done(now)) throw error;
      return now;
    }
  };
  const startDream = () =>
    void run('dream', async () => {
      const now = await settled(() => door.startDream(askMe, again), (then) => then.dream?.status === 'open');
      if (alive.current) setAgain(false); // asked for each time, never kept on
      return now;
    });
  const skipDream = () =>
    void run('skip', () => settled(() => door.skipDream(), (now) => now.dream !== null && now.dream.status !== 'open'));
  const google = () =>
    void run('google', async () => {
      // A user who closed the browser is told nothing: they know. A sign-in that did not
      // go through is said in one line.
      if ((await connectGoogle()) === 'failed') throw new DoorError('google_failed');
      return door.state();
    });
  // A user who closed Plaid's page without connecting is told nothing: they know.
  const bank = () => void run('bank', () => connectBank());
  // The same for a user who closed GitHub's page.
  const github = connectGithub ? () => void run('github', connectGithub) : null;

  const dream = dreamLines(state?.dream ?? null, signing);
  // The first read shows its own spinner, so the pull's spinner stays away until there is a state.
  const refresh = (
    <RefreshControl refreshing={busy === 'refresh' && state !== null} onRefresh={pull} tintColor={colors.dim} />
  );
  // What waits for the user and lapses in minutes. First on the screen, a dream's too: the
  // sign-ins that were asked for before it end first, and each may want something of them.
  const sites = state?.sites ?? [];
  const forYou = (
    <>
      {/* A site's own sign-in page is open and waits for the user. First on the screen:
          the page waits seven minutes. */}
      {signInOnSite
        ? pagesWaiting(sites).map((site) => {
            const lines = pageLines(site);
            return (
              <Card key={site.site}>
                <View accessible style={styles.pair}>
                  <Text style={styles.cardTitle}>{lines.title}</Text>
                  <Text style={styles.dim}>{lines.detail}</Text>
                </View>
                <Button
                  label={opened === site.site ? `${lines.button} again` : lines.button}
                  onPress={() => openPage(site)}
                  busy={busy === `page:${site.site}`}
                  disabled={busy !== null}
                  kind={opened === site.site ? 'quiet' : 'main'}
                />
                {opened === site.site ? (
                  <Button
                    label="I'm signed in"
                    onPress={() => signedIn(site)}
                    busy={busy === `done:${site.site}`}
                    disabled={busy !== null}
                  />
                ) : null}
              </Card>
            );
          })
        : null}

      {/* A site answered the sign-in with a code it sent the user. First on the screen:
          the user has three minutes. */}
      {codesWanted(sites).map((site) => {
        const lines = codeLines(site);
        const value = typed[site.site] ?? '';
        return (
          <Card key={site.site}>
            <View accessible style={styles.pair}>
              <Text style={styles.cardTitle}>{lines.title}</Text>
              <Text style={styles.dim}>{lines.detail}</Text>
            </View>
            <TextInput
              testID={`code-${site.site}`}
              accessibilityLabel={lines.field}
              autoComplete="one-time-code"
              autoCorrect={false}
              keyboardType="number-pad"
              maxLength={12}
              onChangeText={(text) => setTyped((all) => ({ ...all, [site.site]: text }))}
              placeholder="Code"
              placeholderTextColor={colors.dim}
              style={styles.input}
              textContentType="oneTimeCode"
              value={value}
            />
            <Button
              label="Send code"
              onPress={() => sendCode(site)}
              busy={busy === `code:${site.site}`}
              disabled={busy !== null || signinCodeOf(value) === null}
            />
          </Card>
        );
      })}
    </>
  );
  // While a dream runs the screen is the dream.
  if (dreaming && state?.dream) {
    return (
      <ScrollView ref={screen} testID="home" contentContainerStyle={[styles.dreaming, foot]} refreshControl={refresh}>
        {forYou}
        <FadeIn ms={600} style={styles.dreamingBody}>
          <Orb />
          <Text accessibilityRole="header" style={styles.dreamingTitle}>{dream.title}</Text>
          {/* What it is doing now, and then every step with where it stands. */}
          <Text style={styles.ends}>{dream.detail}</Text>
          <Steps steps={dreamSteps(state.dream, state.bank.status === 'connected', state.github?.status === 'connected')} />
          <Text style={[styles.dim, styles.centered]}>You can close the app.</Text>
          <Problem text={problem} />
          {/* A test account only: a founder ends the dream to try something else. */}
          {state.testing ? (
            <View style={styles.skip}>
              <Button label="Skip dreaming" onPress={skipDream} busy={busy === 'skip'} disabled={busy !== null} kind="quiet" small />
            </View>
          ) : null}
        </FadeIn>
      </ScrollView>
    );
  }
  // Until the first state has come the screen says nothing about dreams or sites: it does not know.
  if (state === null) {
    return (
      <ScrollView testID="home" contentContainerStyle={[styles.content, foot]} refreshControl={refresh}>
        <Text accessibilityRole="header" style={styles.title}>Persona</Text>
        {busy === 'refresh' ? (
          <Waiting label="Loading" />
        ) : (
          <>
            <Problem text={problem} />
            <Button label="Try again" onPress={pull} />
          </>
        )}
      </ScrollView>
    );
  }
  // No dream without Google. With it, the sites and the bank are read too.
  const canStart = canStartDream(state.dream, state.google.status === 'connected');
  // After a finished dream the screen greets the user and says where things stand.
  const welcome = welcomeLines(state.name, state.dream, state.testing === true);
  // The sites whose sign-in the user asked for and that is on its way.
  const coming = state.sites.filter((site) => asked.includes(site.site) && signingIn([site]));
  // Whether the next dream has sites of the password file to sign in to first.
  const mine = state.stored !== undefined && state.stored.unsaid < state.stored.saved ? state.stored : undefined;
  const triesAgain = mine !== undefined && mine.again > 0;
  const signsIn = mine !== undefined && (mine.next > 0 || sorting || (triesAgain && again));
  const waitForYou = needYou(state.sites);
  const siteRows = (these: Site[]) => (
    <Group>
      {these.map((site) => (
        <Row
          key={site.site}
          icon="bag.fill"
          tile={TILES.site}
          title={siteName(site.site)}
          detail={statusLine(site)}
          good={site.status === 'signed_in' && !site.paused}
        >
          {connectLabel(site) ? (
            <Button
              label={connectLabel(site)!}
              brief={briefLabel(connectLabel(site)!)}
              onPress={() => connect(site)}
              busy={busy === site.site}
              disabled={busy !== null}
              kind="quiet"
              small
            />
          ) : null}
        </Row>
      ))}
    </Group>
  );
  return (
    <ScrollView ref={screen} testID="home" contentContainerStyle={[styles.content, foot]} refreshControl={refresh}>
      <Text accessibilityRole="header" style={styles.title}>{welcome ? welcome.title : 'Persona'}</Text>
      <FadeIn ms={250} style={styles.rest}>
        <Problem text={problem} />

        {forYou}

        {welcome ? (
          <Card>
            <Text style={styles.dim}>{welcome.read}</Text>
            <View accessible style={styles.pair}>
              <Text style={styles.cardTitle}>What you can do now</Text>
              {welcome.next.map((line) => (
                <Text key={line} style={styles.dim}>{`\u2022 ${line}`}</Text>
              ))}
            </View>
            <Text style={styles.dim}>{welcome.note}</Text>
          </Card>
        ) : null}

        <Card>
          {/* The light, small and at rest. A dream makes it the whole screen. */}
          <View style={styles.hero}>
            <Orb size={148} />
          </View>
          <View accessible style={styles.heroWords}>
            <Text style={styles.heroTitle}>{dream.title}</Text>
            <Text style={[styles.dim, styles.centered]}>{dream.detail}</Text>
          </View>
          {/* What the last dream did, step by step. */}
          {state.dream ? <Steps steps={dreamSteps(state.dream, state.bank.status === 'connected', state.github?.status === 'connected')} /> : null}
          {/* Asked once, before the start, so that nothing has to be asked after it. */}
          {triesAgain ? <Choice words={tryAgain(mine)} value={again} onChange={setAgain} disabled={busy !== null} /> : null}
          {signsIn ? <Choice words={ASK_ME} value={askMe} onChange={setAskMe} disabled={busy !== null} /> : null}
          <Button
            label="Start dreaming"
            onPress={startDream}
            busy={busy === 'dream'}
            disabled={busy !== null || !canStart}
          />
          {!canStart ? (
            <Text style={[styles.dim, styles.centered]}>{DREAM_NEEDS}</Text>
          ) : null}
        </Card>

        {waitForYou.length > 0 ? (
          <>
            <Text accessibilityRole="header" style={styles.section}>These Need You</Text>
            {siteRows(waitForYou)}
          </>
        ) : null}

        <Text accessibilityRole="header" style={styles.section}>Your Accounts</Text>
        <Group>
          <Row
            icon="envelope.fill"
            tile={TILES.google}
            title="Google"
            detail={googleLine(state.google)}
            good={state.google.status === 'connected'}
          >
            {googleLabel(state.google) ? (
              <Button
                label={googleLabel(state.google)!}
                brief={briefLabel(googleLabel(state.google)!)}
                onPress={google}
                busy={busy === 'google'}
                disabled={busy !== null}
                kind="quiet"
                small
              />
            ) : null}
          </Row>
          <Row
            icon="building.columns.fill"
            tile={TILES.bank}
            title="Bank"
            detail={bankLine(state.bank)}
            good={state.bank.status === 'connected'}
          >
            {bankLabel(state.bank) ? (
              <Button
                label={bankLabel(state.bank)!}
                brief={briefLabel(bankLabel(state.bank)!)}
                onPress={bank}
                busy={busy === 'bank'}
                disabled={busy !== null}
                kind="quiet"
                small
              />
            ) : null}
          </Row>
          {state.github && github ? (
            <Row
              icon="chevron.left.forwardslash.chevron.right"
              tile={TILES.github}
              title="GitHub"
              detail={githubLine(state.github)}
              good={state.github.status === 'connected'}
            >
              {githubLabel(state.github) ? (
                <Button
                  label={githubLabel(state.github)!}
                  brief={briefLabel(githubLabel(state.github)!)}
                  onPress={github}
                  busy={busy === 'github'}
                  disabled={busy !== null}
                  kind="quiet"
                  small
                />
              ) : null}
            </Row>
          ) : null}
        </Group>

        <Text accessibilityRole="header" style={styles.section}>Your Sites</Text>
        {signInOnSite && coming.length > 0 ? <Text style={styles.dim}>{pageComingLine(coming)}</Text> : null}
        {pickPasswords && state.stored ? (
          <Import
            stored={state.stored}
            sites={state.sites}
            google={state.google.status === 'connected'}
            busy={busy === 'import' || busy === 'own' || busy === 'sort' || busy === 'forget' ? busy : null}
            disabled={busy !== null}
            pick={pickPasswords}
            store={store}
            picks={door.logins}
            onOwn={own}
            onSignIn={importLogins}
            onSortAgain={sortAgain}
            onForget={forget}
          />
        ) : null}
        {state.sites.length === 0 ? (
          <Text style={styles.dim}>No sites yet. They come from your password file.</Text>
        ) : (
          siteRows(state.sites.filter((site) => !waitForYou.includes(site)))
        )}
      </FadeIn>
    </ScrollView>
  );
}

const STEP_ICONS: Record<DreamStep['state'], { name: IconName; color: string }> = {
  waiting: { name: 'circle.dotted', color: colors.dim },
  running: { name: 'circle.dotted', color: colors.accent },
  done: { name: 'checkmark.circle.fill', color: colors.good },
  failed: { name: 'exclamationmark.circle.fill', color: colors.danger },
  skipped: { name: 'minus.circle.fill', color: colors.dim },
};

/** A choice made before the start: a switch, and what it means as it stands. */
function Choice({ words, value, onChange, disabled }: {
  words: { label: string; on: string; off: string }; value: boolean; onChange: (value: boolean) => void; disabled: boolean;
}) {
  return (
    <View style={styles.ask}>
      <View style={styles.askWords}>
        <Text style={styles.stepLabel}>{words.label}</Text>
        <Text style={styles.stepDetail}>{value ? words.on : words.off}</Text>
      </View>
      <Switch
        accessibilityLabel={words.label}
        accessibilityHint={value ? words.on : words.off}
        value={value}
        onValueChange={onChange}
        disabled={disabled}
        trackColor={{ true: colors.good }}
      />
    </View>
  );
}

/** The steps of a dream: one line each, with a mark for where it stands. Nothing when
 * there is no step to show. */
function Steps({ steps }: { steps: DreamStep[] }) {
  if (steps.length === 0) return null;
  return (
    <View testID="steps" style={styles.steps}>
      {steps.map((step) => (
        <View key={step.key} accessible accessibilityLabel={`${step.label}: ${step.detail}`} style={styles.step}>
          {step.state === 'running' ? (
            <ActivityIndicator testID="step-running" size="small" color={colors.accent} style={styles.stepMark} />
          ) : (
            <View style={styles.stepMark}>
              <Icon name={STEP_ICONS[step.state].name} size={18} color={STEP_ICONS[step.state].color} />
            </View>
          )}
          <Text maxFontSizeMultiplier={2} style={[styles.stepLabel, step.state === 'waiting' && styles.stepWaiting]}>
            {step.label}
          </Text>
          <Text maxFontSizeMultiplier={2} style={styles.stepDetail}>
            {step.detail}
          </Text>
        </View>
      ))}
    </View>
  );
}

// The colour of each row's tile, from the iPhone's own palette.
const TILES = { google: '#0a84ff', bank: '#30d158', github: '#5e5ce6', site: '#ff9f0a' };

const styles = StyleSheet.create({
  // It fills the screen, so that the spinner of the first read sits in the middle of what is left.
  content: { flexGrow: 1, paddingHorizontal: space.l, paddingTop: space.s, gap: space.m },
  rest: { gap: space.m },
  dreaming: { flexGrow: 1, padding: space.l, gap: space.m, justifyContent: 'center' },
  dreamingBody: { alignItems: 'center', gap: space.s },
  dreamingTitle: { color: colors.text, ...type.heading, fontWeight: '700', marginTop: space.m, textAlign: 'center' },
  ends: { color: colors.text, ...type.lead, fontWeight: '600', textAlign: 'center' },
  centered: { textAlign: 'center' },
  skip: { marginTop: space.l },
  // As wide as the words above it allow, and no wider than a hand's width of text.
  steps: { alignSelf: 'stretch', maxWidth: 340, width: '100%', marginHorizontal: 'auto', marginVertical: space.s, gap: space.s },
  step: { flexDirection: 'row', alignItems: 'center', gap: space.s },
  stepMark: { width: 20, height: 20, alignItems: 'center', justifyContent: 'center' },
  stepLabel: { flex: 1, color: colors.text, ...type.body },
  stepWaiting: { color: colors.dim },
  stepDetail: { color: colors.dim, ...type.small },
  ask: { flexDirection: 'row', alignItems: 'center', gap: space.m },
  askWords: { flex: 1, gap: space.xs },
  hero: { alignItems: 'center', marginTop: -space.xs, marginBottom: -space.s },
  heroWords: { gap: space.xs, alignItems: 'center' },
  heroTitle: { color: colors.text, ...type.heading, fontWeight: '700', textAlign: 'center' },
  title: { color: colors.text, ...type.title, fontWeight: '700', letterSpacing: 0.4 },
  // A heading in plain words, as the iPhone writes them now: no small capitals.
  section: { color: colors.text, ...type.heading, fontWeight: '700', marginTop: space.m, marginLeft: space.xs },
  pair: { gap: space.xs },
  cardTitle: { color: colors.text, ...type.lead, fontWeight: '600' },
  input: {
    minHeight: CONTROL_HEIGHT, borderRadius: radius.control, backgroundColor: colors.fill, color: colors.text,
    fontSize: type.lead.fontSize, paddingHorizontal: space.l,
  },
  dim: { color: colors.dim, ...type.body },
});
