-- Step BO: Best Buy, the first real site with a founder's own login.
--
-- On a founder's word of 20 December 2026: he wants his own saved logins tried on real
-- sites. Best Buy is the shop of step BM's list he has a login of his own for, and its
-- sign-in and account pages are on one host.
--
-- This adds the site and where it is signed in to. It approves nothing: the read
-- addresses (site_approve_read) and the hosts (site_approve_hosts) are set on a founder's
-- word, and the row in site_login_owners is written by a founder by hand. Until all three
-- are there, nobody is signed in to it and nothing of it is opened.
--
-- A real site is not a practice site: the login saved for it is one person's own account.
-- Signed out, from a cloud browser that was not Kernel, its purchase history answered
-- HTTP 403 on 20 December 2026. A block ends the run (rule 3) and is not gone around.

insert into public.site_registry (site, summary, signin_url)
values (
  'bestbuy',
  'Best Buy account. What was bought, read from the account''s own purchase history.',
  'https://www.bestbuy.com/identity/global/signin'
)
on conflict (site) do nothing;
