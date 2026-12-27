# Releases

How a smpldoc release is made, what it contains, and how to check one before you run it.

The latest release is [`v0.2.1`](https://github.com/smpldoc/smpldoc-ce/releases/tag/v0.2.1), image digest `sha256:97ea75f5ccec57c61dc029bb251aee618a9968338b68e1ee76c21d6f75b6f231`.

## What a release is

A release is a version tag, such as `v0.1.1`, on a commit that is already on `main`. For each one,
GitHub Actions publishes:

- a container image at `ghcr.io/smpldoc/smpldoc-ce:<version>` for `linux/amd64` and `linux/arm64`,
- a Sigstore signature on that image, made by the release workflow itself (no stored key),
- build provenance and an SBOM attached to the image,
- release files: the image digest, a CycloneDX SBOM and a checksums file, each with its own signature,
- release notes taken from `CHANGELOG.md`, with the exact commands to check all of the above.

## How a release is made

The image is built once, and the bytes that were tested are the bytes that are released. `_manual:release`
has two steps, and a maintainer starts each one. The `candidate` step runs these jobs in order, and each one
waits for the one before:

1. **`test`** runs every check on the tagged commit, then builds the image for both platforms into a file,
   scans it and runs it end to end. This job cannot publish.
2. **`publish`** pushes that file as `<version>-candidate`, signs its digest, and prepares the release files
   and a draft release that only maintainers see.
3. **`check-published`** pulls the candidate back by digest with no sign-in, on `linux/amd64` and
   `linux/arm64`, checks its signature, scans it and runs every image test again.
4. **`ready`** prints the candidate's digest in the run's summary.

The `release` step runs one job, **`promote`**. It takes the digest from the draft's signed files, checks that
every job above passed for that version, gives the same digest the version tag and publishes the draft release.

A `-candidate` tag is not a release. Run an image only by a version, or its digest, from the
[releases page](https://github.com/smpldoc/smpldoc-ce/releases). After a release, the candidate tag and the
version tag name the same digest.

`scripts/release-image.sh` does both copies. It works out the digest from the image index itself, before and
after each copy, and stops on any difference. That digest covers both platforms, the SBOM and the build
provenance, and the signature belongs to the digest, so all of them stay valid when the version tag is added.

For maintainers:

- **Running it again.** "Re-run failed jobs" carries on with the same digest. A version has one candidate:
  "Re-run all jobs" builds a new image, and `publish` refuses to replace the first one with it.
- **A candidate that fails a check, or is not released,** never gets the version tag, and its release is never
  published. Delete the draft release, fix the cause on `main` and release the next patch.

## What is never published

- **Nothing from a pull request or a push to `main`.** Those build, test and scan the image, then
  throw it away. Only `.github/workflows/release.yml` (`_manual:release`) can publish.
- **No `latest` tag.** It would change under you. Use a version, or better, the digest.
- **No release from a branch.** The workflow stops if the tagged commit is not on `main`.
- **No release built with a cache or a stored secret.** The workflow uses the built-in GitHub token
  and a short-lived signing identity only, so there is no long-lived key to steal.
- **No image under a version tag before the `release` step.** Until then it is tagged `<version>-candidate`.
- **No changed release.** Version tags cannot be moved or deleted, and a published release cannot be
  edited.

## Check a release before you run it

1. Install [cosign](https://docs.sigstore.dev/cosign/system_config/installation/) 3 or later. Releases are
   signed by cosign 3, and cosign 2 reports "no signatures found" for them.
2. Copy the image digest from the release notes and check its signature:

   ```bash
   cosign verify ghcr.io/smpldoc/smpldoc-ce@sha256:<digest> \
     --certificate-identity-regexp '^https://github.com/smpldoc/smpldoc-ce/.github/workflows/release.yml@refs/tags/v' \
     --certificate-oidc-issuer https://token.actions.githubusercontent.com
   ```

3. Run the image by that digest, not by its tag. If the check fails, do not run it, and
   [report it](../SECURITY.md#reporting-a-vulnerability).

The SBOM and checksums file are checked the same way with `cosign verify-blob`. The release notes give
the full command.

## Versions

Each feature inside the image also has its own version, in `smpldoc/features.json`. `python -m smpldoc
status` and `/metrics` show them for a running container, so two images can be compared part by part.

- The third number is for fixes and additions, such as `0.2.1`. The second is for a larger step, such as `0.3.0`.
  The first is a major version. `CHANGELOG.md` says what each release adds, changes and fixes.
- Merged changes wait under `[Unreleased]` in `CHANGELOG.md`. Merging a pull request never starts a
  release.
- Security fixes are released the same day they are merged.
- Only the latest release gets fixes. See [SECURITY.md](../SECURITY.md#supported-versions).

## What protects the build

| Control | Where |
| --- | --- |
| Only maintainers can change `main`, and it cannot be deleted or force-pushed. Changes arrive as pull requests, and a release re-runs every check on the tagged commit before it publishes | Repository rules, `_manual:release` |
| Version tags cannot be moved or deleted; releases cannot be edited | Repository rules, immutable releases |
| Every action pinned to a full commit SHA, every base image to a digest | `scripts/check_repo.py` (CI) |
| No `pull_request_target`, read-only default permissions, no download piped to a shell | `scripts/check_repo.py` (CI) |
| No committed secret, personal address or private link | `scripts/check_repo.py` (CI), GitHub secret scanning |
| No stored secret: `_auto:deploy` reads none and pulls every image, by digest, from a registry that needs no login; `_manual:release` uses only the built-in token and a short-lived signing identity | `tests/test_ci_pins.py` |
| Code scanning (CodeQL) and OpenSSF Scorecard | GitHub code scanning, `scorecard.yml` |
| Image scanned for high and critical vulnerabilities on every pull request, and again on the tagged commit before publishing | `_auto:deploy`, `_manual:release` |
| The built image is run end to end (mail in, rules, portal sign-in, restart, clean logs) | `scripts/image_smoke.py` in `_auto:deploy` and `_manual:release` |
| The candidate is pulled back by digest with no sign-in, its signature checked, scanned, and run end to end on both `linux/amd64` and `linux/arm64` (Apple Silicon, Graviton). The release stays a draft until both pass | `check-published` in `_manual:release` |
| The image is built once, and the version tag goes only to the digest that passed, in a step a maintainer starts | `promote` in `_manual:release`, `scripts/tested-candidate.sh`, `scripts/release-image.sh` |
| Data from each of the last three releases upgrades, rolls back and reads the same | `scripts/upgrade_test.py` in `_auto:deploy` |
| The released image is scanned again every week, on both platforms, against new vulnerability data. A failed run is emailed by GitHub, and the fix is a patch release | `released-image` in `_auto:deploy` |
| The Kubernetes example is applied to a throwaway cluster that enforces the `restricted` Pod Security Standard | `kubernetes` in `_auto:deploy` |
| Dependency updates wait a week after publication, then arrive in small reviewed pull requests | `.github/dependabot.yml` |
| Release safety steps cannot be removed unnoticed | `tests/test_release_workflow.py` |

Why these rules exist: [decision 0002](decisions/0002-releases-from-reviewed-tags.md).
