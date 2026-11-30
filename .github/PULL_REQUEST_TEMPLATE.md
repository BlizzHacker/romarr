## What and why

<!-- What changes, and the problem it solves. Link the issue: Fixes #123 -->

## How it was verified

<!-- Tests added or changed, and anything you ran by hand. A bug fix needs a test that fails without it. -->

- [ ] `python -m pytest tests/ -q` passes (or the failing tests are unrelated and named below)
- [ ] New behaviour has tests; a bug fix has a regression test
- [ ] No credentials, tokens, private URLs or personal data in the diff, tests or fixtures
- [ ] Docs updated where behaviour or settings changed
- [ ] Security-relevant changes (auth, open routes, archive extraction, plugins, secrets handling) are called out here and keep `SECURITY.md` accurate

## Notes for the reviewer

<!-- Anything risky, anything deliberately left out, follow-ups. -->
