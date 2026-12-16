# 0007: An optional, read-only Docker Hub login in the test workflow only

- Status: accepted
- Date: 2026-12-16

## Context

`_auto:deploy` builds the image on every pull request and push to main. The build starts by pulling
the Python base image from Docker Hub, pinned by digest. Docker Hub sometimes refuses anonymous pulls
from GitHub's shared runner addresses ("too many failed login attempts for username or IP address",
then "incorrect username or password"), even though this workflow never logs in. On 2026-12-16 this
failed every container build for more than an hour. Nothing else in the repository had changed.

## Options

- **a. Wait.** Costs nothing; blocks merging for as long as Docker Hub refuses.
- **b. Pull the same digest through a registry mirror.** No secret, but a second registry the build
  depends on.
- **c. Log in to Docker Hub with a read-only token.** Pulls are made as the project's account, not as a
  shared address.

## Decision

c, limited:

- Only `_auto:deploy` logs in. `_manual:release` keeps decision 0002: no stored secret. If Docker Hub
  refuses a release build, run the release again later.
- The secrets are optional. Without them the workflow pulls anonymously, as before, so forks and
  Dependabot pull requests (which never get the secrets) still run.
- The token is a Docker Hub personal access token with the **Public Repo Read-only** permission. It can
  pull public images and nothing else: it cannot push, delete or read private repositories.
- The token goes in through `--password-stdin` and appears in no command line or log.

## Consequences

- Repository secrets `DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN`. Anyone who can push a branch here
  could read the token in a workflow run. Being read-only, it gives no more than an anonymous pull.
- Revisit if the token is unwanted: delete both secrets and the workflow falls back to anonymous pulls,
  or switch to option b.
