-- A search or a purchase that one model marked sensitive stays out of the persona for
-- every model.
--
-- Labels are kept for each model and label version. Until now a trait was made from the
-- labels of one model alone, so an item an earlier model had marked sensitive counted
-- again once a later model called it ordinary.
--
-- event_marked_sensitive looks at the labels of every model. Three functions ask it:
--   1. persona_events, inside a publish and a read of the persona: such an item is in no
--      counted trait, is no evidence, and is not shown.
--   2. trait_inputs_page hands it out as sensitive, so no model is asked about it again and
--      it gets no subject and no brand.
--   3. persona_publish counts it as left out and as known: it is not a missing label.
-- Nothing else in the three changed. No label is changed or deleted.
--
-- A note the chat kept is no such item (a founder's word of 18 December 2026).
create function public.event_marked_sensitive(p_event_id uuid)
returns boolean
language sql stable security invoker set search_path = ''
as $$
  select exists (
    select 1 from public.event_labels l
    join public.events e on e.id = l.event_id
    where l.event_id = p_event_id and l.state = 'sensitive' and e.type <> 'said');
$$;

revoke all on function public.event_marked_sensitive(uuid) from public, anon, authenticated;
grant execute on function public.event_marked_sensitive(uuid) to service_role;

-- persona_events as in step AV.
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
      or e.type not in ('searched', 'purchased', 'saved', 'viewed', 'said')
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

-- trait_inputs_page as in step AV.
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
           'label', case when public.event_marked_sensitive(q.id)
                           then jsonb_build_object('state', 'sensitive', 'subject', null, 'brand', null)
                         when l.event_id is null then null
                         else jsonb_build_object('state', l.state, 'subject', l.subject, 'brand', l.brand) end)
         order by q.place), '[]'::jsonb)
  into v_rows
  from (
    select w.id, w.occurred_at, w.kind, w.words, w.has_time,
           row_number() over (order by
             (w.kind = 'said') desc,
             coalesce(n.payload->'sensitive' = 'true'::jsonb, false) desc,
             case when w.kind = 'said' then w.occurred_at end desc nulls last,
             w.occurred_at, w.id) as place
    from public.persona_words(p_user_id) w
    left join public.events n on n.id = w.id and w.kind = 'said'
    order by place limit c_size offset p_page * c_size
  ) q
  left join public.persona_sittings(p_user_id) st on st.id = q.id
  left join public.event_labels l
    on l.event_id = q.id and l.maker = p_maker and l.version = p_version;
  return jsonb_build_object('items', v_rows, 'page', p_page,
                            'pages', (v_total + c_size - 1) / c_size, 'total', v_total);
end;
$$;

-- persona_publish as in step AH.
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
         count(*) filter (where s.marked or l.state in ('labelled', 'sensitive')),
         jsonb_build_object(
           'sensitive', count(*) filter (where s.marked or l.state = 'sensitive'),
           'unknown', count(*) filter (where not s.marked and l.state = 'unknown'),
           'unlabelled', count(*) filter (where not s.marked and l.event_id is null))
  into v_total, v_covered, v_left
  from public.persona_words(p_user_id) w
  left join public.event_labels l
    on l.event_id = w.id and l.maker = p_maker and l.version = p_version
  cross join lateral (select public.event_marked_sensitive(w.id) as marked) s;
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

-- labels_store as in the step that made the persona from purchases, with one change.
--
-- A label stored again for the same event, model and label version replaces the one before.
-- That could turn the only sensitive mark of an item into labelled or unknown, and the item
-- was back in the persona. Now a row that says sensitive keeps saying it, whatever is stored
-- over it. Every other row is replaced as before, a row can still become sensitive, and the
-- row of a note is replaced as before (the same word of 18 December 2026). The reply is the
-- same: the number of labels handed in.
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
  insert into public.event_labels as l (event_id, user_id, maker, version, state, subject, brand)
  select (x->>'id')::uuid, p_user_id, p_maker, p_version, x->>'state', x->>'subject', x->>'brand'
  from jsonb_array_elements(p_labels) x
  on conflict (event_id, maker, version) do update
    set user_id = excluded.user_id, state = excluded.state, subject = excluded.subject,
        brand = excluded.brand, labelled_at = now()
    -- A row that says sensitive keeps saying it, unless it is a note's.
    where l.state <> 'sensitive' or excluded.state = 'sensitive'
       or exists (select 1 from public.events e where e.id = l.event_id and e.type = 'said');
  return jsonb_build_object('stored', v_n);
end;
$$;
