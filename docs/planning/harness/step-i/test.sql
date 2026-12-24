do $outer$
declare
  u uuid := '582f389f-353a-4cdc-bd07-af3a8bfe7772';
  fn text;
  r jsonb; r2 jsonb; inp jsonb; p jsonb; ids jsonb; many jsonb; practice_id uuid;
  problems text := ''; n int; n_events int; n_events_after int; x record; c record;
  refused int := 0; tried int := 0; shape text;
begin
  select count(*) into n_events from public.events;
  execute $mig$-- Step I: the first persona. Traits, each with the events behind it.
--
-- 1. A site can be marked as a practice site. Its events are demo data: they are stored
--    and traced like any others, and they are left out of every trait and of the persona.
-- 2. A trait records its kind and what made it.
-- 3. traits_compute_behaviour makes traits by counting, inside the database, from a
--    user's searches. No model is involved and nothing leaves the database.
-- 4. trait_inputs gives the least a model needs to label a user's searches, with the
--    part of the week each search fell in.
-- 5. traits_store stores model-made traits after checking that every evidence id is one
--    of that user's own events.
-- 6. persona_read gives a user's traits with the events behind each, for the page.

alter table public.site_registry
  add column practice boolean not null default false;
comment on column public.site_registry.practice is
  'True for a site built for automation practice. Its events are demo data and are left out of every trait and of the persona.';

update public.site_registry set practice = true
where site in ('practicesoftwaretesting', 'automationexercise', 'lambdatest-playground');

alter table public.traits
  add column kind text not null default 'behaviour'
    constraint traits_kind check (kind in ('behaviour', 'interest', 'brand')),
  add column maker text not null default 'unknown'
    constraint traits_maker check (maker ~ '^[a-z0-9_.:-]{1,80}$');
comment on column public.traits.maker is
  'What made the trait: sql:<name> for counting in the database, model:<model id> for a model.';
create index traits_user_maker on public.traits (user_id, maker);

-- A user's events that may go into a persona: everything except practice sites.
create or replace function public.persona_events(p_user_id uuid)
returns setof public.events
language sql stable security invoker set search_path = ''
as $$
  select e.* from public.events e
  where e.user_id = p_user_id
    and not exists (
      select 1 from public.site_registry s where s.site = e.site and s.practice
    );
$$;

-- Which part of the week a moment falls in, in the user's own time zone. The five slots
-- cover the whole week. They are named by the clock, not by what the person is doing:
-- when a user works is not known yet.
create or replace function public.time_slot(p_at timestamptz, p_tz text)
returns text
language sql stable security invoker set search_path = ''
as $$
  select case
    when extract(hour from l.ts) >= 23 or extract(hour from l.ts) < 6 then 'night'
    when extract(isodow from l.ts) >= 6 then 'weekend_day'
    when extract(hour from l.ts) < 9 then 'weekday_early'
    when extract(hour from l.ts) < 17 then 'weekday_daytime'
    else 'weekday_evening'
  end
  from (select p_at at time zone p_tz as ts) l;
$$;

create or replace function public.traits_compute_behaviour(p_user_id uuid, p_tz text default 'UTC')
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
declare
  c_maker constant text := 'sql:behaviour_v1';
  v_n int;
  v_first timestamptz;
  v_last timestamptz;
  v_window tstzrange;
  v_recent uuid[];
  v_ids uuid[];
  v_value jsonb;
  v_k int;
  v_made int := 0;
