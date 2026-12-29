-- Step CB: what a person did is evidence too, not only what they bought.
--
-- A dream reads the calendar of the connected Google account and keeps its events (step
-- AA), and three habits are counted from them (step AH). What the events were about reached
-- no trait: every interest came from shopping, the mail's receipts and the chat. A founder's
-- word of 29 December 2026: go beyond shopping.
--
-- 1. calendar_to_events makes one event of each title and month in what a read kept: the
--    line google_calendar, the type booked, the collector api. A weekly class is one event
--    a month and not four, so that a repeated meeting does not outweigh everything else.
--    It is made inside google_calendar_replace, in the same transaction as the read, so no
--    Edge Function changes and the pipeline is still told counts only.
--    What counts is what the person did, as in persona_calendar: begun, confirmed, not
--    declined and not unanswered, no focus time, no working location. A whole day counts
--    here, because a trip or a conference is one, although it blocks no time.
-- 2. An event stays when its day leaves the window of a read (a year back), like a purchase
--    does. It goes when a read no longer finds it in the window: it was moved, renamed,
--    declined or taken out of the calendar.
-- 3. persona_words hands these events out as the kind calendar, to be labelled like every
--    other item. persona_events keeps one under a label scope only when it is labelled, so
--    a title marked sensitive is in no trait, for every model (step CA).
-- 4. They go with the Google connection, with the calendar, and so does every trait that
--    has one of them behind it. The next dream makes the traits again from what is left.
-- 5. dream_kept and chat_context do not count them as things kept from sites.
--
-- What is stored is the title and when it began: no place, no guest and no length.
--
-- ORDER: the pipeline that knows the kind calendar has to be live before this is applied.
-- An older one would label a title as if it were something the person shopped for.

insert into public.site_registry (site, summary) values
  ('google_calendar', 'What a person did, by the titles in their Google calendar.')
on conflict (site) do nothing;

-- One event for a title and a month.
create unique index events_calendar_once
  on public.events (user_id, item_ref)
  where site = 'google_calendar';

-- What the person did, out of the events the last read kept: one row for a title and a
-- month, with the first moment of it. Months are UTC months.
create function public.calendar_done(p_user_id uuid)
returns table (item_ref text, title text, at timestamptz)
language sql stable security invoker set search_path = ''
as $$
  select distinct on (d.item_ref) d.item_ref, d.title, d.at
  from (
    select md5(lower(btrim(e.title))) || ':' || to_char(w.at at time zone 'UTC', 'YYYY-MM') as item_ref,
           btrim(e.title) as title, w.at
    from public.google_calendar_events e
    cross join lateral (select coalesce(e.starts_at, e.start_date::timestamp at time zone 'UTC') as at) w
    where e.user_id = p_user_id and btrim(e.title) <> '' and e.status = 'confirmed'
      and (e.busy or e.all_day)
      and e.kind in ('default', 'fromGmail')
      and coalesce(e.my_answer, 'accepted') in ('accepted', 'tentative')
      and w.at <= now()
  ) d
  order by d.item_ref, d.at;
$$;

-- Bring the line google_calendar up to what a read kept. p_from is the start of the read's
-- window. Of a read that was cut short nothing is taken away: what it did not see may be
-- there all the same.
create function public.calendar_to_events(p_user_id uuid, p_from timestamptz, p_cut_short boolean)
returns void
language plpgsql security invoker set search_path = ''
as $$
begin
  if not coalesce(p_cut_short, false) then
    delete from public.events e
    where e.user_id = p_user_id and e.site = 'google_calendar' and e.occurred_at >= p_from
      and e.item_ref not in (select d.item_ref from public.calendar_done(p_user_id) d);
  end if;
  insert into public.events (user_id, site, collector, type, occurred_at, item_ref, payload)
  select p_user_id, 'google_calendar', 'api', 'booked', d.at, d.item_ref, jsonb_build_object('name', d.title)
  from public.calendar_done(p_user_id) d
  on conflict do nothing;
end;
$$;

-- Both run inside google_calendar_replace only, with its owner's rights.
revoke all on function public.calendar_done(uuid) from public, anon, authenticated, service_role;
revoke all on function public.calendar_to_events(uuid, timestamptz, boolean) from public, anon, authenticated, service_role;

