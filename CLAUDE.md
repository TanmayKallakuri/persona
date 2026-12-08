# Persona: rules for coding agents
1. Never commit, print or log API keys, passwords, cookies or verification codes. `.env` and
   `*.csv` stay git-ignored.
2. The browsing agent is read-only: it navigates and reads. It never buys, cancels, edits or submits.
3. No stealth mode, proxies, fingerprint spoofing or CAPTCHA solving. A block is logged and the
   run stops.
4. Every model call goes through the spend guard.
5. The model never sees passwords or verification codes.
6. Implement only the current step's task. No extra features.
7. `supabase/` and `docs/` are maintained from the planning chat. Do not edit them.
8. One branch per step, a pull request, and no direct pushes to main.
