-- Step L follow-up, from Claude Code's review of pull request 29.
--
-- A job that found the kept session signed out could set the connection back to
-- needs_sign_in after the user had already signed in again: the job was still running when
-- the welcome was recorded. The trigger now leaves the connection alone when the last
-- sign-in is later than the job's start.

create or replace function public.jobs_stop_guard()
returns trigger
language plpgsql security invoker set search_path = ''
as $$
declare
  v_user uuid;
begin
  if tg_op = 'INSERT' then
    if new.role = 'account_reader' then
      select d.user_id into v_user from public.dreams d where d.id = new.dream_id;
      if exists (
        select 1 from public.site_stops s
        where s.user_id = v_user and s.site = new.site and s.cleared_at is null
      ) then
        raise exception 'this site is stopped';
      end if;
    end if;
    return new;
  end if;

  if new.role = 'account_reader' and new.state is distinct from old.state then
    if new.state = 'failed' and new.reason_code in ('page_block_lost', 'page_block_not_set')
       and exists (select 1 from public.events e where e.run_id = new.id) then
      raise exception 'a job that ends without its page block stores no events';
    end if;
    if new.state = 'blocked'
       or (new.state = 'failed'
           and new.reason_code in ('signin_rejected', 'page_block_lost', 'page_block_not_set')) then
      select d.user_id into v_user from public.dreams d where d.id = new.dream_id;
      insert into public.site_stops (user_id, site, reason_code, job_id)
      values (v_user, new.site, new.reason_code, new.id)
      on conflict (user_id, site) where cleared_at is null do nothing;
    end if;
    if new.connection_id is not null then
      if new.state = 'failed' and new.reason_code in ('session_not_signed_in', 'no_kept_session') then
        -- Only when the job started after the last sign-in: a job that was already running
        -- must not undo a welcome that came after it started.
        update public.account_connections
        set status = 'needs_sign_in', checked_at = now()
        where id = new.connection_id
          and (signed_in_at is null or signed_in_at <= new.started_at);
      elsif new.state = 'done' then
        update public.account_connections set checked_at = now() where id = new.connection_id;
      end if;
    end if;
  end if;
  return new;
end;
$$;
