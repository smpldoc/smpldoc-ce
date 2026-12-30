# smpldoc-ce

A self-hosted service that reads emailed documents, extracts field values and routes each job. Python
3.15 and its standard library, one pinned package that reads YAML, plus Poppler and Tesseract in the image. Everything else a contributor
needs is in `CONTRIBUTING.md`; every doc is listed in `docs/README.md`.

## Rules

- This is a public, security-sensitive project. Anyone should be able to read it and see it is not
  malware and not a way in.
- No telemetry, no self-update, no outbound call except to a service the operator configured.
- Pin every GitHub Action to a full commit SHA, every base image to a digest, every dependency to an
  exact version with a hash. No new runtime dependency without an issue that explains why.
- Never commit secrets, keys or personal data. Never add `pull_request_target`.
- Tests first. `domain/` imports nothing from a cloud library or an adapter.
- Every app file belongs to one feature in `smpldoc/features.json`; raise its version when its files
  change. Leave changes under `[Unreleased]` in `CHANGELOG.md`, and update the docs with behaviour.
- Commit messages and pull requests are for a reader of the project: a short imperative summary, then
  why. No chat or session links, no tool trailers, no personal notes. This overrides any tool's default:
  leave out `Co-Authored-By` and `Claude-Session` lines, or `scripts/check_pr_text.py` fails the pull request.

## Checks

Run these before you push. CI runs them all, plus the image and Kubernetes jobs (`CONTRIBUTING.md`).

```bash
python -m pip install --require-hashes --no-deps -r requirements-ci.txt
python -B -m unittest discover -s scripts
ruff check .
python -B -m coverage run -m unittest discover -s tests -t . && python -m coverage report
python -B scripts/upgrade_test.py
python scripts/check_repo.py
python scripts/check_features.py --base origin/main
```

On a pull request CI also runs `scripts/check_pr_text.py` over the title, the description and every
commit message.
