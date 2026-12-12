-- Step K: sittings.
--
-- 1. persona_sittings gives every real search of a user the number of its sitting. A
--    sitting is a run of searches on one site in which no search comes more than 30
--    minutes after the one before. The number is the same for the searches of one
--    sitting and carries no order. Practice sites are left out, as everywhere.
-- 2. trait_inputs_page hands that number out with each search, so the code that groups
--    labels can say in how many sittings a subject or a brand came up.
-- 3. traits_compute_behaviour counts a seventh trait, shopping_sittings, and the price
--    trait now says what its numbers are: the highest purchase price after each search.
--
-- Nothing stored changes until the next publish.

create or replace function public.persona_sittings(p_user_id uuid)
returns table (id uuid, sitting integer)
language sql stable security invoker set search_path = ''
as $$
  with s as (
    select e.id, e.site, e.occurred_at,
           lag(e.occurred_at) over (partition by e.site order by e.occurred_at, e.id) as before
    from public.events e
    where e.user_id = p_user_id and e.type = 'searched'
      and not exists (
        select 1 from public.site_registry r where r.site = e.site and r.practice
      )
  )
  select s.id,
         (sum(case when s.before is null or s.occurred_at - s.before > interval '30 minutes'
                   then 1 else 0 end)
            over (order by s.site, s.occurred_at, s.id))::integer
  from s;
$$;
revoke all on function public.persona_sittings(uuid) from public, anon, authenticated;
grant execute on function public.persona_sittings(uuid) to service_role;

create or replace function public.trait_inputs_page(
  p_user_id uuid, p_tz text, p_maker text, p_version integer, p_page integer)
returns jsonb
language plpgsql stable security invoker set search_path = ''
as $$
declare
  c_size constant integer := 200;
  v_total integer;
  v_rows jsonb;
begin
  if p_maker is null or p_maker !~ '^model:[a-z0-9_.-]{1,60}$' then
    raise exception 'maker must be model: and a model id';
  end if;
  if p_version is null or p_version not between 1 and 999 then
    raise exception 'version must be 1 to 999';
  end if;
  if p_page is null or p_page not between 0 and 100000 then
    raise exception 'page must be 0 or more';
  end if;
  if p_tz is null or not exists (select 1 from pg_catalog.pg_timezone_names n where n.name = p_tz) then
    raise exception 'unknown time zone';
  end if;
  select count(*) into v_total from public.persona_searches(p_user_id);
  select coalesce(jsonb_agg(jsonb_build_object(
           'id', q.id, 'keywords', q.keywords,
           'month', to_char(q.occurred_at at time zone p_tz, 'YYYY-MM'),
           'slot', public.time_slot(q.occurred_at, p_tz),
           'sitting', st.sitting,
           'label', case when l.event_id is null then null
                         else jsonb_build_object('state', l.state, 'subject', l.subject, 'brand', l.brand) end)
         order by q.occurred_at, q.id), '[]'::jsonb)
  into v_rows
  from (
    select s.id, s.occurred_at, s.keywords from public.persona_searches(p_user_id) s
    order by s.occurred_at, s.id limit c_size offset p_page * c_size
  ) q
  left join public.persona_sittings(p_user_id) st on st.id = q.id
  left join public.event_labels l
    on l.event_id = q.id and l.maker = p_maker and l.version = p_version;
  return jsonb_build_object('searches', v_rows, 'page', p_page,
                            'pages', (v_total + c_size - 1) / c_size, 'total', v_total);
end;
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
           'domain', mode() within group (order by q.domain),
           'basis', 'highest purchase price after each search'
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

  -- 7. How searches bunch into sittings. A sitting is a run of searches on one site
  -- with no gap longer than 30 minutes. Sittings are cut over every search, so a search
  -- that is left out of the persona still holds its neighbours together.
  with s as (
    select t.sitting, e.occurred_at
    from public.persona_events(p_user_id) e
    join public.persona_sittings(p_user_id) t on t.id = e.id
    where e.type = 'searched'
  ), g as (
    select s.sitting, count(*) as c,
           extract(epoch from max(s.occurred_at) - min(s.occurred_at)) / 60.0 as minutes
    from s group by s.sitting
  )
  select jsonb_build_object(
      'sittings', count(*),
      'searches', v_n,
      'searches_per_sitting', round(v_n::numeric / count(*), 2),
      'single_search_sittings', count(*) filter (where g.c = 1),
      'single_search_share', round(count(*) filter (where g.c = 1)::numeric / count(*), 3),
      'longest_sitting_searches', max(g.c),
      'median_minutes', round((percentile_cont(0.5) within group (order by g.minutes)
                               filter (where g.c > 1))::numeric, 1),
      'gap_minutes', 30
    )
  into v_value
  from g;
  insert into public.traits (user_id, name, kind, maker, value, confidence, evidence, time_window)
  values (p_user_id, 'shopping_sittings', 'behaviour', c_maker, v_value,
          least(1, v_n / 100.0), v_recent, v_window);
  v_made := v_made + 1;

  return jsonb_build_object('maker', c_maker, 'searches', v_n, 'traits', v_made);
end;
$$;
