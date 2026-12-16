-- Step AH: the calendar in the persona.
--
-- The events of a user's Google calendar are stored since step AA, and nothing was made
-- of them. traits_compute_calendar counts three traits from them, inside the database and
-- with no model: how full the weeks are, at which hours things happen, and how much of
-- it is routine. persona_publish makes them with the other counted traits. No title and
-- no place goes into a trait: counts only.

-- What counts: an event with a time that has begun, that blocks the user's time (one they
-- declined does not), that they set up or said yes or maybe to, and that is a thing that
-- happens. An invitation nobody answered is not counted. Focus time, out of office and a
-- working location are settings, and an event that lasts whole days has no hour.
create function public.persona_calendar(p_user_id uuid, p_tz text)
returns table (starts_at timestamptz, day date, weekday int, start_minute int, end_minute int,
               minutes int, series_id text, has_place boolean, has_guests boolean, mine boolean)
language sql stable security invoker set search_path = ''
as $$
  select e.starts_at,
         (e.starts_at at time zone p_tz)::date,
         extract(isodow from e.starts_at at time zone p_tz)::int,
         (extract(hour from e.starts_at at time zone p_tz) * 60
            + extract(minute from e.starts_at at time zone p_tz))::int,
         -- When it ends by the clock, on the day it began: midnight for one that runs on.
         case when (e.ends_at at time zone p_tz)::date > (e.starts_at at time zone p_tz)::date then 1440
              else (extract(hour from e.ends_at at time zone p_tz) * 60
                    + extract(minute from e.ends_at at time zone p_tz))::int end,
         -- No longer than a day: one long event is not a week of meetings. Capped before it
         -- is made a whole number: an event may end thousands of years on.
         least(1440, extract(epoch from (e.ends_at - e.starts_at)) / 60)::int,
         e.series_id, e.place is not null, e.guests > 0, e.mine
  from public.google_calendar_events e
  where e.user_id = p_user_id and not e.all_day and e.status = 'confirmed' and e.busy
    and e.kind in ('default', 'fromGmail')
    and coalesce(e.my_answer, 'accepted') in ('accepted', 'tentative')
    and e.starts_at <= now();
$$;

create function public.traits_compute_calendar(p_user_id uuid, p_tz text default 'UTC')
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
declare
  c_maker constant text := 'sql:calendar_v1';
  v_events int;
  v_first timestamptz;
  v_last timestamptz;
  v_window tstzrange;
  v_confidence numeric;
  v_value jsonb;
