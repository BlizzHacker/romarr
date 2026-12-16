# Contributing to ROMarr

Thanks for helping. This page is the short version of how a change gets into
ROMarr. [`AGENTS.md`](AGENTS.md) is the detailed map of the code and of the
invariants the test suite enforces; read the part that matches what you are
touching.

For UI changes, follow the [UI consistency guide](docs/design/ui-consistency.md).

## Ways to help

- **Report a bug or ask for a feature** with the
  [issue forms](https://github.com/BlizzHacker/romarr/issues/new/choose). Give
  the ROMarr version, how you installed it, the exact error, and remove API
  keys, passwords, cookies and private download links first.
- **Report a security problem privately** through a
  [security advisory](https://github.com/BlizzHacker/romarr/security/advisories/new),
  never a public issue. See [`SECURITY.md`](SECURITY.md).
- **Ask for help** on [GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions); see
  [`SUPPORT.md`](SUPPORT.md) for what counts as an official build.
- **Make a theme.** Build one under Settings → Themes, then share it through a
  [theme submission](https://github.com/BlizzHacker/romarr/issues/new?template=theme_submission.yml)
  or a pull request; see [`docs/THEMES.md`](docs/THEMES.md).
- **Send a pull request.** For anything larger than a fix, open an issue first
  so the direction is agreed before you spend the time.

## Set up

ROMarr's server is Python standard library plus `requests`. CI runs the suite on
Python 3.13 and the Windows source check on 3.11 and 3.13.

```bash
git clone https://github.com/BlizzHacker/romarr.git
cd romarr
python -m venv .venv && . .venv/bin/activate       # Windows: .venv\Scripts\activate
pip install -r requirements.txt -r requirements-discord.txt pytest
python -m romarr                                    # http://localhost:6868
```

Do not add runtime dependencies or a frontend build step without a clear,
tested requirement. That small surface is deliberate (see the Dependencies
section of [`SECURITY.md`](SECURITY.md)).

## Tests are required

Every behaviour change comes with a test, and every bug fix with a regression
test that fails without the fix. Tests run offline: the default run excludes
anything marked `network`, and tests must never reach a live indexer or service.

```bash
python -m pytest tests/ -q                 # the full offline suite
python -m pytest tests/test_wired.py tests/test_ui_pages.py tests/test_openapi.py \
  tests/test_security_claims.py tests/test_brand.py tests/test_docker_install.py \
  tests/test_repo_hygiene.py -q            # fast structural checks
git diff --check
```

A scoring or matching change needs a test over a frozen set of real release
titles that asserts the exact ranking, not that "something was returned".

Some tests inspect the repository itself (every module must be reachable, every
route must be in the OpenAPI document, `SECURITY.md` must match the code). If one
fails after your change, the change is incomplete, not the test. The list is in
[`AGENTS.md`](AGENTS.md#test-enforced-repository-invariants).

## Code expectations

- Write the product name as **ROMarr** in UI text, prose, comments and docs;
  keep technical identifiers lowercase (`romarr`, `ROMARR_DATA`).
- Never match a language, region, tag or file format by bare substring against
  a release title; use word boundaries and parsed extensions.
- Never log, serialize or interpolate credentials, tokens or config objects.
- Check that an archive member resolves inside its destination before
  extracting, and drop a member that does not.
- Keep docstrings short and accurate on new or changed modules and functions.
- Keep a change focused. Unrelated clean-ups go in their own pull request.

## Pull requests

- Use [Conventional Commits](https://www.conventionalcommits.org/) for the
  title and commits: `fix:`, `feat:`, `test:`, `docs:`, `refactor:`, `chore:`,
  `ci:`.
- Fill in the pull request template. Say what you ran and what you did not.
- `main` is protected. A pull request needs the required checks to pass
  (`test`, `image`, `image-browser`, the native desktop proof and the two
  `source-smoke` jobs) and every review conversation resolved. Code review comes
  from the maintainers and from CodeRabbit, which reads
  [`.coderabbit.yaml`](.coderabbit.yaml).
- Do not commit credentials, `.env` files, real `romarr.json` state, game files
  or BIOS images. GitHub push protection and secret scanning are on, and so is
  CodeQL.
- Packaging and CI changes (`Dockerfile*`, `.github/workflows/`, `packaging/`)
  state in the description whether they add, remove or change a required check.

## Licence

ROMarr is released under the [MIT licence](LICENSE). By sending a pull request
you agree that your contribution is licensed under the same terms.

## Questions about security tooling

How releases are scanned, signed and attested, and how to verify them, is in
[`docs/SUPPLY-CHAIN.md`](docs/SUPPLY-CHAIN.md).
