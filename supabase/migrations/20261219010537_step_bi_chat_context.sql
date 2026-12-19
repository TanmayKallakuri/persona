-- Step BI: the chat knows how far the dream is and what Persona has learned.
--
-- A founder's word of 18 December 2026: the chat says "while I'm learning about you", so
-- it has to know the progress of the pipeline and what was learned. Until now the chat's
-- model was handed the conversation and nothing else.
--
-- chat_context gives, for one user, what the `chat` function hands the model with each
-- message: the newest dream as times, states and counts, what is connected, how much is
-- held, and the person's traits. No event's words, no mail, no note, no token, no account
-- name or address. It is for the service role only: the `chat` function calls it for the
-- user Supabase Auth named, and nothing of it is stored again.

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
    'dream', case when v_dream.id is null then null else jsonb_build_object(
      -- open: still running. finished: done. stopped: ended early.
      'status', v_dream.status,
      'started_at', v_dream.created_at,
      'finished_at', v_dream.finished_at,
      -- False: the dream waits for the pipeline to pick it up.
      'picked_up', v_dream.runner_claimed_at is not null,
      'sites', cardinality(v_dream.sites),
      'sites_read', (
        select count(distinct j.site) from public.jobs j
        where j.dream_id = v_dream.id and j.role = 'account_reader' and j.state = 'done'),
      'calendar_read', exists (
        select 1 from public.google_calendar_reads r
        where r.user_id = p_user_id and r.read_at >= v_dream.created_at),
      'new_items', (
        select count(*) from public.events e
        where e.user_id = p_user_id and e.captured_at >= v_dream.created_at),
      'traits_remade', exists (
        select 1 from public.traits t
        where t.user_id = p_user_id and t.computed_at >= v_dream.created_at)
    ) end,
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
      'site_items', (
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

revoke all on function public.chat_context(uuid) from public, anon, authenticated;
grant execute on function public.chat_context(uuid) to service_role;
