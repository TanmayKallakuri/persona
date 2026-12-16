-- Step AM: Netflix, the first real site.
--
-- This adds the site and where it is signed in to. It approves nothing: the read
-- addresses (site_approve_read) and the hosts (site_approve_hosts) are set on a
-- founder's word, and the row in site_login_owners is written by a founder by hand.
-- Until all three are there, nobody is signed in to Netflix and nothing is opened.
--
-- A real site is not a practice site: the login saved for it is one person's own account.

insert into public.site_registry (site, summary, signin_url)
values (
  'netflix',
  'Netflix account. What was watched, read from the account''s own viewing activity page.',
  'https://www.netflix.com/login'
)
on conflict (site) do nothing;
