# Upgrades

How to move a running smpldoc-ce to a new release, how to go back, and what is being built to make
both safer. The design choice is [decision 0006](decisions/0006-upgrades-by-safe-restart.md): every
upgrade is a short, checked restart, and code is never patched while it runs.

**How finished this is:** the steps under "Upgrade" and "Roll back" work today, with commands that
exist in 0.1.2. The canary and `report` are in 0.1.3 and later.

## Why a restart loses nothing

- **Mail waits at its source.** The relay keeps mail it has not handed out for 3 days, and the
  container confirms a message only after it is recorded in the journal. While the container is
  stopped, new mail queues at the relay (or in your inbox bucket), not in the container.
- **Half-done jobs carry on.** A job that was mid-step when the container stopped resumes when it
  starts again ([DURABILITY.md](DURABILITY.md)).
- **The database is a cache.** The SQLite view is rebuilt from the journal, so a new version never
  has to migrate it.
- **One writer at a time.** A second container on the same data folder refuses to start, so the old
  and new versions never write at once.

The container never updates itself. You choose when to upgrade, and which signed release to run.

## Before you start

1. Read the release notes on the [releases page](https://github.com/smpldoc/smpldoc-ce/releases). If
   they ask you to raise the feature level, do that later, not as part of the switch (see "Feature level").
2. Take a backup the way you normally do ([SELF_HOST.md](SELF_HOST.md), "Keep it running"). With
   bucket storage, keep bucket versioning on.

## Upgrade: Docker Compose on one machine

Run these from the folder that holds `compose.yaml`.

1. **Save the digest you run now**, so going back never depends on memory:

   ```bash
   printf 'SMPLDOC_IMAGE_PREVIOUS=%s\n' "$(sed -n 's/^ *image: //p' compose.yaml)" >> .env
   ```

   Compose ignores this setting. It is a note for you, kept next to the relay address.

2. **Check the new image's signature** with the digest from the release notes, exactly as in
   [SELF_HOST.md](SELF_HOST.md) step 2:

   ```bash
   cosign verify ghcr.io/smpldoc/smpldoc-ce@sha256:<new digest> \
     --certificate-identity-regexp '^https://github.com/smpldoc/smpldoc-ce/.github/workflows/release.yml@refs/tags/v' \
     --certificate-oidc-issuer https://token.actions.githubusercontent.com
   ```

   If it fails, stop. Do not run the image, and [report it](../SECURITY.md#reporting-a-vulnerability).

3. **Put the new image in `compose.yaml`** (the `image:` line, version and digest), then pull it. On
   Kubernetes, put the digest in `deploy/kubernetes/kustomization.yaml` instead ([DEPLOY_KUBERNETES.md](DEPLOY_KUBERNETES.md)):

   ```bash
   docker compose pull
   ```

4. **Check it against your data before switching.** This runs the new image beside the old
   container. It takes no lock and changes nothing:

   ```bash
   docker compose run --rm smpldoc preflight
   ```

   It prints one JSON report with a result for each check, and `next` says what to do:

   | Check | What it does with the new image |
   |---|---|
   | `settings` | Fails on a setting the new version does not know |
   | `journal` | Reads every event and checks the hash chain |
   | `feature_level` | Fails if your data was written by a newer version (`SD-STORE-105`) |
   | `rebuild` | Rebuilds the database from the journal in memory and compares it with yours |
   | `bundles` | Validates the newest 200 stored bundles |
   | `reader` | Warns if the PDF and image programs are missing |
   | `rules` | Fails on a routing rule the new version would refuse |

   It exits `1` if any check fails. Then put the old `image:` line back and stop: nothing has
   changed. A warning does not stop an upgrade; read it first. Versions up to 0.1.1 have no
   `preflight`: there, run `check-config` and `journal-verify` instead.

5. **Switch.** The old container finishes its current batch, stops, and the new one starts on the same
   data. The example compose files give it 60 seconds (`stop_grace_period`) to finish a long reading
   step.

   ```bash
   docker compose up -d
   ```

6. **Check it.** Within a few minutes:

   ```bash
   docker compose run --rm smpldoc status
   curl -fsS http://127.0.0.1:8080/readyz
   docker compose logs --since 15m smpldoc
   ```

   `status` shows the new version and `"running": true`. `/readyz` answers `200` once a collection has
   worked. In the logs, `relay_waiting` is normal; `relay_error` or `cycle_error` that keep repeating
   are not. From 0.1.2, every warning and error carries a code: look it up in
   [ERRORS.md](ERRORS.md), and filter by lane to see whether the engine or the portal is at fault
   ([LOGGING.md](LOGGING.md)). Send yourself a test document and watch it arrive.

   From 0.1.3, `status` also has an `upgrade` block: the container watches the first
   jobs after the switch for you (see [After the switch](#after-the-switch)).

## Upgrade: AWS, one machine built from the repository

[DEPLOY_AWS.md](DEPLOY_AWS.md) builds the image on the instance. Check out the release tag, then run
the same checks and switch:

```bash
git fetch --tags && git checkout v<new version>
docker compose -f deploy/aws/compose.yaml build
docker compose -f deploy/aws/compose.yaml run --rm smpldoc preflight
docker compose -f deploy/aws/compose.yaml up -d
```

Note the tag you came from (`git describe --tags`) before you check out the new one.

## After the switch

From 0.1.3, the container watches the first jobs after every version switch, so a
problem that only shows on your mail is caught early. It compares them with the jobs before the switch:

```mermaid
flowchart LR
  B[The 100 jobs<br>before the switch] --> C{Since the switch:<br>3 or more bad, and<br>double the share before,<br>and 10 points more?}
  A[The first 20 jobs,<br>or 24 hours,<br>after the switch] --> C
  C -->|yes| R[rollback recommended:<br>SD-UPG-101]
  C -->|no, window full| P[passed]
  C -->|no, still filling| W[watching]
```

- A job is **bad** if it failed, or if it is still waiting to be read 30 minutes after it arrived.
- The container notes the switch in `upgrade.json` in the data folder: the version, the one before it
  and since when. It is a local file, not an event in the journal, so older versions ignore it and going
  back stays safe. Data from 0.1.2 or older counts as a switch from "an earlier version".
  With bucket storage the note is on the container's own disk, so a new container on the same
  bucket also watches its first jobs. That is harmless: it only recommends.
- Where you see it: `status` (the `upgrade` block, with counts), `/health` (the part `lifecycle.upgrade`),
  the status line admins see in the portal, and a `SD-UPG-101` warning in the log, repeated each hour
  for a week after the switch ([ERRORS.md](ERRORS.md#sd-upg-101)).
- It only recommends. It never rolls back on its own: the container never changes its own image.
- What it does not see: values read wrongly while jobs still succeed. Look at a few jobs yourself.
  And after going back to 0.1.2 or older and up again, the first verdict stays, because those versions
  do not note the switch.

## Roll back

Go back as soon as the new version misbehaves, or when the canary recommends it.

1. Put the value of `SMPLDOC_IMAGE_PREVIOUS` from `.env` back on the `image:` line of `compose.yaml`
   (on AWS: `git checkout` the tag you came from, then `build`).
2. `docker compose up -d`.
3. Run `status` and check `/readyz` as in step 6.

Rolling back keeps every job and event: the journal is append-only, and the older version rebuilds
its own view from it. Until you raise the feature level (below), a new version writes only what the
version before it reads, so going back is always safe.

If you have raised it, an older version stops at start with `SD-STORE-105` instead of misreading
your data. Restore the backup you took before raising, or start the newer version again. Mail
collected since then is not lost: it is in the journal, and the relay hands out again anything that
was never confirmed.

## Report a problem

From 0.1.3, `report` writes one support file to attach to a bug report:

```bash
docker compose run --rm smpldoc report > smpldoc-report.json
docker compose logs --since 24h --no-log-prefix smpldoc | docker compose run --rm -T smpldoc report --logs - > smpldoc-report.json
```

It holds the versions of the container and its features, which settings are set (values only for
choices and numbers, like `SMPLDOC_STORAGE` or `SMPLDOC_BATCH`), counts of companies, jobs and steps,
the preflight results, the canary's verdict and, with `--logs`, the last 500 log lines with only their
safe fields (time, level, lane, part, event, code, error name, counts). It is built from that list, so
nothing from mail, no company or person, no address or host, and no token or password is in it. It
reads only, like `preflight`. Read it before you attach it: it is plain JSON.

## Feature level

Every journal event records the version of its shape, and every data folder has a **feature level**.
A release that changes what it writes adds the new shape at a higher level, and keeps writing the
old shape until you raise the level yourself. So you choose the moment after which you can no longer
go back.

```bash
docker compose run --rm smpldoc feature-level
docker compose run --rm smpldoc feature-level raise
```

The first shows the data folder's level and the highest this version reads. `status` shows both as
`feature_level`. The second raises the level to the highest this version reads, as one event in the
journal. It is never lowered.

When to raise it: only when the release notes say a release needs a higher level for something you
want, after the new version has run well for a while, and after a fresh backup. Until then, leave it.

Level 2 adds plugins ([PLUGINS.md](PLUGINS.md)): `plugin-add` and `plugin-import` refuse until the data
folder is at level 2. Raise it only if you want plugins, and after a backup: from then on, versions
before plugins stop at start on that data folder (`SD-STORE-105`), and going back to one needs that
backup. A data folder you never raise stays at level 1, as before. Versions 0.1.1 and older do
not know about feature levels, so once a later release raises yours, do not roll back to them. They
also do not know webhooks: going back to 0.1.1 needs the backup you took before upgrading if you
added a webhook ([INTEGRATIONS.md](INTEGRATIONS.md)) since.

## How upgrades are tested

Every pull request runs the upgrade test (`scripts/upgrade_test.py`) in `_auto:deploy`. For each of the
last three releases (today 0.1.2, 0.1.3 and 0.1.4), on this machine only, with a stand-in relay and mail server:

```mermaid
flowchart LR
  M[Release makes data:<br>ready, held, closed,<br>forwarded jobs] --> U[New code:<br>preflight, journal-verify,<br>collects and forwards]
  U --> R[Roll back:<br>release collects again]
  R --> A[New code:<br>preflight again]
  U -. old jobs unchanged .-> M
  R -. old jobs read exactly as before .-> M
```

1. **Make data** with the release: two companies, rules, a forward target, and jobs that end ready,
   held, closed and forwarded.
2. **Upgrade.** The new code passes `preflight` and `journal-verify`, reads every job with the same
   status, collects one more message and forwards it, and changes no old job.
3. **Roll back.** The release checks the journal, collects again, and reads every old job exactly as it
   did before the upgrade, plus the job the new code made.
4. **Upgrade again.** The new code's `preflight` passes once more.

Any difference fails the check, so a change that breaks an upgrade or a rollback cannot be merged. The
test does what this guide says is safe: it adds no webhook and does not raise the feature level. Run it
from a clone with `python scripts/upgrade_test.py` (`--tags N` for more or fewer releases).

## What is being built

These make the same upgrade safer and more visible. Each is one pull request with tests first, in
this order ([ROADMAP.md](ROADMAP.md)).

| Part | What it does | Status |
|---|---|---|
| Log lanes and error codes | Every log line says `engine`, `ui` or `lifecycle`, which part, and a stable error code with a page saying what to do ([LOGGING.md](LOGGING.md), [ERRORS.md](ERRORS.md)) | Built, in 0.1.2 |
| Health per part, `/health` | Reports each part (mail in, reading, rules, sending, storage, portal) as ok, degraded or down, pauses forwarding after repeated failures, and starts the portal again if it stops ([MONITORING.md](MONITORING.md)) | Built, in 0.1.2 |
| Event versions and a feature level | A new version keeps writing what the previous one reads until you raise the feature level, so rollback is always safe until then (see [Feature level](UPGRADES.md#feature-level), [ERRORS.md](ERRORS.md)) | Built, in 0.1.2 |
| `preflight` command | One read-only check on your data before switching: journal, a rebuild compared with the live view, bundles, settings, reader programs, rules (step 4 above, [CONFIG.md](CONFIG.md)) | Built, in 0.1.2 |
| Upgrade test on every pull request | Upgrades data written by the last three releases, then rolls each back, and blocks the merge if anything changed ([How upgrades are tested](#how-upgrades-are-tested), [RELEASES.md](RELEASES.md)) | Built |
| `report` and a canary | A redacted support file for a bug report, and a check on the first jobs after a switch that recommends a rollback ([After the switch](#after-the-switch), [Report a problem](#report-a-problem), [ERRORS.md](ERRORS.md)) | Built, in 0.1.3 |

Not planned: patching code while it runs, tools that pull and restart a container on their own, and a
second container standing by. The decision record says why.