begin
  if p_user_id is null then
    raise exception 'user_id is required';
  end if;
  if p_tz is null or not exists (select 1 from pg_catalog.pg_timezone_names z where z.name = p_tz) then
    raise exception 'unknown time zone';
  end if;

  delete from public.traits where user_id = p_user_id and maker = c_maker;

  select count(*), min(e.occurred_at), max(e.occurred_at) into v_n, v_first, v_last
  from public.persona_events(p_user_id) e where e.type = 'searched';
  if v_n < 20 then
    return jsonb_build_object('maker', c_maker, 'searches', v_n, 'traits', 0);
  end if;
  v_window := tstzrange(v_first, v_last, '[]');
  select array_agg(r.id) into v_recent from (
    select e.id from public.persona_events(p_user_id) e
    where e.type = 'searched' order by e.occurred_at desc limit 200
  ) r;

  -- 1. From a search to a purchase.
  select jsonb_build_object(
      'searches', count(*),
      'clicked', count(*) filter (where e.payload->'clicked' = 'true'::jsonb),
      'added_to_cart', count(*) filter (where e.payload->'added_to_cart' = 'true'::jsonb),
      'purchased', count(*) filter (where e.payload->'purchased' = 'true'::jsonb),
      'abandoned', count(*) filter (where e.payload->'abandoned' = 'true'::jsonb),
      'clicked_share', round(count(*) filter (where e.payload->'clicked' = 'true'::jsonb)::numeric / count(*), 3),
      'added_to_cart_share', round(count(*) filter (where e.payload->'added_to_cart' = 'true'::jsonb)::numeric / count(*), 3),
      'purchased_share', round(count(*) filter (where e.payload->'purchased' = 'true'::jsonb)::numeric / count(*), 3),
      'abandoned_share', round(count(*) filter (where e.payload->'abandoned' = 'true'::jsonb)::numeric / count(*), 3)
    )
  into v_value
  from public.persona_events(p_user_id) e where e.type = 'searched';
  select array_agg(r.id) into v_ids from (
    select e.id from public.persona_events(p_user_id) e
    where e.type = 'searched' and e.payload->'purchased' = 'true'::jsonb
    order by e.occurred_at desc limit 200
  ) r;
  insert into public.traits (user_id, name, kind, maker, value, confidence, evidence, time_window)
  values (p_user_id, 'search_to_purchase', 'behaviour', c_maker, v_value,
          least(1, v_n / 100.0), coalesce(v_ids, v_recent), v_window);
  v_made := v_made + 1;

  -- 2. What a purchase that followed a search cost.
  select count(*),
         jsonb_build_object(
           'purchases', count(*),
           'lowest', min(q.price),
           'median', round((percentile_cont(0.5) within group (order by q.price))::numeric, 2),
           'highest', max(q.price),
           'domain', mode() within group (order by q.domain)
         ),
         (array_agg(q.id order by q.occurred_at desc))[1:200]
  into v_k, v_value, v_ids
  from (
    select e.id, e.occurred_at, (e.payload->>'max_purchase_price')::numeric as price,
           e.payload->>'search_domain' as domain
    from public.persona_events(p_user_id) e
    where e.type = 'searched' and jsonb_typeof(e.payload->'max_purchase_price') = 'number'
  ) q;
  if v_k >= 5 then
    insert into public.traits (user_id, name, kind, maker, value, confidence, evidence, time_window)
    values (p_user_id, 'price_when_buying', 'behaviour', c_maker, v_value,
            least(1, v_k / 30.0), v_ids, v_window);
    v_made := v_made + 1;
  end if;

  -- 3. When they search, in their own time zone. Weekdays are 1 (Monday) to 7 (Sunday).
  with s as (
    select (e.occurred_at at time zone p_tz) as local_ts
    from public.persona_events(p_user_id) e where e.type = 'searched'
  ), hours as (
    select extract(hour from s.local_ts)::int as h, count(*) as c from s group by 1
  ), days as (
    select extract(isodow from s.local_ts)::int as d, count(*) as c from s group by 1
  )
  select jsonb_build_object(
      'timezone', p_tz,
      'by_hour', (select jsonb_agg(coalesce(hours.c, 0) order by g.h)
                  from generate_series(0, 23) as g(h) left join hours on hours.h = g.h),
      'by_weekday', (select jsonb_agg(coalesce(days.c, 0) order by g.d)
                     from generate_series(1, 7) as g(d) left join days on days.d = g.d),
      'busiest_hours', (select jsonb_agg(t.h order by t.c desc, t.h)
                        from (select hours.h, hours.c from hours order by hours.c desc, hours.h limit 3) t),
      'busiest_weekday', (select days.d from days order by days.c desc, days.d limit 1)
    )
  into v_value;
  insert into public.traits (user_id, name, kind, maker, value, confidence, evidence, time_window)
  values (p_user_id, 'search_rhythm', 'behaviour', c_maker, v_value,
          least(1, v_n / 100.0), v_recent, v_window);
  v_made := v_made + 1;

  -- 4. How often a search is reworded.
  select jsonb_build_object(
      'searches', count(*),
      'reworded', count(*) filter (where e.payload->'reformulated' = 'true'::jsonb),
      'reworded_share', round(count(*) filter (where e.payload->'reformulated' = 'true'::jsonb)::numeric / count(*), 3)
    )
  into v_value
  from public.persona_events(p_user_id) e where e.type = 'searched';
  select array_agg(r.id) into v_ids from (
    select e.id from public.persona_events(p_user_id) e
    where e.type = 'searched' and e.payload->'reformulated' = 'true'::jsonb
    order by e.occurred_at desc limit 200
  ) r;
  insert into public.traits (user_id, name, kind, maker, value, confidence, evidence, time_window)
  values (p_user_id, 'rewords_searches', 'behaviour', c_maker, v_value,
          least(1, v_n / 100.0), coalesce(v_ids, v_recent), v_window);
  v_made := v_made + 1;

  -- 5. How often they come to search at all.
  with s as (
    select (e.occurred_at at time zone p_tz) as local_ts
    from public.persona_events(p_user_id) e where e.type = 'searched'
  ), d as (
    select distinct s.local_ts::date as day from s
  ), gaps as (
    select d.day, d.day - lag(d.day) over (order by d.day) as gap from d
  )
  select jsonb_build_object(
      'first', (select min(d.day) from d),
      'last', (select max(d.day) from d),
      'active_days', (select count(*) from d),
      'span_days', (select max(d.day) - min(d.day) + 1 from d),
      'searches_per_active_day', round(v_n::numeric / (select count(*) from d), 2),
      'longest_gap_days', coalesce((select max(gaps.gap) from gaps), 0),
      'by_month', (select jsonb_object_agg(m.month, m.c)
                   from (select to_char(s.local_ts, 'YYYY-MM') as month, count(*) as c from s group by 1) m)
    )
  into v_value;
  insert into public.traits (user_id, name, kind, maker, value, confidence, evidence, time_window)
  values (p_user_id, 'search_cadence', 'behaviour', c_maker, v_value,
          least(1, v_n / 100.0), v_recent, v_window);
  v_made := v_made + 1;

  -- 6. Which part of the week they are active in.
  with s as (
    select public.time_slot(e.occurred_at, p_tz) as slot
    from public.persona_events(p_user_id) e where e.type = 'searched'
  ), names(slot) as (
    values ('weekday_early'), ('weekday_daytime'), ('weekday_evening'), ('weekend_day'), ('night')
  ), counted as (
    select names.slot, count(s.slot) as c
    from names left join s on s.slot = names.slot group by names.slot
  )
  select jsonb_build_object(
      'timezone', p_tz,
      'searches', v_n,
      'by_slot', (select jsonb_object_agg(counted.slot, counted.c) from counted),
      'share_by_slot', (select jsonb_object_agg(counted.slot, round(counted.c::numeric / v_n, 3)) from counted),
      'busiest_slot', (select counted.slot from counted order by counted.c desc, counted.slot limit 1)
    )
  into v_value;
  insert into public.traits (user_id, name, kind, maker, value, confidence, evidence, time_window)
  values (p_user_id, 'activity_by_time', 'behaviour', c_maker, v_value,
          least(1, v_n / 100.0), v_recent, v_window);
  v_made := v_made + 1;

  return jsonb_build_object('maker', c_maker, 'searches', v_n, 'traits', v_made);
