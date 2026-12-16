# Releases

How a smpldoc release is made, what it contains, and how to check one before you run it.

**Status:** the latest release is [`v0.1.3`](https://github.com/smpldoc/smpldoc-ce/releases/tag/v0.1.3), image digest `sha256:b57f410165e9e00681322e44ba6b272df751e591d902e739ca4ab04367074700`.

## What a release is

A release is a version tag, such as `v0.1.1`, on a commit that is already on `main`. For each one,
GitHub Actions publishes:

- a container image at `ghcr.io/smpldoc/smpldoc-ce:<version>` for `linux/amd64` and `linux/arm64`,
- a Sigstore signature on that image, made by the release workflow itself (no stored key),
- build provenance and an SBOM attached to the image,
- release files: the image digest, a CycloneDX SBOM and a checksums file, each with its own signature,
- release notes taken from `CHANGELOG.md`, with the exact commands to check all of the above.

## What is never published

- **Nothing from a pull request or a push to `main`.** Those build, test and scan the image, then
  throw it away. Only `.github/workflows/release.yml` (`_manual:release`) can publish.
- **No `latest` tag.** It would change under you. Use a version, or better, the digest.
- **No release from a branch.** The workflow stops if the tagged commit is not on `main`.
- **No release built with a cache or a stored secret.** The workflow uses the built-in GitHub token
  and a short-lived signing identity only, so there is no long-lived key to steal.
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
status` and `/metrics` show them for a running container, so two images can be compared part by part
([decision 0004](decisions/0004-features-versioned-on-their-own.md)).

- Every release is a patch by default: `0.1.1`, `0.1.2` and so on. A minor or major version is a
  deliberate choice and the release notes say why
  ([decision 0001](decisions/0001-patch-releases-by-default.md)).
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
| The only stored secret is an optional, read-only Docker Hub token that `_auto:deploy` uses to pull the base image; `_manual:release` uses none ([decision 0007](decisions/0007-optional-docker-hub-login-in-ci.md)) | `tests/test_ci_docker_login.py` |
| Code scanning (CodeQL) and OpenSSF Scorecard | GitHub code scanning, `scorecard.yml` |
| Image scanned for high and critical vulnerabilities on every pull request, and again on the tagged commit before publishing | `_auto:deploy`, `_manual:release` |
| The built image is run end to end (mail in, rules, portal sign-in, restart, clean logs) | `scripts/image_smoke.py` in `_auto:deploy` and `_manual:release` |
| The published image is pulled back by digest with no sign-in, its signature checked, and run end to end on both `linux/amd64` and `linux/arm64` (Apple Silicon, Graviton). The release stays a draft until both pass | `check-published` in `_manual:release` |
| Data from each of the last three releases upgrades, rolls back and reads the same | `scripts/upgrade_test.py` in `_auto:deploy` |
| The released image is scanned again every week, on both platforms, against new vulnerability data. A failed run is emailed by GitHub, and the fix is a patch release | `released-image` in `_auto:deploy` |
| The Kubernetes example is applied to a throwaway cluster that enforces the `restricted` Pod Security Standard | `kubernetes` in `_auto:deploy` |
| Dependency updates wait a week after publication, then arrive in small reviewed pull requests | `.github/dependabot.yml` |
| Release safety steps cannot be removed unnoticed | `tests/test_release_workflow.py` |

Why these rules exist: [decision 0002](decisions/0002-releases-from-reviewed-tags.md).
