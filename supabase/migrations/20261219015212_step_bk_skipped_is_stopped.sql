-- Step BK: a dream the person skipped is stopped, not finished.
--
-- The first live skip of step BJ (18 December 2026) ended a dream whose sites were done
-- and whose mail was being read. Its reads were skipped, as meant, and Home then said
-- "Last dream finished": app_skip_dream left the status as the sites had set it. A dream
-- the person ended did not finish. app_skip_dream as in step BJ, with that one change.

create or replace function public.app_skip_dream()
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_user uuid := (select auth.uid());
  v_dream public.dreams%rowtype;
begin
  if v_user is null then
    raise exception 'sign in first';
  end if;
  if not exists (select 1 from public.test_users t where t.user_id = v_user) then
    raise exception 'not a test account';
  end if;
  for v_dream in
    select d.* from public.dreams d
    where d.user_id = v_user and public.dream_is_working(d.id)
    for update of d
  loop
    update public.jobs
    set state = 'abandoned', reason_code = 'dream_skipped', finished_at = now()
    where dream_id = v_dream.id and state = 'running';
    -- A read that waits is never started, and the pickup stops the one that runs when it
    -- next looks (dream_read_wanted).
    update public.dream_reads
    set state = 'skipped', finished_at = now()
    where dream_id = v_dream.id and state in ('waiting', 'running');
    -- A dream the person ended is stopped, also when its sites were already done: it
    -- did not finish.
    update public.dreams
    set status = 'stopped',
        finished_at = case when status = 'open' then now() else finished_at end,
        skipped_at = now()
    where id = v_dream.id;
  end loop;
  -- With no open dream there is nothing to skip, and the state is the answer.
  return public.app_state();
end;
$$;