end;
$$;

create or replace function public.trait_inputs(p_user_id uuid, p_tz text default 'UTC')
returns jsonb
language sql stable security invoker set search_path = ''
as $$
  select jsonb_build_object(
    'searches',
    coalesce(
      jsonb_agg(jsonb_build_object('id', q.id, 'keywords', q.keywords, 'month', q.month,
                                   'slot', q.slot)
                order by q.occurred_at),
      '[]'::jsonb
    )
  )
  from (
    select e.id, e.occurred_at, btrim(e.payload->>'keywords') as keywords,
           to_char(e.occurred_at at time zone p_tz, 'YYYY-MM') as month,
           public.time_slot(e.occurred_at, p_tz) as slot
    from public.persona_events(p_user_id) e
    where e.type = 'searched'
      and jsonb_typeof(e.payload->'keywords') = 'string'
      and btrim(e.payload->>'keywords') <> ''
    order by e.occurred_at desc
    limit 400
  ) q;
$$;

create or replace function public.traits_store(p_user_id uuid, p_maker text, p_traits jsonb)
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
declare
  t jsonb;
  v_kind text;
  v_name text;
  v_confidence numeric;
  v_ids uuid[];
  v_found int;
  v_first timestamptz;
  v_last timestamptz;
  v_stored int := 0;
