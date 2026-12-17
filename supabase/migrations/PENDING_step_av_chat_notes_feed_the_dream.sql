-- Step AV: the chat's notes feed the dream.
--
-- A note the chat kept (step AQ) can now stand behind a trait. A trait is stored only
-- with the ids of the events behind it, so a note first becomes an event.
--
-- 1. chat_notes_to_events makes one event of each note of a user that is not one yet: the
--    line chat, the type said, the collector chat, the time the note was kept. A note is
--    an event at most once, whatever is called again. It returns counts only.
-- 2. persona_words also gives what a person said, and the items they looked at (type
--    viewed, which the reader stores from another step on), shaped like the saved items.
--    persona_events, with the label scope set, keeps either only when it is labelled.
-- 3. trait_inputs_page hands the notes out first, the sensitive ones before the others
--    and then the newest first: a founder's word of 16 December 2026. Every other item
--    follows, oldest first as before. Nothing else in it changed.
--
-- A said event counts only when its note id names a note of the same user. The ingest
-- path can store an event of any type the table allows, and one it stored as said, with
-- no note behind it, is in no words and among no persona events.
--
-- A note's text is now stored twice: in chat_notes and in its event's payload, under
-- text, which persona_read does not show.

-- Where the events go. The line is no site: it has no address and nothing reads it.
insert into public.site_registry (site, summary) values
  ('chat', 'What a person said in the chat, kept as notes.')
on conflict (site) do nothing;

alter table public.events drop constraint events_collector_check;
alter table public.events add constraint events_collector_check
  check (collector in ('export', 'email', 'session', 'api', 'chat'));
alter table public.events drop constraint events_type_check;
alter table public.events add constraint events_type_check
  check (type in ('viewed', 'searched', 'saved', 'purchased', 'returned', 'reviewed', 'booked', 'said'));

-- A note is an event once.
create unique index events_chat_said_once
  on public.events ((payload->>'note_id'))
  where collector = 'chat' and type = 'said';

-- Make an event of each note of the user that is not one yet. Returns how many notes the
-- user holds and how many events this call made.
create function public.chat_notes_to_events(p_user_id uuid)
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
declare
  v_notes integer;
  v_made integer;
begin
  insert into public.events (user_id, site, collector, type, occurred_at, item_ref, payload)
  select c.user_id, 'chat', 'chat', 'said', c.created_at, c.id::text,
         jsonb_build_object('text', c.text, 'sensitive', c.sensitive, 'note_id', c.id)
  from public.chat_notes c
  where c.user_id = p_user_id
  on conflict do nothing;
  get diagnostics v_made = row_count;
  select count(*) into v_notes from public.chat_notes c where c.user_id = p_user_id;
  return jsonb_build_object('notes', v_notes, 'made', v_made);
end;
$$;

revoke all on function public.chat_notes_to_events(uuid) from public, anon, authenticated;
grant execute on function public.chat_notes_to_events(uuid) to service_role;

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
    );
$$;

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
      or exists (
        select 1 from public.event_labels l
        where l.event_id = e.id and l.state = 'labelled'
          and l.maker || '|' || l.version = current_setting('persona.label_scope', true)
      )
    );
$$;

-- The items in the order the trait maker keeps: what the person said first, the sensitive
-- notes before the others and then the newest first, and after them every other item,
-- oldest first as before.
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
