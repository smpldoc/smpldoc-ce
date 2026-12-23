# 0002: Releases come only from reviewed tags

- Status: accepted
- Date: 2026-12-06

## Context

smpldoc reads other people's mail and documents, so a tampered image would be a serious problem.
Recent attacks on open-source projects followed a few repeated paths:

- an action's version tag was moved to malicious code, and every workflow using that tag ran it;
- a workflow that ran pull request code with the repository's secrets let an outsider publish a release;
- a poisoned build cache carried an attacker's code into a release build;
- a stolen long-lived publishing token was used to push a release nobody reviewed;
- a newly published version of a popular package was malicious for a few hours before it was pulled;
- a release file did not match the source it claimed to come from.

## Options

- a) Publish an image on every push to `main`, tagged `latest`.
- b) Publish only from a version tag, with no further checks on the tag.
- c) Publish only from a version tag on a commit already on `main`, with the protections below.

## Decision

c. Specifically:

- Only `_manual:release` publishes. It runs on a `v*.*.*` tag, or by hand on `main`, which makes the tag.
- The tagged commit must already be on `main`, which only maintainers can change, and the release
  runs every check on that commit again before it publishes.
- Version tags cannot be moved or deleted, and published releases cannot be edited.
- No `latest` tag. Users pin a version or a digest.
- The release job uses no build cache and no stored secret: the built-in token for the registry, and a
  short-lived Sigstore identity for signing.
- The image, the SBOM and the checksums are signed, and the workflow verifies each signature the way a
  user would before it creates the release.
- The image is built once and tested before it is pushed. It carries a `-candidate` tag until every check
  passes on it and a person approves its digest; only then does that digest get the version tag.
- Every action is pinned to a commit SHA and every base image to a digest, and CI fails otherwise.
- No workflow uses `pull_request_target`.
- Routine dependency updates wait seven days after a version is published. Security updates do not wait.

## Consequences

- A release takes two manual steps, starting it and approving its digest, and nothing reaches users by accident.
- A user can check where an image came from with one command.
- `tests/test_release_workflow.py` fails if any of these steps is removed from the workflow.
