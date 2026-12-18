-- Step BD: a dream needs Google.
--
-- A founder's word of 18 December 2026: "a dream cannot start from either alone it needs
-- google". Step BB had let a dream start with a bank alone, and before it a signed-in
-- site alone was enough. Now app_start_dream starts a dream only for a person whose
-- Google account is connected. With it, the signed-in sites that are not stopped are
-- read as before, and so is the bank. Without it the call is refused with
-- "google is not connected", whatever else is connected.
--
-- Nothing else changes: one open dream at a time, one start a day except for a test
-- account, and a dream may have no site.

create or replace function public.app_start_dream()
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_user uuid := (select auth.uid());
  v_sites text[];
  v_dream uuid := gen_random_uuid();
begin
  if v_user is null then
    raise exception 'sign in first';
  end if;
  -- One call at a time for a user, so two taps cannot open two dreams.
  perform pg_advisory_xact_lock(hashtextextended('app_start_dream:' || v_user::text, 0));

  -- A dream that is still open is the answer: no second one.
  if exists (select 1 from public.dreams d where d.user_id = v_user and d.status = 'open') then
    return public.app_state();
  end if;
  -- A dream costs model calls and browser time. One start a day for a user. A test
  -- account, one a founder named in test_users, may start one whenever none is open.
  if not exists (select 1 from public.test_users t where t.user_id = v_user) and exists (
    select 1 from public.dreams d
    where d.user_id = v_user and d.created_at > now() - interval '24 hours'
  ) then
    raise exception 'a dream was started less than a day ago';
  end if;

  -- A dream needs the person's Google account: the mail and the calendar are where a
  -- persona starts (a founder's word of 18 December 2026). A bank or a signed-in site
  -- alone starts none. With Google connected they are read as well.
  if not exists (
    select 1 from public.google_connections g
    where g.user_id = v_user and g.status = 'connected') then
    raise exception 'google is not connected';
  end if;

  select array_agg(c.site order by c.site) into v_sites
  from public.account_connections c
  join public.site_registry s on s.site = c.site
  where c.user_id = v_user and c.status = 'signed_in'
    and s.approved_at is not null and jsonb_array_length(s.read_addresses) > 0
    and s.hosts_approved_at is not null and jsonb_array_length(s.allowed_hosts) > 0
    and not exists (
      select 1 from public.site_stops st
      where st.user_id = v_user and st.site = c.site and st.cleared_at is null);
  -- With no site to read the dream starts no job, and the pickup reads the accounts.
  if v_sites is null then
    v_sites := '{}';
  end if;

  -- The job ceiling is at least one: the table asks for it, and a dream with no site
  -- starts no job.
  perform public.dream_open(
    v_dream, v_user, v_sites[1:20], greatest(1, least(50, 2 * least(20, cardinality(v_sites))))
  );
  -- The mark a pickup looks for. A dream a founder opens by hand has none.
  update public.dreams set runner_asked_at = now() where id = v_dream;
  return public.app_state();
end;
$$;
