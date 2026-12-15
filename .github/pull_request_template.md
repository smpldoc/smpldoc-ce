## What this changes

<!-- A short description of the change and why it's needed. Link any related issue. -->

## Checklist

- [ ] Tests pass: `python -B -m unittest discover -s scripts`
- [ ] `python scripts/check_repo.py` passes
- [ ] Added or updated tests for behavior changes
- [ ] Each feature whose files changed has a higher version in `smpldoc/features.json` (`python scripts/check_features.py --base origin/main`)
- [ ] No secrets, keys, personal data or personal notes in the diff or the commit messages
- [ ] Any new action, image or dependency is pinned (SHA, digest or exact version)
- [ ] No new outbound network call, or it is to a service the operator configures
