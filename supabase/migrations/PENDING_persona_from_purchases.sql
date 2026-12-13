-- Step O: the persona from what the reader reads.
--
-- Persona asks no user for an export (Phoenix, 12 December 2026). What it knows about a
-- user comes from what the reader reads inside the user's own account, and so far that
-- is purchases. Until now only a search could be labelled, and every trait was made from
-- searches, so a user whose data was read from an account would have had no persona.
--
-- 1. persona_purchases gives a user's purchases that have an item name, outside practice
--    sites. persona_words gives searches and purchases together: what a model may label.
-- 2. persona_events, with the label scope set, keeps a purchase only when it carries a
--    label of state labelled. A purchase a model marked sensitive stays out of every
--    trait, and so does one that cannot be labelled because it has no name. A search is
--    treated as before.
-- 3. trait_inputs_page hands out purchases with the searches, under the key items. A
--    purchase the reader read has no slot: the reader reads an order's date, not its
--    time. Only a search has a sitting.
-- 4. labels_store takes a label for a purchase.
-- 5. persona_publish checks that the labels cover searches and purchases together, and
--    counts the buying traits with the behaviour traits.
-- 6. traits_compute_buying counts three traits from the purchases: how often the user
--    buys, how much is in an order, and on which days. It counts nothing from fewer than
--    three orders. An order is known by the address of the page its items were read on,
--    so a purchase stored with no such address is in none of the three. The size of an
--    order is taken only from orders with no item left out. No trait is made from prices:
--    the reader keeps a price as the page shows it, with no amount and no currency.
-- 7. persona_read shows UTC days whatever the session's time zone, so that a date the
--    reader read is not shown as the day before.
--
-- Nothing stored changes until the next publish.

create or replace function public.persona_purchases(p_user_id uuid)
returns table (id uuid, occurred_at timestamptz, name text, has_time boolean)
language sql stable security invoker set search_path = ''
as $$
  -- The session reader stores an order's date at midnight UTC. Other collectors store
  -- the moment itself.
  select e.id, e.occurred_at, btrim(e.payload->>'name'), e.collector <> 'session'
  from public.events e
  where e.user_id = p_user_id and e.type = 'purchased'
    and jsonb_typeof(e.payload->'name') = 'string'
    and btrim(e.payload->>'name') <> ''
    and not exists (
      select 1 from public.site_registry s where s.site = e.site and s.practice
    );
$$;

-- What a model may label: a user's searches that have words and purchases that have a
-- name, outside practice sites. Never narrowed.
create or replace function public.persona_words(p_user_id uuid)
returns table (id uuid, occurred_at timestamptz, kind text, words text, has_time boolean)
language sql stable security invoker set search_path = ''
as $$
  select s.id, s.occurred_at, 'searched', s.keywords, true
  from public.persona_searches(p_user_id) s
  union all
  select p.id, p.occurred_at, 'purchased', p.name, p.has_time
  from public.persona_purchases(p_user_id) p;
$$;

-- A user's events that may go into a persona. With the setting persona.label_scope set
-- to '<maker>|<version>' for the transaction, a search that has words is kept only when
-- it carries a label of state labelled for that maker and version, and so is every
-- purchase. A purchase with no name cannot be labelled, so the scope leaves it out.
create or replace function public.persona_events(p_user_id uuid)
returns setof public.events
language sql stable security invoker set search_path = ''
as $$
  select e.* from public.events e
  where e.user_id = p_user_id
    and not exists (
      select 1 from public.site_registry s where s.site = e.site and s.practice
    )
    and (
      coalesce(current_setting('persona.label_scope', true), '') = ''
      or e.type not in ('searched', 'purchased')
      -- A search with no words, exactly as before this step.
      or (e.type = 'searched'
          and not (jsonb_typeof(e.payload->'keywords') = 'string'
                   and btrim(e.payload->>'keywords') <> ''))
      or exists (
        select 1 from public.event_labels l
        where l.event_id = e.id and l.state = 'labelled'
          and l.maker || '|' || l.version = current_setting('persona.label_scope', true)
      )
    );
$$;

