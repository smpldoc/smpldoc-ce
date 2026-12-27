# Contributing

Thanks for helping improve smpldoc Community Edition.

## Before you start

- For bugs and small fixes, open a pull request directly or file an issue first.
- For new features, adapters or larger changes, open an issue to discuss the idea before you write
  code.
- For security issues, follow [SECURITY.md](SECURITY.md) instead of opening an issue.

The code is Python 3.15 and its standard library, with one pinned package that reads YAML ([decision 0008](docs/decisions/0008-one-yaml-package.md)). How the parts fit: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
You need no cloud account to develop: the tests run in-process, with a stand-in relay and a stand-in
S3 on loopback.

## Checks

Run these before you push. CI runs the same checks.

```bash
python -B -m unittest discover -s scripts
python -B -m unittest discover -s tests -t .
python -B scripts/upgrade_test.py
python scripts/check_repo.py
python scripts/check_features.py --base origin/main
```

CI also lints and measures coverage, with tools pinned by hash in `requirements-ci.txt`, which also holds the one package the image has. To run the same locally:

```bash
python -m pip install --require-hashes --no-deps -r requirements-ci.txt
ruff check .
python -B -m coverage run -m unittest discover -s tests -t . && python -m coverage report
```

With Docker on Linux, the end-to-end test of the image that CI runs:

```bash
docker build -t smpldoc-ce:ci . && python -B scripts/image_smoke.py smpldoc-ce:ci
```

`ruff.toml` lists the lint rules and why each ignored one is safe here. `.coveragerc` holds the
coverage floor: raise it as tests are added, never lower it to get a change through.

## Rules this project holds itself to

- Tests first. Add a failing test, then the change.
- Pin everything. Every GitHub Action goes in as a full commit SHA with the version in a comment.
  Every base image goes in with a digest. Every dependency is an exact version with a hash.
- No new runtime dependency without discussing it in an issue first.
- No telemetry, no self-update, no outbound call except to a service the operator configured.
- Never commit secrets, keys or personal data.
- `smpldoc/domain/` imports nothing from a cloud library or an adapter.

## Features and versions

Every file of the app belongs to one feature in `smpldoc/features.json`, which holds each feature's
version, a one-line description and its files. A feature has its own
version so two images can be compared part by part: `status` and `/metrics` show them.

When you change a feature's files, raise its version: a fix raises the patch, new behaviour the
minor, and a change an older version cannot handle (stored data it cannot read, a setting removed, a
changed shape of what is sent out) the major. `python scripts/check_features.py --base origin/main`
says which features need it. Then bring the feature's entry in [docs/as-built/](docs/as-built/README.md) to
the new version, with the tests that are expected to prove it. Every feature has unit tests. Keep a pull request to one feature where you can.

## Pull requests

- Keep each pull request focused on one change.
- Add or update tests for behaviour changes, and update the docs and `CHANGELOG.md` under
  `[Unreleased]`.
- Make sure CI is green.
- Write the commit message for someone reading the project's history: a short imperative summary,
  then why. Commit with your GitHub no-reply address if you don't want your own address public.

## Releases

Maintainers release from the **Actions** tab with `_manual:release`. Merging a pull request never
publishes anything. The `candidate` step builds the image once, pushes it as `<version>-candidate`, and runs
every check on both platforms. The `release` step, started separately, gives that same digest the version tag
and publishes the release. Releases are patch bumps by default; a minor or major version is a deliberate
choice that the release notes explain. How releases are made and checked:
[docs/RELEASES.md](docs/RELEASES.md).

By submitting a contribution, you agree it's licensed under the [Apache License 2.0](LICENSE).

## Brand

The icon is a green tile with a page, its corner folded, two lines of text and an arrow: a document
is read, then sent on. The wordmark is "smpldoc", always lowercase, outlined into a path so it loads
no font. The files are in `docs/assets/brand/` and `smpldoc/portal/` (`icon.svg`, `wordmark.svg`);
the portal's colours are the tokens at the top of `smpldoc/portal/portal.css`.

- Don't recolour, stretch, outline or add effects to the icon or the wordmark.
- Don't set the name in another typeface. Write it as `smpldoc` in text, also at the start of a
  sentence.
- The portal uses the reader's system font. Its own page titles are set in Newsreader, with the key word in
  green italic. The two font files are in `smpldoc/portal/fonts/` with their licence (SIL Open Font License),
  and the portal serves them itself, so nothing is loaded from elsewhere and the CSP stays strict.
- A title that came from an email, such as a job's subject, is always plain text in the system font.

## Code of conduct

This project follows the [Code of Conduct](CODE_OF_CONDUCT.md).
