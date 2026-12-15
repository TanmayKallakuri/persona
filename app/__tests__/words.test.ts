import type { Dream, Site } from '../src/door';
import { canStartDream, dreamEnds, dreamLines, dreamProgress, errorLine, siteName, statusLine, when } from '../src/words';

const site = (status: Site['status'], paused = false): Site => ({ site: 'amazon', status, paused });
const dream = (more: Partial<Dream>): Dream => ({ status: 'open', startedAt: null, finishedAt: null, sites: 2, sitesRead: 1, ...more });

test('a site has a name people know, or its key with a capital', () => {
  expect(siteName('ebay')).toBe('eBay');
  expect(siteName('bestbuy')).toBe('Best Buy');
  expect(siteName('target')).toBe('Target');
});

test('every status has its own line, and a pause is said first', () => {
  const lines = (['not_connected', 'new', 'signed_in', 'needs_sign_in', 'unknown'] as const).map((s) => statusLine(site(s)));
  expect(new Set(lines).size).toBe(5);
  expect(statusLine(site('signed_in'))).toBe('Signed in');
  expect(statusLine(site('signed_in', true))).toMatch(/^Paused/);
});

test('every refusal has its own sentence and none is a backend message', () => {
  const codes = ['sign_in_first', 'not_approved', 'site_stopped', 'one_dream_a_day', 'no_site_signed_in', 'offline', 'unknown'] as const;
  const lines = codes.map(errorLine);
  expect(new Set(lines).size).toBe(codes.length);
  for (const line of lines) {
    expect(line).not.toMatch(/app_|jwt|permission|exception|_/i);
    expect(line.endsWith('.')).toBe(true);
  }
});

test('a moment is written in the phone\'s own time', () => {
  const local = new Date(2026, 11, 12, 21, 5); // 12 December 2026, 9:05 pm on this machine
  expect(when(local.toISOString())).toBe('12 Dec, 9:05 pm');
  expect(when(new Date(2026, 0, 3, 0, 30).toISOString())).toBe('3 Jan, 12:30 am');
  expect(when(new Date(2026, 0, 3, 12, 0).toISOString())).toBe('3 Jan, 12:00 pm');
  expect(when(null)).toBe('');
  expect(when('not a date')).toBe('');
});

test('the dream card says what is happening', () => {
  expect(dreamLines(null).title).toBe('No dream yet');
  const open = dreamLines(dream({ startedAt: new Date(2026, 11, 12, 21, 5).toISOString() }));
  expect(open.title).toBe('Dreaming');
  expect(open.detail).toBe('Started 12 Dec, 9:05 pm. 1 of 2 sites read so far. This takes about a day. You can close the app.');
  expect(dreamLines(dream({ sites: 1, sitesRead: 0 })).detail).toMatch(/^0 of 1 site read so far\./);
  const done = dreamLines(dream({ status: 'finished', finishedAt: new Date(2026, 11, 13, 8, 0).toISOString(), sitesRead: 2 }));
  expect(done).toEqual({ title: 'Last dream finished', detail: '13 Dec, 8:00 am. 2 of 2 sites read.' });
  expect(dreamLines(dream({ status: 'stopped' })).title).toBe('Last dream stopped early');
  expect(dreamLines(dream({ status: 'unknown' })).title).toBe('Dream status not known');
});

test('a dream can be started with a signed-in site that is not paused and no dream running', () => {
  expect(canStartDream([site('signed_in')], null)).toBe(true);
  expect(canStartDream([site('signed_in')], dream({ status: 'finished' }))).toBe(true);
  expect(canStartDream([site('signed_in')], dream({ status: 'open' }))).toBe(false);
  expect(canStartDream([site('signed_in', true)], null)).toBe(false);
  expect(canStartDream([site('new'), site('needs_sign_in'), site('not_connected')], null)).toBe(false);
  expect(canStartDream([], null)).toBe(false);
});

test('the time an open dream still has is counted as a day from its start', () => {
  const start = Date.UTC(2026, 11, 14, 20, 0, 0);
  const open = dream({ startedAt: new Date(start).toISOString() });
  const after = (ms: number) => dreamEnds(open, start + ms);
  const MIN = 60_000;
  const HOUR = 60 * MIN;
  expect(after(0)).toBe('Ends in about 24 h');
  expect(after(1)).toBe('Ends in about 24 h');
  expect(after(MIN)).toBe('Ends in about 23 h 59 min');
  expect(after(HOUR)).toBe('Ends in about 23 h');
  expect(after(23 * HOUR + 30 * MIN)).toBe('Ends in about 30 min');
  expect(after(24 * HOUR - 30_000)).toBe('Ends in about 1 min');
  expect(after(24 * HOUR - 1)).toBe('Ends in about 1 min');
  // Past the day it does not count below nothing, and does not say it is over.
  expect(after(24 * HOUR)).toBe('Taking longer than a day. Still dreaming.');
  expect(after(30 * HOUR)).toBe('Taking longer than a day. Still dreaming.');
  // A phone whose clock is behind the backend's never shows more than a day.
  expect(after(-2 * HOUR)).toBe('Ends in about 24 h');
});

test('a dream whose start is not known gives no time left', () => {
  expect(dreamEnds(dream({ startedAt: null }), Date.now())).toBe('This takes about a day.');
  expect(dreamEnds(dream({ startedAt: 'not a date' }), Date.now())).toBe('This takes about a day.');
});

test('what an open dream has read is said with the right word for one site', () => {
  expect(dreamProgress(dream({ sites: 1, sitesRead: 0 }))).toBe('0 of 1 site read so far. You can close the app.');
  expect(dreamProgress(dream({ sites: 3, sitesRead: 2 }))).toBe('2 of 3 sites read so far. You can close the app.');
});
