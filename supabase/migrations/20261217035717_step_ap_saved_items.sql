-- Step AP: what a person saved on a shop (favourites, a wish list) goes into the persona.
--
-- The reader now reads a saved-items page of the approved list as well as the order
-- pages, and stores each saved item as an event of type saved. The page shows no date for
-- a saved item, so the event carries the day of the read.
--
-- 1. A saved item is stored once: its item_ref is built by code from the page's address
--    and the item's name, so a later read of the same list adds nothing.
-- 2. persona_words also gives the saved items that have a name, so they are labelled with
--    the searches and the purchases and count toward an interest.
-- 3. persona_events, with the label scope set, keeps a saved item only when it carries a
--    label of state labelled, as it does for a purchase. One labelled sensitive stays out.
--
-- No trait made in SQL reads a saved item: each of them reads searches or purchases only.

create unique index events_session_saved_once
  on public.events (user_id, site, item_ref)
  where collector = 'session' and type = 'saved';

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
    and (
      coalesce(current_setting('persona.label_scope', true), '') = ''
      or e.type not in ('searched', 'purchased', 'saved')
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
