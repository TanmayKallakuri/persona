-- A mail is shown to the extractor once, whichever model read it.
--
-- Until now the ids were handed out for one model alone, so another extractor opened the
-- same mails again. every_model tells the pipeline that this change is live: without it the
-- pipeline opens no mail. p_maker is not used any more. It stays, so that the dream
-- function and its op mail_known do not change.
create or replace function public.mail_reads_known(p_user_id uuid, p_maker text)
returns jsonb
language sql stable security invoker set search_path = ''
as $$
  select jsonb_build_object('every_model', true, 'ids', coalesce(
    (select jsonb_agg(r.mail_id order by r.mail_id) from public.mail_reads r
     where r.user_id = p_user_id),
    '[]'::jsonb));
$$;