-- The reply's list was called searches. It is items now: it holds purchases too.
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
  select count(*) into v_total from public.persona_words(p_user_id);
  select coalesce(jsonb_agg(jsonb_build_object(
           'id', q.id, 'kind', q.kind, 'words', q.words,
           -- A date with no time is the date the page showed, in no time zone.
           'month', to_char(q.occurred_at at time zone (case when q.has_time then p_tz else 'UTC' end), 'YYYY-MM'),
           'slot', case when q.has_time then public.time_slot(q.occurred_at, p_tz) end,
           'sitting', st.sitting,
           'label', case when l.event_id is null then null
                         else jsonb_build_object('state', l.state, 'subject', l.subject, 'brand', l.brand) end)
         order by q.occurred_at, q.id), '[]'::jsonb)
  into v_rows
  from (
    select w.id, w.occurred_at, w.kind, w.words, w.has_time from public.persona_words(p_user_id) w
    order by w.occurred_at, w.id limit c_size offset p_page * c_size
  ) q
  left join public.persona_sittings(p_user_id) st on st.id = q.id
  left join public.event_labels l
    on l.event_id = q.id and l.maker = p_maker and l.version = p_version;
  return jsonb_build_object('items', v_rows, 'page', p_page,
                            'pages', (v_total + c_size - 1) / c_size, 'total', v_total);
end;
$$;

create or replace function public.labels_store(
  p_user_id uuid, p_maker text, p_version integer, p_labels jsonb)
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
declare
  c_uuid constant text := '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$';
  v_n integer;
begin
  if p_maker is null or p_maker !~ '^model:[a-z0-9_.-]{1,60}$' then
    raise exception 'maker must be model: and a model id';
  end if;
  if p_version is null or p_version not between 1 and 999 then
    raise exception 'version must be 1 to 999';
  end if;
  if p_labels is null or jsonb_typeof(p_labels) <> 'array' then
    raise exception 'labels must be a list';
  end if;
  v_n := jsonb_array_length(p_labels);
  if v_n > 200 then
    raise exception 'at most 200 labels in one call';
  end if;
  if v_n = 0 then
    return jsonb_build_object('stored', 0);
  end if;
  if exists (
    select 1 from jsonb_array_elements(p_labels) x
    where coalesce(jsonb_typeof(x), '') <> 'object'
       or coalesce(jsonb_typeof(x->'id'), '') <> 'string'
       or coalesce(x->>'id', '') !~ c_uuid
       or coalesce(x->>'state', '') not in ('labelled', 'sensitive', 'unknown')
       or coalesce(jsonb_typeof(x->'subject'), 'null') not in ('string', 'null')
       or coalesce(jsonb_typeof(x->'brand'), 'null') not in ('string', 'null')
  ) then
    raise exception 'a label is not valid';
  end if;
  if (select count(distinct x->>'id') from jsonb_array_elements(p_labels) x) <> v_n then
    raise exception 'an id is given twice';
  end if;
  if exists (
    select 1 from jsonb_array_elements(p_labels) x
    where (x->>'state' = 'labelled'
           and (coalesce(x->>'subject', '') !~ '^[a-z0-9][a-z0-9 &+./''-]{0,39}$'
                or (x->>'brand' is not null and x->>'brand' !~ '^[a-z0-9][a-z0-9 &+./''-]{0,29}$')))
       or (x->>'state' <> 'labelled' and (x->>'subject' is not null or x->>'brand' is not null))
  ) then
    raise exception 'a label does not fit its state';
  end if;
  if exists (
    select 1 from jsonb_array_elements(p_labels) x
    where not exists (
      select 1 from public.persona_words(p_user_id) w where w.id::text = x->>'id')
  ) then
    raise exception 'a label names an event that is not a search or a purchase of this user';
  end if;
  insert into public.event_labels (event_id, user_id, maker, version, state, subject, brand)
  select (x->>'id')::uuid, p_user_id, p_maker, p_version, x->>'state', x->>'subject', x->>'brand'
  from jsonb_array_elements(p_labels) x
  on conflict (event_id, maker, version) do update
    set user_id = excluded.user_id, state = excluded.state, subject = excluded.subject,
        brand = excluded.brand, labelled_at = now();
  return jsonb_build_object('stored', v_n);
end;
$$;

