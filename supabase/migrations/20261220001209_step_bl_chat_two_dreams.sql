-- Step BL: the chat is told about the dream before the newest one, in plainer names.
--
-- The first live answers of the chat about a dream (19 December 2026) were wrong in two
-- ways. Asked when the last dream finished while a new one ran, it said it had only the
-- running one on record: chat_context gave the newest dream alone. And it said "0 of
-- your 16 sites read": it took the count of items kept from sites for the number of
-- sites, the two being named `sites` and `site_items`.
--
-- chat_dream_of gives one dream as the chat is told it. chat_context gives the newest
-- dream and the one before it, and names the counts so that they cannot be mixed up:
-- `sites_to_read` for how many sites a dream has, `items_from_sites` for what was kept.

create or replace function public.chat_dream_of(p_dream_id uuid)
returns jsonb
language sql stable security definer set search_path = ''
as $$
  select jsonb_build_object(
    -- open: still running. finished: done. stopped: ended early.
    'status', case when public.dream_is_working(d.id) then 'open' else d.status end,
    'started_at', d.created_at,
    'ended_at', public.dream_ended_at(d.id),
    -- True: the person ended it themselves.
    'skipped', d.skipped_at is not null,
    -- False: the dream waits for the pipeline to pick it up.
    'picked_up', d.runner_claimed_at is not null,
    -- How many sites this dream has to read, and how many it has read. Zero sites: the
    -- person is signed in to none, and the dream reads their accounts only.
    'sites_to_read', cardinality(d.sites),
    'sites_read', (
      select count(distinct j.site) from public.jobs j
      where j.dream_id = d.id and j.role = 'account_reader' and j.state = 'done'),
    -- The reads that follow the sites, in the order they run: waiting, running, done,
    -- failed or skipped.
    'reads', public.dream_reads_of(d.id),
    -- What this dream brought in, as numbers. Null: that read did not happen, or for the
    -- traits of an older dream, they have been made again since.
    'kept', public.dream_kept(d.id))
  from public.dreams d where d.id = p_dream_id;
$$;

revoke all on function public.chat_dream_of(uuid) from public, anon, authenticated;
grant execute on function public.chat_dream_of(uuid) to service_role;

-- chat_context as in step BJ, with the two dreams and the plainer name.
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
        where e.user_id = p_user_id and e.site not in ('gmail', 'plaid', 'plaid_sandbox', 'chat')),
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
