-- Step I: the first persona. Traits, each with the events behind it.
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
