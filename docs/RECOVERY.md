# Backup, recovery and moving

How to keep a copy of your data, get smpldoc-ce running again after something breaks, and move it to
another machine or another cloud. Why this works is in [ARCHITECTURE.md](ARCHITECTURE.md#the-journal);
what the container fixes on its own is in [OPERATIONS.md](OPERATIONS.md#self-healing). The image test
runs both moves end to end on every change (`scripts/image_smoke.py`, stages `move` and `bucket`).

## The idea in one paragraph

The container is a worker. Everything that matters is in your **storage**: the journal (every change,
in order), the original documents and the bundles. The database inside the container is only a fast
copy of the journal, and `restore` rebuilds it at any time. So recovering is nearly always the same
three moves: **get the storage back, run `restore`, link and start.**

## What to keep, and what you can make again

| Thing | Where it lives | If you lose it |
|---|---|---|
| Journal, originals, bundles | Your storage: the data volume (`journal/`, `blobs/`, `bundles/`), or the bucket under `SMPLDOC_STORAGE_PREFIX` (`journal/`, `blob/`, `bundles/`) | **This is your data. Keep a copy.** |
| Database (`smpldoc.db`) | The data folder | Nothing lost: `restore` rebuilds it from the journal |
| Portal sign-ins (`accounts.db`) | The data folder, also with bucket storage | Run `setup` again for a new first admin, then add the others |
| Relay key (`relay_token`) | The data folder | Run `link` again |
| Mail server password, webhook secret | Your secret files or settings (`SMPLDOC_SMTP_PASSWORD_FILE`, `SMPLDOC_HOOK_SECRET_FILE`) | Put them in the new place's settings again |
| Settings | `.env` and `compose.yaml` (or your platform's task settings) | Keep a copy with your backup. Never keep the secrets in it |
| `strikes.json`, `upgrade.json`, `relay-pace.json` | The data folder | Nothing important: work counts start again, and the relay's pace is seen again |

Mail that has not been collected yet is not in any of these. It waits at the relay (or in your inbox
bucket with SES), so a container that is down for a while loses no mail. The hosted relay shows how
long it keeps mail at [smpldoc.com/start](https://smpldoc.com/start/).

## Back up

### Folder storage (the default)

Stop the container for a moment so the copy is consistent, stream the data folder out as one file, and
start it again. Mail waits at the relay meanwhile. From the folder that holds `compose.yaml`:

```bash
docker compose stop smpldoc
docker compose run --rm -T --entrypoint tar smpldoc czf - -C /data . > smpldoc-data-$(date +%F).tgz
docker compose start smpldoc
```

The archive runs `tar` inside the smpldoc image itself, as the container's user, so you need no other
tool and no special rights on the folder. Keep the file **off the machine** (another disk, another cloud's
storage), and keep a copy of `.env` and `compose.yaml` beside it. The archive holds the relay key and
the portal sign-ins: store it like a password.

Jobs read after your last backup are not in it, and their mail has already left the relay. If you cannot
lose a day of jobs, use bucket storage instead.

### Bucket storage

With `SMPLDOC_STORAGE=s3` every change is in the bucket the moment it happens, so there is nothing to
run. Two settings make the bucket itself safe:

1. **Turn on versioning** on the bucket where the provider has it (AWS S3, MinIO), so a file overwritten or
   deleted by mistake can be brought back. Cloudflare R2 keeps no old versions, so on R2 the
   second copy below is what brings a deleted file back.
2. **Keep a second copy somewhere else** if one cloud going away would hurt: the provider's own
   replication to another region, or a scheduled copy to another provider, for example
   `rclone copy old:my-bucket/smpldoc new:my-copy/smpldoc`. Copy byte for byte with the same names.

The data folder then holds only `accounts.db` and `relay_token`, and both can be made again.

## Recover: what happened, what to do

| What happened | What you see | What to do |
|---|---|---|
| The process crashed or hung | The container restarts by itself (`SD-RUN-104` for a hang) | Nothing, if `restart: unless-stopped` is set. Check `status` and the log ([ERRORS.md](ERRORS.md)) |
| A new release misbehaves | `SD-UPG-101`, or jobs fail after an upgrade | Roll back: [UPGRADES.md](UPGRADES.md#roll-back) |
| The database file is damaged or deleted | `SD-STORE-` errors, or the portal shows nothing | `docker compose stop smpldoc`, `docker compose run --rm smpldoc restore`, `docker compose start smpldoc` |
| `journal-verify` reports a broken event | `journal broken at event N` | Stop. Do not run the container on it. Restore the last backup (folder) or the bucket's earlier versions of the named file, then [report it](../SECURITY.md#reporting-a-vulnerability) |
| Locked out of the portal | Nobody can sign in | `docker compose run --rm smpldoc user-reset EMAIL` prints a new code |
| The machine is gone, folder storage | Nothing answers | [Move to another machine](#move-to-another-machine) using your last backup |
| The machine is gone, bucket storage | Nothing answers | [Move to another machine](#move-to-another-machine): a new container on the same bucket |
| The whole cloud is down | The bucket cannot be reached either | [Move to another cloud](#move-to-another-cloud) from your second copy |
| The disk is full, or the storage bucket refuses or does not answer | `/health` shows `engine.storage` `down` (`SD-STORE-106`) | Free space, or fix the bucket or its permissions. Mail waits at its source meanwhile, and work carries on by itself ([OPERATIONS.md](OPERATIONS.md#storage-that-stops-taking-writes)) |
| The relay is down | `relay_error` in the log, mail stops | Wait. Senders' mail servers keep trying for days, and the container collects when the relay is back. Jobs already in it carry on |

## Move to another machine

The same kind of storage on both sides. Works for a planned move and for a machine that is gone.

1. **On the new machine**, put `compose.yaml` and `.env` from your backup in a folder. Check the image as
   in [SELF_HOST.md](SELF_HOST.md) step 2, and `docker compose pull`.
2. **Bring the data across.**
   - Folder storage: load the archive into the new, empty volume (it must be empty: the journal's files
     are read-only once written):

     ```bash
     docker compose run --rm -T --entrypoint tar smpldoc xzf - -C /data < smpldoc-data-2026-12-16.tgz
     ```

   - Bucket storage: nothing to copy. Use the same `SMPLDOC_STORAGE_*` settings and give the new machine
     access to the bucket (its role, or keys for an S3-compatible server).
3. **Rebuild and check:**

   ```bash
   docker compose run --rm smpldoc restore
   docker compose run --rm smpldoc journal-verify
   ```

4. **Link.** With folder storage the archive carries the relay key, so you can skip this if the old
   machine is gone for good. If the old machine might come back, or with bucket storage, run
   `docker compose run --rm smpldoc link` and type the code at the relay's page. Linking cuts the old
   container off, so two machines never collect the same mail.
5. **Sign-ins.** Folder storage brings them across. With bucket storage run
   `docker compose run --rm smpldoc setup` for a new first admin.
6. **Secrets.** Put the mail server password and the webhook secret in the new machine's settings.
7. **Start and check:** `docker compose up -d`, then `docker compose run --rm smpldoc status`, and send
   yourself a test document.

Never run two containers on the same storage. On a folder the second one refuses to start; in a bucket
its writes fail rather than overwrite, but stop the old one anyway.

## Move to another cloud

For example from AWS to Cloudflare R2, or back, because a provider is down or too dear. You need a copy
of the bucket's contents under the prefix (`journal/`, `blob/`, `bundles/`), from the old bucket or from
your second copy.

1. **Make a bucket** at the new provider, with versioning on where it has it (not R2). It must support create-only writes
   (`If-None-Match: *`): AWS S3, Cloudflare R2 and MinIO do.
2. **Copy the contents in, byte for byte, with the same names**, under the prefix you will set:

   ```bash
   rclone copy old:my-bucket/smpldoc new:my-bucket/smpldoc --checksum      # old bucket still reachable
   rclone copy ./smpldoc-copy new:my-bucket/smpldoc --checksum             # from a downloaded copy
   ```

   Any tool that copies objects unchanged works. Do not open and save the journal files: each one's
   hash covers its exact bytes.
3. **Run the container on the new cloud** (any machine with Docker, or the platform you use), with:

   ```bash
   SMPLDOC_STORAGE=s3
   SMPLDOC_STORAGE_BUCKET=my-bucket
   SMPLDOC_STORAGE_REGION=auto                                   # R2. On AWS, the bucket's region
   SMPLDOC_STORAGE_PREFIX=smpldoc/
   SMPLDOC_STORAGE_ENDPOINT=https://<account id>.r2.cloudflarestorage.com   # leave out for AWS
   ```

   and credentials for the bucket: a role on AWS, or `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`
   for an S3-compatible server, from a secret store ([CONFIG.md](CONFIG.md)).
4. Then steps 3 to 7 of [Move to another machine](#move-to-another-machine): `restore`,
   `journal-verify`, `link`, `setup`, secrets, start.

**Mail in.** With the relay, linking is all it takes: mail follows the container wherever it runs. With
SES mail on AWS ([DEPLOY_AWS.md](DEPLOY_AWS.md)), mail reaches the inbox bucket only while AWS is up.
Off AWS, link the container to a relay instead, or point your domain's MX record at another mail service
that writes to a bucket.

**When the old cloud comes back**, stop the old container. Linking already cut it off from the relay, but
it could still write to its own bucket, and that copy is out of date.

## Between folder storage and a bucket

`storage-copy` moves your data from the data volume into a bucket, or back. Use it to start on one
machine and move to a bucket later, or to bring your data out of a cloud you are leaving.

1. Make the bucket (versioning on where the provider has it, not R2) and add its settings to `.env`, but leave `SMPLDOC_STORAGE` as it is:
   `SMPLDOC_STORAGE_BUCKET`, `SMPLDOC_STORAGE_REGION`, `SMPLDOC_STORAGE_ENDPOINT` outside AWS, and the
   bucket's credentials ([CONFIG.md](CONFIG.md)).
2. Stop the container and copy:

   ```bash
   docker compose stop smpldoc
   docker compose run --rm smpldoc storage-copy --to s3        # or --to folder, to come back out
   ```

   It checks the journal first, copies the documents and bundles, then the journal event by event, and
   checks the copy. It refuses if the container is running, if the target already has a journal, or if
   the journal is broken, and it never changes the side it copies from.
3. Set `SMPLDOC_STORAGE=s3` (or `folder`), then:

   ```bash
   docker compose run --rm smpldoc restore
   docker compose up -d
   ```

Sign-ins and the relay key stay in the data folder either way, so on the same machine nothing else
changes. Keep the old copy until the container has run well for a while. Each side keeps its own layout:
documents sit in `blobs/<company>/<first two letters>/<hash>` on a folder and in `blob/<company>/<hash>` in
a bucket, which is why this needs a command rather than a plain file copy.
