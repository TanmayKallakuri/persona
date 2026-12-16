-- Step AA: the calendar of a connected Google account.
--
-- A user who connected Google (step Z) agreed that Persona reads their calendar. This step
-- keeps what one read saw, in a table of its own: a source has its own shape and is not
-- pressed into the events of the shop sites.
--
-- 1. google_calendar_events holds the events of the user's own calendar as the last read
--    saw them: when, what it is called, where, and a few counts. Never a description, a
--    guest's name or address, a link or an attachment: the google function does not even
--    ask Google for those, and it takes links out of a title and a place, where a join
--    link with its passcode is often pasted. The table refuses a title or a place that
--    still holds one.
-- 2. google_calendar_reads holds one row for a user: what the last read covered.
-- 3. google_calendar_replace is the one way in, for the pipeline's role too: that role
--    reads the two tables and writes them through this function only. The google
--    function calls it once for a read, with everything the read saw. The user's rows are
--    replaced as a whole in one transaction, and two reads for one user wait for each
--    other, so the table is never half of one read and half of another. It takes the
--    Google account from the user's own connection, never from its caller.
-- 4. A read is kept only for the connection it was read with. google_refresh_token now
--    also says which Vault secret the token is, the google function hands that back with
--    the events, and the read is refused when the user's connection is no longer that one
--    (another account was connected while Google was being asked), is not connected, or
--    no longer holds the calendar scope.
-- 5. The rows go with the account (on delete cascade), and with the Google connection:
--    when it is removed, names another Google account, or no longer holds the calendar
--    scope, the calendar that was read goes.
--
-- Nothing here is shown in the app yet, and no dream starts a read yet: a founder starts
-- one by hand (scripts/read_google_calendar.py).

do $$
begin
  if to_regclass('public.google_connections') is null then
    raise exception 'apply the step Z migration (step_z_google) first';
  end if;
end;
$$;

create table public.google_calendar_events (
  user_id uuid not null references auth.users (id) on delete cascade,
  -- The Google account the event was read from.
  google_sub text not null
    constraint google_calendar_events_sub check (google_sub ~ '^[0-9]{1,40}$'),
  -- Google's id of the event. One meeting of a repeating series has an id of its own.
  event_id text not null
    -- Printable characters with no blank, as Google writes an id.
    constraint google_calendar_events_id check (char_length(event_id) between 1 and 1024 and event_id !~ '[^!-~]'),
  -- The series it belongs to, when it repeats.
  series_id text
    constraint google_calendar_events_series check (
      series_id is null or (char_length(series_id) between 1 and 1024 and series_id !~ '[^!-~]')),
  status text not null
    constraint google_calendar_events_status check (status in ('confirmed', 'tentative')),
  -- A line of plain text: no link (a join link carries its passcode) and no control
  -- character.
  title text
    constraint google_calendar_events_title check (
      title is null or (char_length(title) between 1 and 500 and title !~ '://' and title !~ '[\u0001-\u001f\u007f]')),
  place text
    constraint google_calendar_events_place check (
      place is null or (char_length(place) between 1 and 500 and place !~ '://' and place !~ '[\u0001-\u001f\u007f]')),
  -- An event with a time has starts_at and ends_at. One that lasts whole days has
  -- start_date and end_date, and the end date is the first day after it.
  all_day boolean not null,
  starts_at timestamptz,
  ends_at timestamptz,
  start_date date,
  end_date date,
  -- The time zone the calendar shows the event in: an IANA name, as Google gives it.
  time_zone text
    constraint google_calendar_events_zone check (time_zone is null or time_zone ~ '^[A-Za-z0-9_+/-]{1,64}$'),
  -- Google's kind of event: default, outOfOffice, focusTime, workingLocation, fromGmail. A
  -- birthday is not kept: it is called by another person's name.
  kind text not null default 'default'
    constraint google_calendar_events_kind check (kind ~ '^[A-Za-z]{1,40}$' and kind <> 'birthday'),
  -- Whether the event blocks the user's time. One marked free does not, and neither does
  -- one the user declined.
  busy boolean not null,
  -- Whether the user set the event up.
  mine boolean not null,
  -- How many other people are invited. A number only, and rooms are not people.
  guests integer not null
    constraint google_calendar_events_guests check (guests between 0 and 100000),
  -- What the user answered to the invitation: accepted, declined, tentative, needsAction.
  my_answer text
    constraint google_calendar_events_answer check (
      my_answer is null or my_answer in ('accepted', 'declined', 'tentative', 'needsAction')),
  made_at timestamptz,
  changed_at timestamptz,
  read_at timestamptz not null default now(),
  primary key (user_id, event_id),
  constraint google_calendar_events_when check (
    (all_day and start_date is not null and end_date is not null and end_date >= start_date
       and starts_at is null and ends_at is null)
    or (not all_day and starts_at is not null and ends_at is not null and ends_at >= starts_at
       and start_date is null and end_date is null))
);
comment on table public.google_calendar_events is
  'The events of a user''s own Google calendar as the last read saw them: time, title, place and counts. No description, no guest''s name or address, no link.';
create index google_calendar_events_time on public.google_calendar_events (user_id, starts_at);

create table public.google_calendar_reads (
  user_id uuid primary key references auth.users (id) on delete cascade,
  google_sub text not null
    constraint google_calendar_reads_sub check (google_sub ~ '^[0-9]{1,40}$'),
  -- What the read asked Google for: events that end after read_from and start before read_to.
  read_from timestamptz not null,
  read_to timestamptz not null,
  events integer not null constraint google_calendar_reads_events check (events >= 0),
  -- True when the calendar held more than one read takes: the latest events are missing.
  cut_short boolean not null default false,
  read_at timestamptz not null default now(),
  constraint google_calendar_reads_window check (read_to > read_from)
);
comment on table public.google_calendar_reads is
  'What the last read of a user''s Google calendar covered: one row for a user.';

