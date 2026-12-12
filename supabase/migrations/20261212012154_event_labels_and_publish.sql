-- Step J backend, part 1: stored labels and one publish.
--
-- 1. event_labels keeps what a model said about one search: labelled (with a subject and
--    maybe a brand), sensitive, or unknown. For a sensitive or unknown search nothing but
--    that state is stored.
-- 2. persona_events can be narrowed to the searches that are not left out. A search is
--    left out when its label is sensitive or unknown, or when it has words and no label.
--    The narrowing is on only inside persona_publish and persona_read_scoped.
-- 3. persona_publish replaces a user's counted and labelled traits in one transaction,
--    and refuses when the labels cover too few searches or do not support the evidence.
-- 4. persona_read_scoped shows only what was published that way.

create table public.event_labels (
  event_id uuid not null references public.events (id) on delete cascade,
  user_id uuid not null,
  maker text not null constraint event_labels_maker check (maker ~ '^model:[a-z0-9_.-]{1,60}$'),
  version integer not null constraint event_labels_version check (version between 1 and 999),
  state text not null constraint event_labels_state check (state in ('labelled', 'sensitive', 'unknown')),
  subject text,
  brand text,
  labelled_at timestamptz not null default now(),
  primary key (event_id, maker, version),
  constraint event_labels_shape check (
    (state = 'labelled' and subject is not null
      and subject ~ '^[a-z0-9][a-z0-9 &+./''-]{0,39}$'
      and (brand is null or brand ~ '^[a-z0-9][a-z0-9 &+./''-]{0,29}$'))
    or (state <> 'labelled' and subject is null and brand is null))
);
comment on table public.event_labels is
  'What a model said about one search, per maker and label version. A sensitive or unknown search stores its state only.';
create index event_labels_user on public.event_labels (user_id, maker, version, state);
alter table public.event_labels enable row level security;
revoke all on table public.event_labels from public, anon, authenticated;
grant select, insert, update, delete on table public.event_labels to service_role;

create table public.persona_published (
  user_id uuid primary key,
  maker text not null,
  version integer not null,
  tz text not null,
  left_out jsonb not null,
  published_at timestamptz not null default now()
);
comment on table public.persona_published is
  'Which labels the stored persona of a user was built from, and how many searches were left out.';
alter table public.persona_published enable row level security;
revoke all on table public.persona_published from public, anon, authenticated;
grant select, insert, update, delete on table public.persona_published to service_role;

-- A user's searches that have words, outside practice sites. Never narrowed.
create or replace function public.persona_searches(p_user_id uuid)
returns table (id uuid, occurred_at timestamptz, keywords text)
language sql stable security invoker set search_path = ''
as $$
  select e.id, e.occurred_at, btrim(e.payload->>'keywords')
  from public.events e
  where e.user_id = p_user_id and e.type = 'searched'
    and jsonb_typeof(e.payload->'keywords') = 'string'
    and btrim(e.payload->>'keywords') <> ''
    and not exists (
      select 1 from public.site_registry s where s.site = e.site and s.practice
    );
$$;

-- A user's events that may go into a persona. With the setting persona.label_scope set
-- to '<maker>|<version>' for the transaction, a search that has words is kept only when
-- it carries a label of state labelled for that maker and version.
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
      or e.type <> 'searched'
      or not (jsonb_typeof(e.payload->'keywords') = 'string'
              and btrim(e.payload->>'keywords') <> '')
      or exists (
        select 1 from public.event_labels l
        where l.event_id = e.id and l.state = 'labelled'
          and l.maker || '|' || l.version = current_setting('persona.label_scope', true)
      )
    );
$$;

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
           'label', case when l.event_id is null then null
                         else jsonb_build_object('state', l.state, 'subject', l.subject, 'brand', l.brand) end)
         order by q.occurred_at, q.id), '[]'::jsonb)
  into v_rows
  from (
    select s.id, s.occurred_at, s.keywords from public.persona_searches(p_user_id) s
    order by s.occurred_at, s.id limit c_size offset p_page * c_size
  ) q
  left join public.event_labels l
    on l.event_id = q.id and l.maker = p_maker and l.version = p_version;
  return jsonb_build_object('searches', v_rows, 'page', p_page,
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
      select 1 from public.persona_searches(p_user_id) s where s.id::text = x->>'id')
  ) then
    raise exception 'a label names an event that is not a search of this user';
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
  from public.persona_searches(p_user_id) s
  left join public.event_labels l
    on l.event_id = s.id and l.maker = p_maker and l.version = p_version;
  if v_total > 0 and v_covered * 5 < v_total * 4 then
    raise exception 'labels cover % of % searches', v_covered, v_total;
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
  v_stored := public.traits_store(p_user_id, p_maker, p_traits);
  perform set_config('persona.label_scope', '', true);

  insert into public.persona_published (user_id, maker, version, tz, left_out)
  values (p_user_id, p_maker, p_version, p_tz, v_left)
  on conflict (user_id) do update
    set maker = excluded.maker, version = excluded.version, tz = excluded.tz,
        left_out = excluded.left_out, published_at = now();

  return jsonb_build_object('maker', p_maker, 'counted', v_counted->'traits',
                            'stored', v_stored->'stored', 'searches', v_counted->'searches',
                            'left_out', v_left);
end;
$$;

-- The persona as it was published. A user whose traits were never published this way is
-- shown no traits: older traits were made without the left-out rule.
create or replace function public.persona_read_scoped(p_user_id uuid)
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
declare
  v_pub public.persona_published;
  v_read jsonb;
begin
  select * into v_pub from public.persona_published p where p.user_id = p_user_id;
  if not found then
    return jsonb_build_object('user_id', p_user_id, 'read_at', now(),
                              'sources', '[]'::jsonb, 'traits', '[]'::jsonb, 'left_out', null);
  end if;
  perform set_config('persona.label_scope', v_pub.maker || '|' || v_pub.version, true);
  v_read := public.persona_read(p_user_id);
  perform set_config('persona.label_scope', '', true);
  return v_read || jsonb_build_object('left_out', v_pub.left_out, 'published_at', v_pub.published_at);
end;
$$;

revoke all on function public.persona_searches(uuid) from public, anon, authenticated;
revoke all on function public.persona_events(uuid) from public, anon, authenticated;
revoke all on function public.trait_inputs_page(uuid, text, text, integer, integer) from public, anon, authenticated;
revoke all on function public.labels_store(uuid, text, integer, jsonb) from public, anon, authenticated;
revoke all on function public.persona_publish(uuid, text, text, integer, jsonb) from public, anon, authenticated;
revoke all on function public.persona_read_scoped(uuid) from public, anon, authenticated;
grant execute on function public.persona_searches(uuid) to service_role;
grant execute on function public.persona_events(uuid) to service_role;
grant execute on function public.trait_inputs_page(uuid, text, text, integer, integer) to service_role;
grant execute on function public.labels_store(uuid, text, integer, jsonb) to service_role;
grant execute on function public.persona_publish(uuid, text, text, integer, jsonb) to service_role;
grant execute on function public.persona_read_scoped(uuid) to service_role;
