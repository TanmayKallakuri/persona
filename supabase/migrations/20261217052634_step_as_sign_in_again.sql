-- Step AS: signing in again from the app.
--
-- When a dream finds a kept session signed out, the connection becomes needs_sign_in and
-- waits for the user. Until now the app had no way to ask: app_connect asked for a sign-in
-- only on a connection that was new. A practice store's session lasts about a day, so
-- after one dream no second could start.
--
-- Now a tap on a site that needs a sign-in is the user asking for one. The connection
-- goes back to new with a sign-in asked for, and the next pickup hands it to one welcome
-- for one pass, as for a first sign-in. Everything else about app_connect is unchanged: a
-- site that is stopped or not approved is refused, on a real site only the login's owner
-- may ask, and a sign-in that ended with no session (signin_failed) is not asked for again.

create or replace function public.app_connect(p_site text)
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_user uuid := (select auth.uid());
  v_opened jsonb;
  v_connection public.account_connections%rowtype;
begin
  if v_user is null then
    raise exception 'sign in first';
  end if;
  -- A token outlives its account for a while.
  if not exists (select 1 from auth.users u where u.id = v_user) then
    raise exception 'sign in first';
  end if;
  -- The sign-in a pickup makes uses the login saved for the site. On a practice site any
  -- user may ask for it. On a real site only the person whose login it is. The words are
  -- the same for a site that does not exist, so nothing is told about a site by asking.
  if not public.site_login_is_for(p_site, v_user) then
    raise exception 'the site is not approved for a sign-in from the app';
  end if;
  -- connection_open refuses a site that is not approved or is stopped for the user.
  v_opened := public.connection_open(v_user, p_site);
  -- Ask for the sign-in. A connection whose sign-in is asked for, taken, started or ended
  -- is left as it is: a second tap never asks for a second pass. The one exception is a
  -- sign-in that was closed as process_ended with no welcome ever started: nothing was
  -- typed, so it is asked for again.
  update public.account_connections
  set signin_asked_at = now(), signin_claimed_at = null, signin_claim = null, signin_outcome = null
  where id = (v_opened->>'connection_id')::uuid and status = 'new'
    and signin_started_at is null
    and ((signin_asked_at is null and signin_outcome is null) or signin_outcome = 'process_ended');
  -- A connection whose kept session was found signed out waits for the user (rule 15).
  -- This is the user asking: the connection goes back to new and one new pass is asked
  -- for. Nothing but this tap does it, and a second tap finds it new and asks nothing more.
  update public.account_connections
  set status = 'new', signin_asked_at = now(), signin_claimed_at = null, signin_claim = null,
      signin_started_at = null, signin_outcome = null, checked_at = now()
  where id = (v_opened->>'connection_id')::uuid and status = 'needs_sign_in';
  select * into v_connection from public.account_connections c
  where c.id = (v_opened->>'connection_id')::uuid;
  -- The profile name and the host list stay with the pipeline.
  return jsonb_build_object(
    'site', v_opened->>'site',
    'status', public.app_site_status(
      v_connection.status, v_connection.signin_asked_at, v_connection.signin_started_at,
      v_connection.signin_outcome)
  );
end;
$$;