begin
  if p_user_id is null then
    raise exception 'user_id is required';
  end if;
  if p_maker is null or p_maker !~ '^model:[a-z0-9_.-]{1,60}$' then
    raise exception 'maker must be model: followed by a model id';
  end if;
  if p_traits is null or jsonb_typeof(p_traits) <> 'array' then
    raise exception 'traits must be a list';
  end if;
  if jsonb_array_length(p_traits) > 100 then
    raise exception 'at most 100 traits in one call';
  end if;

  -- The new set replaces every model-made trait of this user.
  delete from public.traits where user_id = p_user_id and maker like 'model:%';

  for t in select * from jsonb_array_elements(p_traits) loop
    if jsonb_typeof(t) <> 'object' then
      raise exception 'each trait must be an object';
    end if;
    v_kind := t->>'kind';
    v_name := t->>'name';
    if v_kind is null or v_kind not in ('interest', 'brand') then
      raise exception 'kind must be interest or brand';
    end if;
    if jsonb_typeof(t->'name') is distinct from 'string'
       or v_name !~ ('^' || v_kind || ':[a-z0-9][a-z0-9 &+./''-]{0,58}$') then
      raise exception 'a trait name is not valid';
    end if;
    if exists (select 1 from public.traits x where x.user_id = p_user_id and x.name = v_name) then
      raise exception 'a trait name is given twice or is already taken';
    end if;
    if jsonb_typeof(t->'value') is distinct from 'object' or length((t->'value')::text) > 4000 then
      raise exception 'a trait value must be an object of at most 4000 characters';
    end if;
    if jsonb_typeof(t->'confidence') is distinct from 'number' then
      raise exception 'confidence must be a number from 0 to 1';
    end if;
    v_confidence := (t->>'confidence')::numeric;
    if v_confidence < 0 or v_confidence > 1 then
      raise exception 'confidence must be a number from 0 to 1';
    end if;
    if jsonb_typeof(t->'evidence') is distinct from 'array'
       or jsonb_array_length(t->'evidence') not between 1 and 200 then
      raise exception 'a trait needs 1 to 200 evidence ids';
    end if;
    begin
      select array_agg(distinct x.id::uuid) into v_ids
      from jsonb_array_elements_text(t->'evidence') as x(id);
    exception when invalid_text_representation then
      raise exception 'an evidence id is not valid';
    end;
    select count(*), min(e.occurred_at), max(e.occurred_at) into v_found, v_first, v_last
    from public.persona_events(p_user_id) e where e.id = any (v_ids);
    if v_found <> cardinality(v_ids) then
      raise exception 'an evidence id is not one of this user''s events';
    end if;
    insert into public.traits (user_id, name, kind, maker, value, confidence, evidence, time_window)
    values (p_user_id, v_name, v_kind, p_maker, t->'value', v_confidence, v_ids,
            tstzrange(v_first, v_last, '[]'));
    v_stored := v_stored + 1;
  end loop;

  return jsonb_build_object('maker', p_maker, 'stored', v_stored);
end;
$$;

