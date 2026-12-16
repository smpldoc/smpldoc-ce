# smpldoc-ce

The public Community Edition of smpldoc: a self-hosted service that reads emailed documents,
extracts field values and routes each job. It runs in the operator's own cloud account.
**Status: first code (2026-11-30): runner, journal, SQLite view, file or bucket storage, plain-text
extractor, PDF and image reader (Poppler and Tesseract, issue #9), relay link and SES/S3 mail, rules,
forwarding, bundle writing, a Kubernetes example. Python 3.12, standard library only, plus those two programs in the image. Features: `docs/FEATURES.md`.**

Product facts and wording arrive in `reference/` through an automated "Update reference data" pull
request. Never edit `reference/` by hand.

## Rules for every change

- **This is a public, security-sensitive project. Keep it observably safe.** Anyone should be able
  to read the repo and see that it is not malware and not a way in.
- No telemetry, no self-update, no outbound call except to a service the operator configured.
- Pin everything: every GitHub Action to a full commit SHA, every base image to a digest, every
  dependency to an exact version with a hash where the ecosystem supports it.
- No new runtime dependency without an issue that explains why. Prefer the standard library.
- Never commit secrets, keys or personal data. Never add `pull_request_target`.
- Tests first. Write the failing test, then the code. `domain/` imports nothing from a cloud
  library or an adapter.
- Workflows are few. `_auto:deploy` runs on pull requests, pushes to `main` and a weekly scan of the released
  image, and never publishes.
  `_manual:release` is the only workflow that publishes, from a version tag on `main`
  (`docs/RELEASES.md`). `_manual:ops` is for one-off actions with a dropdown. `scorecard` is the
  one exception to the naming, because OpenSSF requires it to be its own workflow.
- Releases are patch bumps by default (`docs/decisions/0001-patch-releases-by-default.md`). Leave
  changes under `[Unreleased]` until a maintainer starts a release.
- Commit messages and pull requests describe the change for a reader of the project: a short
  imperative summary, then why. No chat or session links, no tool trailers, no personal notes.
- Update `CHANGELOG.md` and the docs when behaviour changes.
- Every file of the app belongs to one feature in `smpldoc/features.json`. Raise a feature's version when its
  files change (fix: patch, new behaviour: minor, a change an older version cannot handle: major). Keep a pull request to
  one feature where you can (`docs/decisions/0004-features-versioned-on-their-own.md`).

## Checks (the same as CI)

```bash
python -B -m unittest discover -s scripts
python -B -m unittest discover -s tests -t .
python -B scripts/upgrade_test.py
python scripts/check_repo.py
python scripts/check_features.py --base origin/main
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

## Where things go

See `docs/ARCHITECTURE.md`. Every doc: `docs/README.md`. Portal look: `docs/DESIGN.md`. Dev environment:
`.claude/dev-env.md`.
