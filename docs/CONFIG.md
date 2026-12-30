# Configuration

Environment variables only. An unknown `SMPLDOC_*` name is an error, so a typo cannot leave a safe
default in place. Run `python -m smpldoc check-config` to validate without starting.

| Setting | Default | Meaning |
|---|---|---|
| `SMPLDOC_MAIL_SOURCE` | inferred | `relay` or `s3`. Required only when both sets of settings are present |
| `SMPLDOC_RELAY_URL` | none, required for `relay` | The relay to pull mail from. `https` only (plain `http` on loopback for tests) |
| `SMPLDOC_RELAY_TOKEN_FILE` | none | File holding the relay token. Preferred. Use a Docker or Kubernetes secret |
| `SMPLDOC_RELAY_TOKEN` | none | The token itself. Set this or the `_FILE` form, not both. With neither, the token `link` saved in `<data dir>/relay_token` is used |
| `SMPLDOC_RELAY_HEALTH` | none | Retired: it does nothing. A container with it still starts, and says so in the log (`setting.retired`). Remove it |
| `SMPLDOC_S3_BUCKET` | none, required for `s3` | The bucket SES writes mail to |
| `SMPLDOC_S3_REGION` | none, required for `s3` | The bucket's region, for example `eu-west-1` |
| `SMPLDOC_S3_PREFIX` | `inbox/` | Folder SES writes to. Mail lives at `<prefix><mailbox>/<id>` |
| `SMPLDOC_S3_ENDPOINT` | AWS | An S3-compatible server instead of AWS. `https` only (plain `http` on loopback) |
| `SMPLDOC_S3_AUTHSERV_ID` | `amazonses.com` | Only an `Authentication-Results` header naming this server is trusted |
| `SMPLDOC_MAIL_DOMAIN` | `mail.invalid` | Domain used to turn a mailbox folder into an address |
| `SMPLDOC_MAX_MESSAGE_BYTES` | `25000000` | Larger messages are not fetched: they show as a failed job, `TooLarge` (relay), or are quarantined (S3). [OPERATIONS.md](OPERATIONS.md#something-too-large) |
| `SMPLDOC_HANG_SECONDS` | `1800` | The watchdog ends the process when the busy engine makes no progress for this long, so the restart policy starts it again. `0`: off; otherwise 300 to 86400. [OPERATIONS.md](OPERATIONS.md#working-but-hung) |
| `SMPLDOC_STALL_MINUTES` | `60` | Forwards and webhook calls queued with nothing done for this long are reported (`SD-RUN-105`), 5 to 10080 |
| `SMPLDOC_SMTP_HOST` | none | An SMTP server, to turn forwarding on. Needs `SMPLDOC_MAIL_FROM` |
| `SMPLDOC_SMTP_PORT` | `587` | Its port (`465` for `ssl`) |
| `SMPLDOC_SMTP_SECURITY` | `starttls` | `starttls` or `ssl`. `none` is allowed only for a server on this machine |
| `SMPLDOC_SMTP_USER` | none | Login name, if the server needs one. Needs a password |
| `SMPLDOC_SMTP_PASSWORD_FILE` | none | File holding the SMTP password. Preferred. Or `SMPLDOC_SMTP_PASSWORD`, not both |
| `SMPLDOC_MAIL_FROM` | none | The address forwards are sent from. It must be allowed by your SMTP service |
| `SMPLDOC_MAX_FORWARD_BYTES` | `10000000` | The most attachment bytes one forward may carry |
| `SMPLDOC_DATA_DIR` | `/data` | The SQLite view and the lock files, plus the journal, documents (`blobs/`) and bundles (`bundles/`) when storage is `folder`. Created with mode 700 |
| `SMPLDOC_STORAGE` | `folder` | Where the journal, documents and bundles live: `folder` (the data folder) or `s3`. With `s3` the container is only a worker: a new one on the same bucket runs `restore` and carries on ([ARCHITECTURE.md](ARCHITECTURE.md#the-journal)) |
| `SMPLDOC_STORAGE_BUCKET` | none, required for `s3` | The bucket. Turn on versioning where the provider has it (Cloudflare R2 has none: keep a second copy, [RECOVERY.md](RECOVERY.md)). Can be the mail bucket, under a different prefix |
| `SMPLDOC_STORAGE_REGION` | none, required for `s3` | The bucket's region. For Cloudflare R2, `auto` (with `SMPLDOC_STORAGE_ENDPOINT`) |
| `SMPLDOC_STORAGE_PREFIX` | `smpldoc/` | Folder in the bucket: `journal/`, `blob/` and `bundles/` live under it |
| `SMPLDOC_STORAGE_ENDPOINT` | AWS | An S3-compatible server instead of AWS (Cloudflare R2, MinIO). `https` only (plain `http` on loopback). It must support create-only writes (`If-None-Match: *`) |
| `SMPLDOC_READER` | `local` | `local`: read PDFs, TIFF, JPEG and PNG on this machine with the image's Poppler and Tesseract. `off`: store them unread. The `started` log line names the programs and their versions, or says `missing` |
| `SMPLDOC_READER_LANGUAGES` | `eng` | Tesseract languages, joined by `+` (`eng+deu`). The image has English only: other languages need their `tesseract-ocr-*` package in your own image |
| `SMPLDOC_READER_MAX_PAGES` | `100` | Files with more pages (1 to 2000) are not read; the job goes on and the bundle step says `too-many-pages` |
| `SMPLDOC_POLL_SECONDS` | `30` | Seconds between pulls (1 to 3600). Errors back off up to 8 times longer |
| `SMPLDOC_BATCH` | `100` | Messages per pull (1 to 100). What cannot be begun in 4 minutes is handed back and collected next. `load` shows how many finish ([OPERATIONS.md](OPERATIONS.md#load-and-scaling)) |
| `SMPLDOC_PARALLEL` | `auto` | Documents read at once. `auto`: as many as the container's processors and free memory allow. A number (1 to 16) sets it; `1` works on one email with nothing beside it ([OPERATIONS.md](OPERATIONS.md#several-emails-at-once)) |
| `SMPLDOC_BIND` | `127.0.0.1` | Listen address. The image sets `0.0.0.0`; the portal's own mode decides who it answers |
| `SMPLDOC_PORT` | `8080` | Listen port |
| `SMPLDOC_PORTAL` | `local` | `local`: the portal answers only requests addressed to `localhost`, `127.0.0.1` or `[::1]`. `public`: only requests for `SMPLDOC_PUBLIC_URL`, with secure cookies and HSTS. `off`: health checks only ([decision 0003](decisions/0003-portal-access.md)) |
| `SMPLDOC_PUBLIC_URL` | none, required for `public` | The https address your proxy serves the portal on, like `https://docs.example.com`. No path |
| `SMPLDOC_LOG` | `info` | `debug` adds one log line per step that worked, with its timing. Never adds mail content ([OPERATIONS.md](OPERATIONS.md#logs)) |
| `SMPLDOC_METRICS` | `off` | `on` serves `/metrics` in the Prometheus text format on the same port: when mail was last collected, whether it worked, jobs handled and the relay's queue. Numbers and times only, never anything from mail ([OPERATIONS.md](OPERATIONS.md#metrics)) |
| `SMPLDOC_HOOK_SECRET_FILE` | none | File holding the secret that signs every webhook call (`Smpldoc-Signature`, [INTEGRATIONS.md](INTEGRATIONS.md)). At least 16 characters: `openssl rand -hex 32`. Or `SMPLDOC_HOOK_SECRET`, not both. Unset: calls go out unsigned |

## Commands

```bash
python -m smpldoc run                      # the default: pull, process, serve /healthz and /readyz
python -m smpldoc check-config             # validate settings, print nothing secret
python -m smpldoc setup                    # a one-time code (30 minutes) to create the first portal admin
python -m smpldoc users                    # everyone who can sign in to the portal
python -m smpldoc user-add EMAIL NAME ROLE # invite someone (admin or member); prints their one-time code
python -m smpldoc user-reset EMAIL         # a new one-time code to set a password; ends their sessions
python -m smpldoc user-disable EMAIL       # stop someone signing in (user-enable undoes it)
python -m smpldoc user-role EMAIL ROLE     # make someone admin or member
python -m smpldoc sessions-revoke          # sign everyone out
python -m smpldoc link                     # pair with the relay by a short code; saves <data>/relay_token
python -m smpldoc jobs acme                # list a company's jobs
python -m smpldoc job acme JOB_ID          # one job: documents, values, step history
python -m smpldoc rules acme               # rules, forward targets and job moves: see ROUTING.md
python -m smpldoc types acme               # types and your own tags: see TYPES.md
python -m smpldoc folders acme             # folders, and the notice when something is held: see FOLDERS.md
python -m smpldoc correct acme JOB total=9 # put a value right
python -m smpldoc mcp [--folder NAME]      # let an AI app on this machine search and read (ASK_AI.md)
python -m smpldoc reindex                  # make the search index again from what is stored
python -m smpldoc workflows COMPANY        # and workflow-add, -try, -on, -off, -export, -delete (WORKFLOWS.md)
python -m smpldoc add-company acme "Acme"  # a company's mail address is acme@<your domain>
python -m smpldoc journal-verify           # check the journal's hash chain; safe beside a running container
python -m smpldoc preflight                # every upgrade check with this image, as JSON; reads only (UPGRADES.md)
python -m smpldoc report [--logs FILE]     # a redacted support file for a bug report; --logs - reads docker compose logs (UPGRADES.md)
python -m smpldoc restore                  # rebuild the database from the journal (stop the container first)
python -m smpldoc storage-copy --to s3     # copy journal, documents and bundles to the bucket (or --to folder); stop first
python -m smpldoc replay --to 120 then.db  # the state as of event 120, in a new file, for reading
python -m smpldoc job-rewind acme JOB 120  # put one job back as it was at event 120 (a new event)
```

Exit codes: 0 ok, 1 command failed, 2 bad usage or settings, 3 refused to start (exposure).

`/healthz` says the process is up. `/readyz` says a pull cycle finished recently, so it turns 503
while the relay is unreachable.

Bucket storage needs `s3:ListBucket` on the bucket (for the prefix) and `s3:GetObject` and
`s3:PutObject` on `<prefix>*`. It never deletes. A small object, `check/sample`, is written over every 30 minutes to see that the bucket works. AWS credentials are never `SMPLDOC_` settings. Both S3 uses look for them in this order:

1. `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` (and `AWS_SESSION_TOKEN`), for a trial on your own machine.
2. `AWS_SHARED_CREDENTIALS_FILE`: a file in the AWS credentials format, for Cloudflare R2, MinIO or AWS from
   outside AWS. Mount it as a Docker or Kubernetes secret. `AWS_PROFILE` picks the profile (default
   `default`). Only `aws_access_key_id`, `aws_secret_access_key` and `aws_session_token` are read: a profile
   that would run a command, assume a role or sign in is refused. `~/.aws` is never read unless you name it.
   Set this or the two variables, not both. To change a key, replace the file and restart the container.
3. An ECS task role, then an EC2 instance role (IMDSv2). Preferred on AWS: no key is stored at all.

See [DEPLOY_AWS.md](DEPLOY_AWS.md), and [IDENTITY.md](IDENTITY.md) for the exact access policies and secrets on
Compose, Kubernetes and ECS. A key file for an R2 token limited to one bucket, with Docker Compose:

```ini
# r2_credentials: readable by the container's user only (chown 10001, chmod 400), never committed
[default]
aws_access_key_id = <the token's Access Key ID>
aws_secret_access_key = <the token's Secret Access Key>
```

```yaml
services:
  smpldoc:
    environment:
      SMPLDOC_STORAGE: s3
      SMPLDOC_STORAGE_BUCKET: smpldoc
      SMPLDOC_STORAGE_REGION: auto
      SMPLDOC_STORAGE_ENDPOINT: https://<account id>.r2.cloudflarestorage.com
      AWS_SHARED_CREDENTIALS_FILE: /run/secrets/r2_credentials
    secrets: [r2_credentials]
secrets:
  r2_credentials:
    file: ./r2_credentials
```
