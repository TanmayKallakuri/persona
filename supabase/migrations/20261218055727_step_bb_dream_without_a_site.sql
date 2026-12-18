-- Step BB: a dream can start with no site to read.
--
-- A founder's word of 17 December 2026: the practice store can wait. Until now a dream
-- could start only with a site signed in, and the practice store was the only site. But
-- a dream is also what the reads of a person's accounts hang off: when it ends, the
-- pickup reads the mail and the calendar through Google and the bank, and makes the
-- traits. So a person who connected Google or a bank may now start a dream with no site.
--
-- 1. dreams.sites may be empty. A dream with no site starts no job and ends at once.
-- 2. app_start_dream: with no signed-in site, a connected Google account or a bank is
--    enough. With neither, it is refused as before. Everything else is unchanged: one
--    open dream at a time, one start a day except for a test account, and the signed-in
--    sites that are not stopped are still read when there are any.

alter table public.dreams drop constraint dreams_sites_check;
alter table public.dreams add constraint dreams_sites_check
  check (cardinality(sites) between 0 and 20);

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

  select array_agg(c.site order by c.site) into v_sites
  from public.account_connections c
  join public.site_registry s on s.site = c.site
  where c.user_id = v_user and c.status = 'signed_in'
    and s.approved_at is not null and jsonb_array_length(s.read_addresses) > 0
    and s.hosts_approved_at is not null and jsonb_array_length(s.allowed_hosts) > 0
    and not exists (
      select 1 from public.site_stops st
      where st.user_id = v_user and st.site = c.site and st.cleared_at is null);
  -- With no site to read, a dream still has the accounts a person connected: after it the
  -- pickup reads the mail and the calendar through Google, and the bank. One of them is
  -- enough to start. With none there is nothing for a dream to do.
  if v_sites is null then
    if not exists (
         select 1 from public.google_connections g
         where g.user_id = v_user and g.status = 'connected')
       and not exists (select 1 from public.plaid_items i where i.user_id = v_user) then
      raise exception 'no site is signed in';
    end if;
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
