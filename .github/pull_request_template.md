## What this changes

<!-- A short description of the change and why it's needed. Link any related issue. -->

## Checklist

- [ ] The checks in CONTRIBUTING.md pass (tests, upgrade test, `check_repo.py`, `check_features.py`)
- [ ] Added or updated tests, docs and `CHANGELOG.md` for behaviour changes
- [ ] Each feature whose files changed has a higher version in `smpldoc/features.json` (`python scripts/check_features.py --base origin/main`)
- [ ] No secrets, keys, personal data or personal notes in the diff or the commit messages
- [ ] Any new action, image or dependency is pinned (SHA, digest or exact version)
- [ ] No new outbound network call, or it is to a service the operator configures