-- The purchases in a persona whose order is known, each with its day and its order. The
-- label scope applies: it reads persona_events. An order is the page its items were read
-- on. A purchase stored with no page address is left out: nothing says which of them
-- belong together, and each would otherwise count as an order of its own.
create or replace function public.persona_bought(p_user_id uuid, p_tz text)
returns table (id uuid, occurred_at timestamptz, day date, order_key text, units integer)
language sql stable security invoker set search_path = ''
as $$
  select e.id, e.occurred_at,
         -- A date the reader read is the date the page showed, in no time zone.
         (e.occurred_at at time zone (case when e.collector = 'session' then 'UTC' else p_tz end))::date,
         e.site || ' ' || e.raw_ref,
         case when jsonb_typeof(e.payload->'quantity') = 'number'
                   and (e.payload->>'quantity')::numeric between 1 and 1000
              then floor((e.payload->>'quantity')::numeric)::integer
              else 1 end
  from public.persona_events(p_user_id) e
  where e.type = 'purchased' and btrim(coalesce(e.raw_ref, '')) <> '';
$$;

create or replace function public.traits_compute_buying(p_user_id uuid, p_tz text default 'UTC')
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
declare
  c_maker constant text := 'sql:buying_v1';
  v_items int;
  v_orders int;
  v_whole int;
  v_first timestamptz;
  v_last timestamptz;
  v_window tstzrange;
  v_measured tstzrange;
  v_recent uuid[];
  v_ids uuid[];
  v_value jsonb;
  v_confidence numeric;
  v_made int := 0;
begin
  if p_user_id is null then
    raise exception 'user_id is required';
  end if;
  if p_tz is null or not exists (select 1 from pg_catalog.pg_timezone_names z where z.name = p_tz) then
    raise exception 'unknown time zone';
  end if;

  delete from public.traits where user_id = p_user_id and maker = c_maker;

  select count(*), count(distinct b.order_key), min(b.occurred_at), max(b.occurred_at)
  into v_items, v_orders, v_first, v_last
  from public.persona_bought(p_user_id, p_tz) b;
  if v_orders < 3 then
    return jsonb_build_object('maker', c_maker, 'purchases', v_items, 'orders', v_orders, 'traits', 0);
  end if;
  v_window := tstzrange(v_first, v_last, '[]');
  v_confidence := least(1, v_orders / 20.0);
  select array_agg(r.id) into v_recent from (
    select b.id from public.persona_bought(p_user_id, p_tz) b
    order by b.occurred_at desc, b.id limit 200
  ) r;

  -- 1. How often they buy.
  with o as (
    select b.order_key, min(b.day) as day from public.persona_bought(p_user_id, p_tz) b group by 1
  ), d as (
    select distinct o.day from o
  ), gaps as (
    select d.day - lag(d.day) over (order by d.day) as gap from d
  )
  select jsonb_build_object(
      'orders', v_orders,
      'items', v_items,
      'first', (select min(d.day) from d),
      'last', (select max(d.day) from d),
      'days_with_an_order', (select count(*) from d),
      'span_days', (select max(d.day) - min(d.day) + 1 from d),
      'longest_gap_days', coalesce((select max(gaps.gap) from gaps), 0),
      'median_gap_days', (select round((percentile_cont(0.5) within group (order by gaps.gap))::numeric, 1)
                          from gaps where gaps.gap is not null),
      'by_month', (select jsonb_object_agg(m.month, m.c)
                   from (select to_char(o.day, 'YYYY-MM') as month, count(*) as c from o group by 1) m)
    )
  into v_value;
  insert into public.traits (user_id, name, kind, maker, value, confidence, evidence, time_window)
  values (p_user_id, 'buying_cadence', 'behaviour', c_maker, v_value, v_confidence, v_recent, v_window);
  v_made := v_made + 1;

  -- 2. How much is in an order: its different items, and the units of all of them. Only
  -- an order with no item left out is measured: the others would read smaller than they
  -- were.
  with o as (
    select b.order_key, count(*) as items, sum(b.units) as units,
           min(b.occurred_at) as first_at, max(b.occurred_at) as last_at
    from public.persona_bought(p_user_id, p_tz) b group by 1
  ), stored as (
    select e.site || ' ' || e.raw_ref as order_key, count(*) as items
    from public.events e
    where e.user_id = p_user_id and e.type = 'purchased' and btrim(coalesce(e.raw_ref, '')) <> ''
    group by 1
  ), whole as (
    select o.* from o join stored on stored.order_key = o.order_key
    where stored.items = o.items
  )
  select count(*),
         jsonb_build_object(
           'orders', count(*),
           'orders_with_an_item_left_out', v_orders - count(*),
           'items_median', round((percentile_cont(0.5) within group (order by whole.items))::numeric, 1),
           'items_most', max(whole.items),
           'units_median', round((percentile_cont(0.5) within group (order by whole.units))::numeric, 1),
           'units_most', max(whole.units),
           'single_item_orders', count(*) filter (where whole.items = 1),
           'single_item_share', round(count(*) filter (where whole.items = 1)::numeric / nullif(count(*), 0), 3)
         ),
         tstzrange(min(whole.first_at), max(whole.last_at), '[]'),
         -- The events behind it are the items of the orders that were measured.
         (select array_agg(r.id) from (
            select b.id from public.persona_bought(p_user_id, p_tz) b
            where b.order_key in (select w.order_key from whole w)
            order by b.occurred_at desc, b.id limit 200) r)
  into v_whole, v_value, v_measured, v_ids
  from whole;
  if v_whole >= 3 then
    insert into public.traits (user_id, name, kind, maker, value, confidence, evidence, time_window)
    values (p_user_id, 'order_size', 'behaviour', c_maker, v_value, least(1, v_whole / 20.0), v_ids, v_measured);
    v_made := v_made + 1;
  end if;

  -- 3. On which days they order. Weekdays are 1 (Monday) to 7 (Sunday).
  with o as (
    select b.order_key, min(b.day) as day from public.persona_bought(p_user_id, p_tz) b group by 1
  ), days as (
    select extract(isodow from o.day)::int as d, count(*) as c from o group by 1
  )
  select jsonb_build_object(
      'orders', v_orders,
      'by_weekday', (select jsonb_agg(coalesce(days.c, 0) order by g.d)
                     from generate_series(1, 7) as g(d) left join days on days.d = g.d),
      'busiest_weekday', (select days.d from days order by days.c desc, days.d limit 1),
      'weekend_share', round((select coalesce(sum(days.c), 0) from days where days.d >= 6)::numeric / v_orders, 3)
    )
  into v_value;
  insert into public.traits (user_id, name, kind, maker, value, confidence, evidence, time_window)
  values (p_user_id, 'buying_days', 'behaviour', c_maker, v_value, v_confidence, v_recent, v_window);
  v_made := v_made + 1;

  return jsonb_build_object('maker', c_maker, 'purchases', v_items, 'orders', v_orders, 'traits', v_made);