create or replace function public.persona_read(p_user_id uuid)
returns jsonb
language sql stable security invoker set search_path = ''
as $$
  select jsonb_build_object(
    'user_id', p_user_id,
    'read_at', now(),
    'sources', coalesce((
      select jsonb_agg(jsonb_build_object(
               'site', s.site, 'type', s.type, 'collector', s.collector,
               'events', s.n, 'first', s.first_day, 'last', s.last_day)
             order by s.site, s.type, s.collector)
      from (
        select e.site, e.type, e.collector, count(*) as n,
               min(e.occurred_at)::date as first_day, max(e.occurred_at)::date as last_day
        from public.persona_events(p_user_id) e group by 1, 2, 3
      ) s), '[]'::jsonb),
    'traits', coalesce((
      select jsonb_agg(jsonb_build_object(
               'name', t.name, 'kind', t.kind, 'maker', t.maker, 'value', t.value,
               'confidence', round(t.confidence::numeric, 2),
               'computed_at', t.computed_at,
               'from', lower(t.time_window)::date, 'to', upper(t.time_window)::date,
               'evidence_count', cardinality(t.evidence),
               'evidence', coalesce((
                 select jsonb_agg(jsonb_build_object(
                          'id', e.id, 'site', e.site, 'type', e.type,
                          'date', e.occurred_at::date,
                          'label', left(coalesce(e.payload->>'keywords', e.payload->>'name', ''), 120))
                        order by e.occurred_at desc)
                 from (
                   select e2.* from public.persona_events(p_user_id) e2
                   where e2.id = any (t.evidence)
                   order by e2.occurred_at desc limit 12
                 ) e), '[]'::jsonb))
             order by t.kind, t.confidence desc, t.name)
      from public.traits t where t.user_id = p_user_id), '[]'::jsonb)
  );
$$;