begin
  if p_user_id is null then
    raise exception 'user_id is required';
  end if;
  if p_tz is null or not exists (select 1 from pg_catalog.pg_timezone_names z where z.name = p_tz) then
    raise exception 'unknown time zone';
  end if;

  -- One count at a time for a user: two at once would each leave their three traits.
  perform pg_advisory_xact_lock(hashtextextended('traits_compute_calendar:' || p_user_id::text, 0));
  delete from public.traits where user_id = p_user_id and maker = c_maker;

  select count(*), min(c.starts_at), max(c.starts_at) into v_events, v_first, v_last
  from public.persona_calendar(p_user_id, p_tz) c;
  if v_events < 5 then
    return jsonb_build_object('maker', c_maker, 'events', v_events, 'traits', 0);
  end if;
  v_window := tstzrange(v_first, v_last, '[]');
  v_confidence := least(1, v_events / 50.0);

  -- 1. How full the weeks are. Weekdays are 1 (Monday) to 7 (Sunday).
  with c as (
    select * from public.persona_calendar(p_user_id, p_tz)
  ), weeks as (
    -- Every week from the first event to the last, the empty ones too.
    select w.week, count(c.day) as events, coalesce(sum(c.minutes), 0) as minutes
    from generate_series(date_trunc('week', (select min(c.day) from c)::timestamp),
                         date_trunc('week', (select max(c.day) from c)::timestamp),
                         interval '7 days') as w(week)
    left join c on date_trunc('week', c.day::timestamp) = w.week
    group by 1
  ), days as (
    select c.weekday as d, count(*) as n from c group by 1
  )
  select jsonb_build_object(
      'events', v_events,
      'first', (select min(c.day) from c),
      'last', (select max(c.day) from c),
      'weeks', (select count(*) from weeks),
      'weeks_with_an_event', (select count(*) from weeks where weeks.events > 0),
      'events_a_week_median', (select round((percentile_cont(0.5) within group (order by weeks.events))::numeric, 1) from weeks),
      -- The lengths of a week's events added up: two at the same hour count twice.
      'event_hours_a_week_median', (select round(((percentile_cont(0.5) within group (order by weeks.minutes)) / 60.0)::numeric, 1) from weeks),
      'days_with_an_event', (select count(distinct c.day) from c),
      'by_weekday', (select jsonb_agg(coalesce(days.n, 0) order by g.d)
                     from generate_series(1, 7) as g(d) left join days on days.d = g.d),
      'busiest_weekday', (select days.d from days order by days.n desc, days.d limit 1),
      'weekend_share', round((select coalesce(sum(days.n), 0) from days where days.d >= 6)::numeric / v_events, 3)
    )
  into v_value;
  insert into public.traits (user_id, name, kind, maker, value, confidence, time_window)
  values (p_user_id, 'calendar_load', 'behaviour', c_maker, v_value, v_confidence, v_window);

  -- 2. At which hours things happen, by the clock of the time zone asked for.
  with c as (
    select * from public.persona_calendar(p_user_id, p_tz)
  ), hours as (
    select c.start_minute / 60 as h, count(*) as n from c group by 1
  ), per_day as (
    select c.day, min(c.start_minute) as first_start, max(c.end_minute) as last_end
    from c group by 1
  ), typical as (
    select (percentile_cont(0.5) within group (order by per_day.first_start))::int as first_start,
           (percentile_cont(0.5) within group (order by per_day.last_end))::int as last_end
    from per_day
  )
  select jsonb_build_object(
      'events', v_events,
      'time_zone', p_tz,
      'by_hour', (select jsonb_agg(coalesce(hours.n, 0) order by g.h)
                  from generate_series(0, 23) as g(h) left join hours on hours.h = g.h),
      'busiest_hour', (select hours.h from hours order by hours.n desc, hours.h limit 1),
      'before_9_share', round((select count(*) from c where c.start_minute < 540)::numeric / v_events, 3),
      'from_9_to_17_share', round((select count(*) from c where c.start_minute >= 540 and c.start_minute < 1020)::numeric / v_events, 3),
      'from_17_share', round((select count(*) from c where c.start_minute >= 1020)::numeric / v_events, 3),
      -- On a day with something on: when the first thing starts and the last one ends.
      'typical_first_start', (select to_char(make_interval(mins => least(1439, typical.first_start)), 'HH24:MI') from typical),
      'typical_last_end', (select to_char(make_interval(mins => least(1439, typical.last_end)), 'HH24:MI') from typical)
    )
  into v_value;
  insert into public.traits (user_id, name, kind, maker, value, confidence, time_window)
  values (p_user_id, 'calendar_hours', 'behaviour', c_maker, v_value, v_confidence, v_window);

  -- 3. How much of it is routine, and with whom.
  with c as (
    select * from public.persona_calendar(p_user_id, p_tz)
  )
  select jsonb_build_object(
      'events', v_events,
      'repeating_share', round(count(*) filter (where c.series_id is not null)::numeric / v_events, 3),
      'series', count(distinct c.series_id),
      'with_others_share', round(count(*) filter (where c.has_guests)::numeric / v_events, 3),
      'with_a_place_share', round(count(*) filter (where c.has_place)::numeric / v_events, 3),
      'set_up_by_the_user_share', round(count(*) filter (where c.mine)::numeric / v_events, 3),
      'minutes_median', round((percentile_cont(0.5) within group (order by c.minutes))::numeric, 0)
    )
  into v_value
  from c;
  insert into public.traits (user_id, name, kind, maker, value, confidence, time_window)
  values (p_user_id, 'calendar_routine', 'behaviour', c_maker, v_value, v_confidence, v_window);

  return jsonb_build_object('maker', c_maker, 'events', v_events, 'traits', 3);
end;
$$;

-- The calendar's traits go with the calendar: when the Google connection is removed,
-- names another account or loses the calendar, they are deleted with the events. As in
-- step AA, with the one line for the traits.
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
  end if;
  return null;
end;
$$;

-- Plaid (step AE): the page Plaid made is kept for a try only once. Two requests for the
-- same start address at the same moment each had a page made, and the second was dropped
-- without a word while its browser went on to it. Now the function says whether it kept
-- the page, and the plaid function sends no browser to a page it did not keep.
drop function public.plaid_link_begin(uuid, text);
create function public.plaid_link_begin(p_user_id uuid, p_link_token text)
returns boolean
language sql security invoker set search_path = ''
as $$
  with kept as (
    update public.plaid_links set link_token = p_link_token
    where user_id = p_user_id and link_token is null
    returning 1
  )
  select exists (select 1 from kept);