end;
$$;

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
                            'counted', (v_counted->>'traits')::integer + (v_buying->>'traits')::integer,
                            'stored', v_stored->'stored', 'searches', v_counted->'searches',
                            'purchases', v_purchases, 'orders', v_buying->'orders',
                            'left_out', v_left);
end;
$$;

-- The days persona_read shows are UTC days, whatever the time zone of the session that
-- asks. A date the reader read is stored at midnight UTC, and a session west of UTC
-- showed it as the day before. Nothing else in the function changed.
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
               min(e.occurred_at at time zone 'UTC')::date as first_day,
               max(e.occurred_at at time zone 'UTC')::date as last_day
        from public.persona_events(p_user_id) e group by 1, 2, 3
      ) s), '[]'::jsonb),
    'traits', coalesce((
      select jsonb_agg(jsonb_build_object(
               'name', t.name, 'kind', t.kind, 'maker', t.maker, 'value', t.value,
               'confidence', round(t.confidence::numeric, 2),
               'computed_at', t.computed_at,
               'from', (lower(t.time_window) at time zone 'UTC')::date,
               'to', (upper(t.time_window) at time zone 'UTC')::date,
               'evidence_count', cardinality(t.evidence),
               'evidence', coalesce((
                 select jsonb_agg(jsonb_build_object(
                          'id', e.id, 'site', e.site, 'type', e.type,
                          'date', (e.occurred_at at time zone 'UTC')::date,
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

comment on table public.persona_published is
  'Which labels the stored persona of a user was built from, and how many searches and purchases were left out.';

revoke all on function public.persona_purchases(uuid) from public, anon, authenticated;
revoke all on function public.persona_words(uuid) from public, anon, authenticated;
revoke all on function public.persona_bought(uuid, text) from public, anon, authenticated;
revoke all on function public.traits_compute_buying(uuid, text) from public, anon, authenticated;
grant execute on function public.persona_purchases(uuid) to service_role;
grant execute on function public.persona_words(uuid) to service_role;
grant execute on function public.persona_bought(uuid, text) to service_role;
grant execute on function public.traits_compute_buying(uuid, text) to service_role;