-- google_calendar_replace as in step_aa_google_calendar, with one line more: the events for the persona.
create or replace function public.google_calendar_replace(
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

  perform public.calendar_to_events(p_user_id, p_from, p_cut_short);

  return jsonb_build_object('events', v_count);
end;
$$;

-- google_calendar_forget as in step_ah_calendar_traits, with the line google_calendar and the traits that stand on it.
create or replace function public.google_calendar_forget()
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
    delete from public.traits t where t.user_id = old.user_id and t.maker = 'sql:calendar_v1';
    delete from public.traits t
    where t.user_id = old.user_id and t.maker like 'model:%'
      and exists (
        select 1 from public.events e
        where e.user_id = old.user_id and e.site = 'google_calendar' and e.id = any (t.evidence));
    delete from public.events e where e.user_id = old.user_id and e.site = 'google_calendar';
  end if;
  return null;
end;
$$;

-- persona_words as in step_av_chat_notes_feed_the_dream, with what the person did.
create or replace function public.persona_words(p_user_id uuid)
returns table (id uuid, occurred_at timestamptz, kind text, words text, has_time boolean)
language sql stable security invoker set search_path = ''
as $$
  select s.id, s.occurred_at, 'searched', s.keywords, true
  from public.persona_searches(p_user_id) s
  union all
  select p.id, p.occurred_at, 'purchased', p.name, p.has_time
  from public.persona_purchases(p_user_id) p
  union all
  -- The day of the read is not a time of day.
  select e.id, e.occurred_at, 'saved', btrim(e.payload->>'name'), false
  from public.events e
  where e.user_id = p_user_id and e.type = 'saved'
    and jsonb_typeof(e.payload->'name') = 'string'
    and btrim(e.payload->>'name') <> ''
    and not exists (
      select 1 from public.site_registry s where s.site = e.site and s.practice
    )
  union all
  -- An item the person looked at, exactly as a saved one.
  select e.id, e.occurred_at, 'viewed', btrim(e.payload->>'name'), false
  from public.events e
  where e.user_id = p_user_id and e.type = 'viewed'
    and jsonb_typeof(e.payload->'name') = 'string'
    and btrim(e.payload->>'name') <> ''
    and not exists (
      select 1 from public.site_registry s where s.site = e.site and s.practice
    )
  union all
  -- What the person said in the chat, only with a note of the same user behind it. The
  -- time a note was kept is no time of shopping.
  select e.id, e.occurred_at, 'said', btrim(e.payload->>'text'), false
  from public.events e
  where e.user_id = p_user_id and e.type = 'said' and e.collector = 'chat'
    and jsonb_typeof(e.payload->'text') = 'string'
    and btrim(e.payload->>'text') <> ''
    and exists (
      select 1 from public.chat_notes c
      where c.id::text = e.payload->>'note_id' and c.user_id = e.user_id
    )
    and not exists (
      select 1 from public.site_registry s where s.site = e.site and s.practice
    )
  union all
  -- What the person did, by the title in their calendar. The hour is not handed out: the
  -- parts of the week in a trait are those of searches.
  select e.id, e.occurred_at, 'calendar', e.payload->>'name', false
  from public.events e
  where e.user_id = p_user_id and e.site = 'google_calendar' and e.type = 'booked';
$$;

-- persona_events as in step_ca_sensitive_for_every_model, with one line more.
create or replace function public.persona_events(p_user_id uuid)
returns setof public.events
language sql stable security invoker set search_path = ''
as $$
  select e.* from public.events e
  where e.user_id = p_user_id
    and not exists (
      select 1 from public.site_registry s where s.site = e.site and s.practice
    )
    -- A said event with no note of the same user behind it is never one of them.
    and (
      e.type <> 'said'
      or exists (
        select 1 from public.chat_notes c
        where c.id::text = e.payload->>'note_id' and c.user_id = e.user_id
      )
    )
    and (
      coalesce(current_setting('persona.label_scope', true), '') = ''
      or (e.type not in ('searched', 'purchased', 'saved', 'viewed', 'said') and e.site <> 'google_calendar')
      -- A search with no words, exactly as before this step.
      or (e.type = 'searched'
          and not (jsonb_typeof(e.payload->'keywords') = 'string'
                   and btrim(e.payload->>'keywords') <> ''))
      or (not public.event_marked_sensitive(e.id) and exists (
        select 1 from public.event_labels l
        where l.event_id = e.id and l.state = 'labelled'
          and l.maker || '|' || l.version = current_setting('persona.label_scope', true)
      ))
    );
$$;

-- dream_kept as in step_bj_dream_reads, with one name more in the list of lines that are no sites.
create or replace function public.dream_kept(p_dream_id uuid)
returns jsonb
language sql stable security definer set search_path = ''
as $$
  with d as (
    select x.id, x.user_id, x.created_at as began, coalesce((
      select min(n.created_at) from public.dreams n
      where n.user_id = x.user_id and n.created_at > x.created_at), 'infinity') as until
    from public.dreams x where x.id = p_dream_id)
  select jsonb_build_object(
    'calendar_events', (
      select r.events from public.google_calendar_reads r
      where r.user_id = d.user_id and r.read_at >= d.began and r.read_at < d.until),
    'mail_purchases', (
      select count(*) from public.events e
      where e.user_id = d.user_id and e.site = 'gmail'
        and e.captured_at >= d.began and e.captured_at < d.until),
    'bank_purchases', (
      select count(*) from public.events e
      where e.user_id = d.user_id and e.site in ('plaid', 'plaid_sandbox')
        and e.captured_at >= d.began and e.captured_at < d.until),
    'site_items', (
      select count(*) from public.events e
      where e.user_id = d.user_id and e.site not in ('gmail', 'plaid', 'plaid_sandbox', 'chat', 'google_calendar')
        and e.captured_at >= d.began and e.captured_at < d.until),
    'traits', (
      select nullif(count(*), 0) from public.traits t
      where t.user_id = d.user_id and t.computed_at >= d.began and t.computed_at < d.until))
  from d;
$$;

-- chat_context as in step_bl_chat_two_dreams, with the same.
create or replace function public.chat_context(p_user_id uuid)
returns jsonb
language plpgsql stable security definer set search_path = ''
as $$
declare
  v_dream public.dreams%rowtype;
  c_traits constant integer := 60;
begin
  select * into v_dream from public.dreams d
  where d.user_id = p_user_id order by d.created_at desc limit 1;

  return jsonb_build_object(
    'now', now(),
    -- The newest dream, and the one before it: a person asks about the last one that ended
    -- while a new one runs.
    'dream', public.chat_dream_of(v_dream.id),
    'dream_before', public.chat_dream_of((
      select d.id from public.dreams d
      where d.user_id = p_user_id and d.created_at < v_dream.created_at
      order by d.created_at desc limit 1)),
    'connected', jsonb_build_object(
      'google', exists (
        select 1 from public.google_connections g
        where g.user_id = p_user_id and g.status = 'connected'),
      'bank', exists (select 1 from public.plaid_items i where i.user_id = p_user_id),
      'sites', (
        select count(*) from public.account_connections c
        where c.user_id = p_user_id and c.status = 'signed_in')
    ),
    -- Everything held on the person, as numbers.
    'held', jsonb_build_object(
      'calendar_events', (
        select count(*) from public.google_calendar_events g where g.user_id = p_user_id),
      'mail_purchases', (
        select count(*) from public.events e where e.user_id = p_user_id and e.site = 'gmail'),
      'bank_purchases', (
        select count(*) from public.events e
        where e.user_id = p_user_id and e.site in ('plaid', 'plaid_sandbox')),
      'items_from_sites', (
        select count(*) from public.events e
        where e.user_id = p_user_id and e.site not in ('gmail', 'plaid', 'plaid_sandbox', 'chat', 'google_calendar')),
      'things_said_in_chat', (
        select count(*) from public.events e where e.user_id = p_user_id and e.site = 'chat'),
      'traits', (select count(*) from public.traits t where t.user_id = p_user_id)
    ),
    -- The traits, the surest first. A name is kind:label. A value holds counts and months.
    'traits', coalesce((
      select jsonb_agg(jsonb_build_object(
        'kind', s.kind, 'name', s.name, 'confidence', s.confidence, 'value', s.value)
        order by s.confidence desc, s.name)
      from (
        select t.kind, t.name, t.confidence, t.value from public.traits t
        where t.user_id = p_user_id
        order by t.confidence desc, t.name
        limit c_traits
      ) s), '[]'::jsonb)
  );
end;
$$;
