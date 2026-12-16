# Contributing

Thanks for helping improve smpldoc Community Edition.

## Before you start

- For bugs and small fixes, open a pull request directly or file an issue first.
- For new features, adapters or larger changes, open an issue to discuss the idea before you write
  code.
- For security issues, follow [SECURITY.md](SECURITY.md) instead of opening an issue.

## Project status

The core runner and first adapters exist (standard library only, Python 3.12). The feature list is
`docs/FEATURES.md`. Reviews of `docs/ARCHITECTURE.md`, `docs/RELAY_PROTOCOL.md` and `SECURITY.md`
are especially welcome.

## Checks

Run both before you push. CI runs the same checks.

```bash
python -B -m unittest discover -s scripts
python -B -m unittest discover -s tests -t .
python -B scripts/upgrade_test.py
python scripts/check_repo.py
```

CI also lints and measures coverage, with tools pinned by hash in `requirements-ci.txt` (never a
runtime dependency). To run the same locally:

```bash
python -m pip install --require-hashes --no-deps -r requirements-ci.txt
ruff check .
python -B -m coverage run -m unittest discover -s tests -t . && python -m coverage report
```

With Docker on Linux, the end-to-end test of the image that CI runs:

```bash
docker build -t smpldoc-ce:ci . && python -B scripts/image_smoke.py smpldoc-ce:ci
```

`ruff.toml` lists the lint rules and why each ignored one is safe here. `.coveragerc` holds the coverage
floor: raise it as tests are added, never lower it to get a change through.

## Rules this project holds itself to

- Tests first. Add a failing test, then the change.
- Pin everything. Every GitHub Action goes in as a full commit SHA with the version in a comment.
  Every base image goes in with a digest.
- No new runtime dependency without discussing it in an issue first.
- No telemetry, no self-update, no outbound call except to a service the operator configured.
- Never commit secrets, keys or personal data.
- Don't edit `reference/`. It is copied in by an automated pull request from the project's
  standards source.

## Pull requests

- Keep each pull request focused on one change, and to one feature where you can. Raise the version of each
  feature whose files you changed in `smpldoc/features.json`; CI says which ones ([decision 0004](docs/decisions/0004-features-versioned-on-their-own.md)).
- Add or update tests for behavior changes.
- Make sure CI is green.
- Write the commit message for someone reading the project's history: a short imperative summary,
  then why. Commit with your GitHub no-reply address if you don't want your own address public.

## Releases

Maintainers release from the **Actions** tab with `_manual:release`. Merging a pull request never
publishes anything. How releases are made and checked: [docs/RELEASES.md](docs/RELEASES.md).

By submitting a contribution, you agree it's licensed under the [Apache License 2.0](LICENSE).

## Code of conduct

This project follows the [Code of Conduct](CODE_OF_CONDUCT.md).
