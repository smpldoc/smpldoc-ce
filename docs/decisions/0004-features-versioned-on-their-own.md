# 0004: Each feature in the container has its own version

- Status: accepted
- Date: 2026-12-15

## Context

One image holds many features: mail in, reading, rules, webhooks, the portal and more. The image has
one version (decision 0001). On its own, that number cannot say which parts changed between two
releases, and small changes to different parts blur together in one diff. Reviewers need to see what
each change touches, and operators need to see what changed in the image they run.

n8n has the same problem with its nodes. It versions each node on its own, and a saved workflow keeps
the node version it was built with, so a new version never changes an old workflow
([n8n node versioning](https://docs.n8n.io/integrations/creating-nodes/build/reference/node-versioning/)).

## Options

- **a) A version per feature inside one image, checked by CI.** A registry names every feature, its
  version and its files. Every file of the app belongs to exactly one feature. A pull request that
  changes a feature's files must raise that feature's version.
- **b) Separate packages or images per feature**, released on their own, like n8n's community nodes.
  Clear borders, but more releases, more signing and more for operators to match up.
- **c) One version and changelog sections only.** Nothing to check, and nothing stops the blur.

## Decision

**a.** `smpldoc/features.json` is the registry. Ids match `docs/FEATURES.md`.

- A version is MAJOR.MINOR.PATCH. A fix raises PATCH, new behaviour raises MINOR, and a change an older
  version cannot handle raises MAJOR: stored data it cannot read, a setting removed or renamed, or a changed
  shape of what is sent out. Editing the registry itself, to raise versions, needs no version of its own.
- `scripts/check_features.py` checks that every file under `smpldoc/` and `deploy/`, the `Dockerfile` and
  `compose.yaml` has exactly one owner. On every pull request it checks that each changed feature has a
  higher version, and lists the changed features in the run summary. Dependency updates only get a
  report, because a bot cannot edit the registry. The maintainer raises the version when merging.
- `python -m smpldoc status` and `/metrics` (`smpldoc_feature_info`) show each feature's version in the
  running image.
- A pull request should change one feature where it can. When it changes several, the run summary shows
  which, so a reviewer can ask for a split.
- Data a feature writes or sends says which format it is in. The bundle has `format`, and a webhook body
  has `"smpldoc": 1`. A new major version keeps reading the old format, as n8n keeps old node versions.

## Consequences

- Not the same as the **feature level** ([decision 0006](0006-upgrades-by-safe-restart.md)). Feature versions
  describe the code in an image. The feature level is a property of a data folder: the newest shape of
  stored data the operator allows, raised by hand so rollback stays safe.
- A change to shared files (the runner, the store) raises those features too. That is deliberate: a
  change to the core shows as one.
- The image version still follows decision 0001. Feature versions say what changed inside it.

## Revisit when

- An integration needs its own release cadence. Then option b fits that integration.