revoke all on function public.persona_events(uuid) from public, anon, authenticated;
revoke all on function public.traits_compute_behaviour(uuid, text) from public, anon, authenticated;
revoke all on function public.trait_inputs(uuid, text) from public, anon, authenticated;
revoke all on function public.time_slot(timestamptz, text) from public, anon, authenticated;
revoke all on function public.traits_store(uuid, text, jsonb) from public, anon, authenticated;
revoke all on function public.persona_read(uuid) from public, anon, authenticated;
grant execute on function public.persona_events(uuid) to service_role;
grant execute on function public.traits_compute_behaviour(uuid, text) to service_role;
grant execute on function public.trait_inputs(uuid, text) to service_role;
grant execute on function public.time_slot(timestamptz, text) to service_role;
grant execute on function public.traits_store(uuid, text, jsonb) to service_role;
grant execute on function public.persona_read(uuid) to service_role;
$mig$;

  if (select count(*) from public.site_registry where practice) <> 3 then problems := problems || ' [practice flags]'; end if;
  if (select count(*) from public.persona_events(u)) <> 167 then problems := problems || ' [persona events]'; end if;
  if exists (select 1 from public.persona_events(u) e where e.site = 'practicesoftwaretesting') then problems := problems || ' [practice events in persona]'; end if;

  r := public.traits_compute_behaviour(u, 'America/Los_Angeles');
  r2 := public.traits_compute_behaviour(u, 'America/Los_Angeles');
  if r is distinct from r2 then problems := problems || ' [second run differs]'; end if;
  if (select count(*) from public.traits where user_id = u) <> (r->>'traits')::int then problems := problems || ' [a second run did not replace]'; end if;
  for x in select * from public.traits where user_id = u loop
    if x.confidence < 0 or x.confidence > 1 or cardinality(x.evidence) not between 1 and 200 or x.kind <> 'behaviour'
       or x.maker <> 'sql:behaviour_v1' or x.time_window is null or jsonb_typeof(x.value) <> 'object' then
      problems := problems || ' [trait ' || x.name || ']';
    end if;
    if (select count(*) from public.persona_events(u) e where e.id = any (x.evidence)) <> cardinality(x.evidence) then
      problems := problems || ' [evidence of ' || x.name || ']';
    end if;
  end loop;
  select value into p from public.traits where user_id = u and name = 'search_rhythm';
  if jsonb_array_length(p->'by_hour') <> 24 or jsonb_array_length(p->'by_weekday') <> 7
     or (select sum(v::int) from jsonb_array_elements_text(p->'by_hour') v) <> 167
     or (select sum(v::int) from jsonb_array_elements_text(p->'by_weekday') v) <> 167
     or jsonb_array_length(p->'busiest_hours') <> 3 or (p->>'busiest_weekday')::int not between 1 and 7 then
    problems := problems || ' [rhythm shape]';
  end if;
  select value into p from public.traits where user_id = u and name = 'search_to_purchase';
  if (p->>'searches')::int <> 167 or (p->>'purchased_share')::numeric not between 0 and 1 then problems := problems || ' [funnel]'; end if;
  select value into p from public.traits where user_id = u and name = 'search_cadence';
  if (p->>'active_days')::int <> (select count(distinct (e.occurred_at at time zone 'America/Los_Angeles')::date) from public.persona_events(u) e)
     or (select sum(v::int) from jsonb_each_text(p->'by_month') as m(k, v)) <> 167 then problems := problems || ' [cadence]'; end if;
  select string_agg(t.name || ' ev=' || cardinality(t.evidence) || ' conf=' || round(t.confidence::numeric, 2) || ' keys=' ||
           (select string_agg(k, ',' order by k) from jsonb_object_keys(t.value) k), ' ; ' order by t.name)
    into shape from public.traits t where t.user_id = u;

  begin tried := tried + 1; perform public.traits_compute_behaviour(u, 'Mars/Olympus'); exception when others then refused := refused + 1; end;
  begin tried := tried + 1; perform public.traits_compute_behaviour(null, 'UTC'); exception when others then refused := refused + 1; end;
  if (public.traits_compute_behaviour(gen_random_uuid(), 'UTC')->>'traits')::int <> 0 then problems := problems || ' [a user with no searches got traits]'; end if;

  select value into p from public.traits where user_id = u and name = 'activity_by_time';
  if (select count(*) from jsonb_object_keys(p->'by_slot')) <> 5
     or (select sum(v::int) from jsonb_each_text(p->'by_slot') as m(k, v)) <> 167
     or not (p->'by_slot' ? (p->>'busiest_slot')) then problems := problems || ' [slots]'; end if;
  if public.time_slot('2026-12-07 10:00-08', 'America/Los_Angeles') <> 'weekday_daytime'
     or public.time_slot('2026-12-05 10:00-08', 'America/Los_Angeles') <> 'weekend_day'
     or public.time_slot('2026-12-08 23:30-08', 'America/Los_Angeles') <> 'night'
     or public.time_slot('2026-12-06 02:00-08', 'America/Los_Angeles') <> 'night'
     or public.time_slot('2026-12-09 07:00-08', 'America/Los_Angeles') <> 'weekday_early'
     or public.time_slot('2026-12-10 18:00-08', 'America/Los_Angeles') <> 'weekday_evening'
     or public.time_slot('2026-12-11 16:59-08', 'America/Los_Angeles') <> 'weekday_daytime'
     or public.time_slot('2026-12-07 18:00+00', 'America/Los_Angeles') <> 'weekday_daytime' then problems := problems || ' [time_slot]'; end if;
  begin tried := tried + 1; perform public.trait_inputs(u, 'Mars/Olympus'); exception when others then refused := refused + 1; end;

  inp := public.trait_inputs(u, 'America/Los_Angeles');
  n := jsonb_array_length(inp->'searches');
  if n <> 165 then problems := problems || ' [inputs ' || n || ']'; end if;
  if exists (select 1 from jsonb_array_elements(inp->'searches') s
             where (select string_agg(k, ',' order by k) from jsonb_object_keys(s) k) <> 'id,keywords,month,slot'
                or s->>'slot' not in ('weekday_early', 'weekday_daytime', 'weekday_evening', 'weekend_day', 'night')
                or s->>'month' !~ '^[0-9]{4}-[0-9]{2}$' or btrim(s->>'keywords') = '') then
    problems := problems || ' [inputs shape]';
  end if;
  if jsonb_array_length(public.trait_inputs(gen_random_uuid())->'searches') <> 0 then problems := problems || ' [inputs for a stranger]'; end if;

  select jsonb_agg(q.s->'id') into ids from (select s from jsonb_array_elements(inp->'searches') s limit 3) q;
  r := public.traits_store(u, 'model:deepseek-v4-1-flash', jsonb_build_array(
    jsonb_build_object('kind', 'interest', 'name', 'interest:made-up topic', 'value', jsonb_build_object('searches', 3), 'confidence', 0.4, 'evidence', ids),
    jsonb_build_object('kind', 'brand', 'name', 'brand:made-up', 'value', '{}'::jsonb, 'confidence', 1, 'evidence', ids)));
  if (r->>'stored')::int <> 2 or (select count(*) from public.traits where user_id = u and maker like 'model:%') <> 2
     or (select count(*) from public.traits where user_id = u and maker = 'sql:behaviour_v1') <> (r2->>'traits')::int then
    problems := problems || ' [store]';
  end if;
  r := public.traits_store(u, 'model:deepseek-v4-1-flash', jsonb_build_array(
    jsonb_build_object('kind', 'interest', 'name', 'interest:another made-up topic', 'value', jsonb_build_object('searches', 3), 'confidence', 0.4, 'evidence', ids)));
  if (select count(*) from public.traits where user_id = u and maker like 'model:%') <> 1 then problems := problems || ' [store did not replace]'; end if;
  perform public.traits_compute_behaviour(u, 'America/Los_Angeles');
  if (select count(*) from public.traits where user_id = u and maker like 'model:%') <> 1 then problems := problems || ' [compute removed a model trait]'; end if;

  select e.id into practice_id from public.events e where e.user_id = u and e.site = 'practicesoftwaretesting' limit 1;
  select jsonb_agg(gen_random_uuid()) into many from generate_series(1, 201);
  for c in
    select * from (values
      ('the sql maker', 'sql:behaviour_v1', jsonb_build_array(jsonb_build_object('kind','interest','name','interest:x','value','{}'::jsonb,'confidence',0.5,'evidence',ids))),
      ('an uppercase maker', 'model:BAD', jsonb_build_array(jsonb_build_object('kind','interest','name','interest:x','value','{}'::jsonb,'confidence',0.5,'evidence',ids))),
      ('traits not a list', 'model:m', '{}'::jsonb),
      ('a trait not an object', 'model:m', '[1]'::jsonb),
      ('kind behaviour', 'model:m', jsonb_build_array(jsonb_build_object('kind','behaviour','name','behaviour:x','value','{}'::jsonb,'confidence',0.5,'evidence',ids))),
      ('a name without its kind', 'model:m', jsonb_build_array(jsonb_build_object('kind','interest','name','x','value','{}'::jsonb,'confidence',0.5,'evidence',ids))),
      ('a name of another kind', 'model:m', jsonb_build_array(jsonb_build_object('kind','interest','name','brand:x','value','{}'::jsonb,'confidence',0.5,'evidence',ids))),
      ('an uppercase name', 'model:m', jsonb_build_array(jsonb_build_object('kind','interest','name','interest:Shoes','value','{}'::jsonb,'confidence',0.5,'evidence',ids))),
      ('a name with a line break', 'model:m', jsonb_build_array(jsonb_build_object('kind','interest','name', E'interest:a\nb','value','{}'::jsonb,'confidence',0.5,'evidence',ids))),
      ('a name too long', 'model:m', jsonb_build_array(jsonb_build_object('kind','interest','name','interest:' || repeat('a', 60),'value','{}'::jsonb,'confidence',0.5,'evidence',ids))),
      ('a name that is a number', 'model:m', jsonb_build_array(jsonb_build_object('kind','interest','name',5,'value','{}'::jsonb,'confidence',0.5,'evidence',ids))),
      ('a value that is a list', 'model:m', jsonb_build_array(jsonb_build_object('kind','interest','name','interest:x','value','[]'::jsonb,'confidence',0.5,'evidence',ids))),
      ('a value too long', 'model:m', jsonb_build_array(jsonb_build_object('kind','interest','name','interest:x','value',jsonb_build_object('t', repeat('a', 4100)),'confidence',0.5,'evidence',ids))),
      ('confidence 2', 'model:m', jsonb_build_array(jsonb_build_object('kind','interest','name','interest:x','value','{}'::jsonb,'confidence',2,'evidence',ids))),
      ('confidence as text', 'model:m', jsonb_build_array(jsonb_build_object('kind','interest','name','interest:x','value','{}'::jsonb,'confidence','0.5','evidence',ids))),
      ('no evidence', 'model:m', jsonb_build_array(jsonb_build_object('kind','interest','name','interest:x','value','{}'::jsonb,'confidence',0.5,'evidence','[]'::jsonb))),
      ('201 evidence ids', 'model:m', jsonb_build_array(jsonb_build_object('kind','interest','name','interest:x','value','{}'::jsonb,'confidence',0.5,'evidence',many))),
      ('an evidence id of nobody', 'model:m', jsonb_build_array(jsonb_build_object('kind','interest','name','interest:x','value','{}'::jsonb,'confidence',0.5,'evidence',ids || jsonb_build_array(gen_random_uuid())))),
      ('an evidence id from a practice site', 'model:m', jsonb_build_array(jsonb_build_object('kind','interest','name','interest:x','value','{}'::jsonb,'confidence',0.5,'evidence',jsonb_build_array(practice_id)))),
      ('an evidence id that is not an id', 'model:m', jsonb_build_array(jsonb_build_object('kind','interest','name','interest:x','value','{}'::jsonb,'confidence',0.5,'evidence','["not-an-id"]'::jsonb))),
      ('the same name twice', 'model:m', jsonb_build_array(
          jsonb_build_object('kind','interest','name','interest:x','value','{}'::jsonb,'confidence',0.5,'evidence',ids),
          jsonb_build_object('kind','interest','name','interest:x','value','{}'::jsonb,'confidence',0.5,'evidence',ids))),
      ('the name of a behaviour trait', 'model:m', jsonb_build_array(jsonb_build_object('kind','interest','name','interest:x','value','{}'::jsonb,'confidence',0.5,'evidence',ids)))
    ) as cases(label, maker, traits)
  loop
    tried := tried + 1;
    begin
      if c.label = 'the name of a behaviour trait' then
        -- not a refusal case by name; a stranger's user id with real evidence must be refused instead
        perform public.traits_store(gen_random_uuid(), 'model:m', c.traits);
      else
        perform public.traits_store(u, c.maker, c.traits);
      end if;
      problems := problems || ' [not refused: ' || c.label || ']';
    exception when others then
      refused := refused + 1;
    end;
  end loop;
  if (select count(*) from public.traits where user_id = u and maker like 'model:%') <> 1 then problems := problems || ' [a refused store changed the traits]'; end if;

  p := public.persona_read(u);
  if exists (select 1 from jsonb_array_elements(p->'sources') s where s->>'site' <> 'amazon') or jsonb_array_length(p->'sources') <> 1
     or (p->'sources'->0->>'events')::int <> 167 then problems := problems || ' [sources]'; end if;
  if jsonb_array_length(p->'traits') <> (r2->>'traits')::int + 1 then problems := problems || ' [read traits]'; end if;
  if exists (select 1 from jsonb_array_elements(p->'traits') t
             where jsonb_array_length(t->'evidence') > 12 or jsonb_array_length(t->'evidence') = 0
                or (t->>'evidence_count')::int < jsonb_array_length(t->'evidence')
                or exists (select 1 from jsonb_array_elements(t->'evidence') e
                           where jsonb_typeof(e->'label') <> 'string' or e->>'site' <> 'amazon' or e->>'date' !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$')) then
    problems := problems || ' [read shape]';
  end if;
  if jsonb_array_length(public.persona_read(gen_random_uuid())->'traits') <> 0 then problems := problems || ' [read for a stranger]'; end if;

  foreach fn in array array['public.persona_events(uuid)', 'public.traits_compute_behaviour(uuid, text)', 'public.trait_inputs(uuid, text)',
                            'public.time_slot(timestamp with time zone, text)',
                            'public.traits_store(uuid, text, jsonb)', 'public.persona_read(uuid)'] loop
    if has_function_privilege('anon', fn, 'execute') or has_function_privilege('authenticated', fn, 'execute')
       or not has_function_privilege('service_role', fn, 'execute') then
      problems := problems || ' [grants on ' || fn || ']';
    end if;
  end loop;
  select count(*) into n_events_after from public.events;
  if n_events_after <> n_events then problems := problems || ' [events changed]'; end if;

  raise exception 'ROLLBACK_OK compute=% | refused % of % | traits: % | problems:%', r2::text, refused, tried, shape,
    case when problems = '' then ' none' else problems end;
end;
$outer$;