alter table public.google_calendar_events enable row level security;
alter table public.google_calendar_reads enable row level security;
revoke all on table public.google_calendar_events, public.google_calendar_reads
  from public, anon, authenticated, service_role;
-- The pipeline's role reads what was kept (the persona is made from it later). It writes
-- through google_calendar_replace only, which runs with its owner's rights.
grant select on table public.google_calendar_events, public.google_calendar_reads to service_role;

-- ---------------------------------------------------------------------------------------
-- One read replaces what was kept for the user.

-- The reply of step Z's function, with the id of the Vault secret added: which connection
-- the token is. The id is not the token.
create or replace function public.google_refresh_token(p_user_id uuid)
returns jsonb
language plpgsql stable security invoker set search_path = ''
as $$
declare
  v_connection public.google_connections%rowtype;
  v_token text;
begin
  select * into v_connection from public.google_connections c
  where c.user_id = p_user_id and c.status = 'connected';
  if not found then
    raise exception 'Google is not connected for this user';
  end if;
  select d.decrypted_secret into v_token from vault.decrypted_secrets d
  where d.id = v_connection.token_secret;
  if v_token is null then
    raise exception 'Google is not connected for this user';
  end if;
  return jsonb_build_object(
    'refresh_token', v_token, 'scopes', to_jsonb(v_connection.scopes),
    'token_secret', v_connection.token_secret);
end;
$$;

create function public.google_calendar_replace(
  p_user_id uuid, p_token_secret uuid, p_from timestamptz, p_to timestamptz, p_events jsonb,
  p_cut_short boolean default false
)
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_sub text;
  v_count integer;
begin
  if p_from is null or p_to is null or p_to <= p_from then
    raise exception 'the read has no window';
  end if;
  if p_events is null or jsonb_typeof(p_events) <> 'array' then
    raise exception 'events must be a list';
  end if;
  if jsonb_array_length(p_events) > 10000 then
    raise exception 'too many events for one read';
  end if;
  -- Whose calendar this is comes from the user's own connection, not from the caller, and
  -- it has to be the connection the read was made with: the same token, still connected,
  -- still allowed to read the calendar. The row is locked to the end of the transaction,
  -- so the account cannot change under a read that is being kept, and a second read for
  -- the same user waits here for the first.
  select c.google_sub into v_sub from public.google_connections c
  where c.user_id = p_user_id and c.status = 'connected'
    and c.token_secret = p_token_secret
    and 'https://www.googleapis.com/auth/calendar.events.readonly' = any (c.scopes)
  for no key update;
  if v_sub is null then
    raise exception 'this is not the connection the calendar was read with';
  end if;

  delete from public.google_calendar_events e where e.user_id = p_user_id;
  -- A value of the wrong kind, or one a column refuses, fails the whole read: nothing is
  -- kept from a read that is not understood.
  insert into public.google_calendar_events
    (user_id, google_sub, event_id, series_id, status, title, place, all_day, starts_at,
     ends_at, start_date, end_date, time_zone, kind, busy, mine, guests, my_answer,
     made_at, changed_at)
  select p_user_id, v_sub, r.event_id, r.series_id, r.status, r.title, r.place, r.all_day,
         r.starts_at, r.ends_at, r.start_date, r.end_date, r.time_zone,
         coalesce(r.kind, 'default'), r.busy, r.mine, r.guests, r.my_answer, r.made_at, r.changed_at
  from jsonb_to_recordset(p_events) as r(
    event_id text, series_id text, status text, title text, place text, all_day boolean,
    starts_at timestamptz, ends_at timestamptz, start_date date, end_date date,
    time_zone text, kind text, busy boolean, mine boolean, guests integer, my_answer text,
    made_at timestamptz, changed_at timestamptz);
  get diagnostics v_count = row_count;

  insert into public.google_calendar_reads (user_id, google_sub, read_from, read_to, events, cut_short, read_at)
  values (p_user_id, v_sub, p_from, p_to, v_count, coalesce(p_cut_short, false), now())
  on conflict (user_id) do update
    set google_sub = excluded.google_sub, read_from = excluded.read_from, read_to = excluded.read_to,
        events = excluded.events, cut_short = excluded.cut_short, read_at = excluded.read_at;

  return jsonb_build_object('events', v_count);
end;
$$;

-- ---------------------------------------------------------------------------------------
-- The calendar goes with the Google connection it was read from.

create function public.google_calendar_forget()
returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  -- The connection is removed, names another Google account now, or was made again
  -- without the calendar.
  if tg_op = 'DELETE' or new.google_sub is distinct from old.google_sub
     or not ('https://www.googleapis.com/auth/calendar.events.readonly' = any (new.scopes)) then
    delete from public.google_calendar_events e where e.user_id = old.user_id;
    delete from public.google_calendar_reads r where r.user_id = old.user_id;
  end if;
  return null;
end;
$$;

create trigger google_calendar_forget
  after delete or update of google_sub, scopes on public.google_connections
  for each row execute function public.google_calendar_forget();

-- google_refresh_token keeps the grants it had: create or replace does not change them.
revoke all on function public.google_calendar_replace(uuid, uuid, timestamptz, timestamptz, jsonb, boolean) from public, anon, authenticated;
grant execute on function public.google_calendar_replace(uuid, uuid, timestamptz, timestamptz, jsonb, boolean) to service_role;
revoke all on function public.google_calendar_forget() from public, anon, authenticated, service_role;
