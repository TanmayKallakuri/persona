-- Step AN: Old Navy and Macy's, the first real sites.
--
-- They are the two shops from the top of a founder's own mail receipts whose sign-in page
-- the pipeline's browser can open (no stealth, no proxy, checked signed out on 16 December
-- 2026) and whose sign-in and account pages are on one host.
--
-- This adds the sites and where each is signed in to. It approves nothing: the read
-- addresses (site_approve_read) and the hosts (site_approve_hosts) are set on a founder's
-- word, and the row in site_login_owners is written by a founder by hand. Until all three
-- are there for a site, nobody is signed in to it and nothing of it is opened.
--
-- A real site is not a practice site: the login saved for it is one person's own account.

insert into public.site_registry (site, summary, signin_url)
values
  (
    'oldnavy',
    'Old Navy account. What was bought, read from the account''s own order history.',
    'https://secure-oldnavy.gap.com/my-account/sign-in'
  ),
  (
    'macys',
    'Macy''s account. What was bought, read from the account''s own purchase history.',
    'https://www.macys.com/account/signin'
  )
on conflict (site) do nothing;