$$;
revoke all on function public.plaid_link_begin(uuid, text) from public, anon, authenticated;
grant execute on function public.plaid_link_begin(uuid, text) to service_role;

-- The publish, as before, with the calendar's traits counted in.
create or replace function public.persona_publish(
  p_user_id uuid, p_tz text, p_maker text, p_version integer, p_traits jsonb)
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
declare
  v_total integer;
  v_covered integer;
  v_left jsonb;
  v_counted jsonb;
  v_buying jsonb;
  v_calendar jsonb;
  v_purchases integer;
  v_stored jsonb;
  v_trait jsonb;
  v_label text;
  v_bad integer;
begin
  if p_maker is null or p_maker !~ '^model:[a-z0-9_.-]{1,60}$' then
    raise exception 'maker must be model: and a model id';
  end if;
  if p_version is null or p_version not between 1 and 999 then
    raise exception 'version must be 1 to 999';
  end if;
  if p_traits is null or jsonb_typeof(p_traits) <> 'array' then
    raise exception 'traits must be a list';
  end if;

  select count(*),
         count(*) filter (where l.state in ('labelled', 'sensitive')),
         jsonb_build_object(
           'sensitive', count(*) filter (where l.state = 'sensitive'),
           'unknown', count(*) filter (where l.state = 'unknown'),
           'unlabelled', count(*) filter (where l.event_id is null))
  into v_total, v_covered, v_left
  from public.persona_words(p_user_id) w
  left join public.event_labels l
    on l.event_id = w.id and l.maker = p_maker and l.version = p_version;
  if v_total > 0 and v_covered * 5 < v_total * 4 then
    raise exception 'labels cover % of % searches and purchases', v_covered, v_total;
  end if;

  -- Every event behind a subject or a brand must carry that subject or brand as its label.
  for v_trait in select t from jsonb_array_elements(p_traits) t loop
    if coalesce(jsonb_typeof(v_trait), '') <> 'object'
       or coalesce(jsonb_typeof(v_trait->'evidence'), '') <> 'array'
       or coalesce(v_trait->>'kind', '') not in ('interest', 'brand')
       or coalesce(v_trait->>'name', '') not like (v_trait->>'kind') || ':_%' then
      raise exception 'a trait is not valid';
    end if;
    v_label := substr(v_trait->>'name', length(v_trait->>'kind') + 2);
    select count(*) into v_bad
    from jsonb_array_elements_text(v_trait->'evidence') ev
    where not exists (
      select 1 from public.event_labels l
      where l.event_id::text = ev and l.user_id = p_user_id
        and l.maker = p_maker and l.version = p_version and l.state = 'labelled'
        and ((v_trait->>'kind' = 'interest' and l.subject = v_label)
          or (v_trait->>'kind' = 'brand' and l.brand = v_label)));
    if v_bad > 0 then
      raise exception 'a trait holds evidence that its labels do not support';
    end if;
  end loop;

  perform set_config('persona.label_scope', p_maker || '|' || p_version, true);
  v_counted := public.traits_compute_behaviour(p_user_id, p_tz);
  v_buying := public.traits_compute_buying(p_user_id, p_tz);
  v_calendar := public.traits_compute_calendar(p_user_id, p_tz);
  -- Every purchase in the persona, whether or not its order is known.
  select count(*) into v_purchases from public.persona_events(p_user_id) e where e.type = 'purchased';
  v_stored := public.traits_store(p_user_id, p_maker, p_traits);
  perform set_config('persona.label_scope', '', true);

  insert into public.persona_published (user_id, maker, version, tz, left_out)
  values (p_user_id, p_maker, p_version, p_tz, v_left)
  on conflict (user_id) do update
    set maker = excluded.maker, version = excluded.version, tz = excluded.tz,
        left_out = excluded.left_out, published_at = now();

  return jsonb_build_object('maker', p_maker,
                            'counted', (v_counted->>'traits')::integer + (v_buying->>'traits')::integer
                                         + (v_calendar->>'traits')::integer,
                            'stored', v_stored->'stored', 'searches', v_counted->'searches',
                            'purchases', v_purchases, 'orders', v_buying->'orders',
                            'calendar_events', v_calendar->'events',
                            'left_out', v_left);
end;
$$;

revoke all on function public.persona_calendar(uuid, text) from public, anon, authenticated;
revoke all on function public.traits_compute_calendar(uuid, text) from public, anon, authenticated;
grant execute on function public.persona_calendar(uuid, text) to service_role;
grant execute on function public.traits_compute_calendar(uuid, text) to service_role;
