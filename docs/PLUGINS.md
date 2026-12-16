# Plugins

A plugin is a **typed setup** of something the container already knows how to do: you pick a kind and
fill in its settings. The container checks every setup, tests it on request, runs it apart from
everything else, and tells you whether it loaded, was refused or is broken.

**Status: building.** The plugin manager and two kinds work from the command line and from the portal's
**Admin → Plugins** page: `s3-watch` brings files in from a bucket, `s3-put` writes a job's files out to
one. Next: more kinds (Azure Blob, then
Slack or Teams messages and AWS Lambda from [INTEGRATIONS.md](INTEGRATIONS.md)).

## What a plugin is, and is not

- **A kind** ships in the image. It has a fixed list of settings, each with a type, and a small module
  that does its work. `plugin-kinds` lists them.
- **A plugin** is your setup of a kind for one company, under a name: `scans`, `supplier-drop`.
- **Never code.** A setting is one of the kind's settings and of its type, or the plugin is refused
  with the reason. Nothing you write runs in the container. Secrets are never a setting: a setting
  can only name a file that holds one.

## Kept apart from everything else

| What can go wrong | What happens |
|---|---|
| A plugin call crashes, hangs or uses too much memory | Each call runs in its own short-lived process, with a 60-second limit and a 1 GB memory limit. Only that process ends (`SD-PLUG-101`) |
| The same plugin fails 3 times in a row | It is **broken**: paused for 15 minutes, then tried once more (`SD-PLUG-102`). It resumes by itself when a call works |
| A saved setup that this version refuses (after an upgrade) | It is **refused** and never run (`SD-PLUG-103`) |
| Any of the above | Mail, jobs and every other plugin carry on. `/health` shows the part `engine.plugins` as `degraded`, never the container as down ([MONITORING.md](MONITORING.md)) |

A plugin's process sees only its own settings and, for the platform role, the `AWS_*` credential
settings, the proxy and the trust store. No other setting or secret of the container.

To file a bug about a plugin: `plugins COMPANY` (its state and code), `plugin-test COMPANY NAME` (the
reason), and `report` for the support file ([UPGRADES.md](UPGRADES.md), Report a problem).

## Turn plugins on

Plugins are saved in the journal as a new kind of event, so they need **feature level 2**
([UPGRADES.md](UPGRADES.md), Feature level). Take a backup of the data folder, then:

```bash
python -m smpldoc feature-level raise
```

From then on, versions before plugins no longer start on this data folder.

## Commands

```bash
python -m smpldoc plugin-kinds                          # every kind and its settings
python -m smpldoc plugin-add acme scans s3-watch bucket=acme-scans region=eu-west-1 folder=in/ 'match=\.pdf$'
python -m smpldoc plugin-test acme scans                # a live check now: "ok: 3 matching files in s3://acme-scans/in/"
python -m smpldoc plugins acme                          # each plugin: loaded, broken or refused, since when, and its code
python -m smpldoc plugin-export acme > plugins.json     # every setup of the company, as a file
python -m smpldoc plugin-import acme plugins.json       # add them all; one mistake in the file adds none
python -m smpldoc plugin-delete acme scans
```

The import file is what `plugin-export` writes:

```json
{"plugins": [
  {"name": "scans", "kind": "s3-watch",
   "settings": {"bucket": "acme-scans", "region": "eu-west-1", "folder": "in/", "match": "\\.pdf$"}}
]}
```

A company can have up to 20 plugins. The state that `plugins` shows is what the running container last
saw (`<data>/plugins/state.json`: names, kinds, states and codes only); "not run yet" means the container
has not started with it.

## In the portal

Admins see **Admin → Plugins**. It does what the commands do, with the same checks:

- Each mailbox lists its plugins, where each one looks, and its state: **Loaded**, **Broken** (with its
  code), **Refused** (with the reason) or **Not run yet**. **Test** runs a live check and shows the answer;
  **Delete** removes the plugin.
- **Add** shows a form for each kind, built from the kind's settings: a list where a setting has fixed
  choices, a hint under every field. A mistake keeps what you typed and says what is wrong. There is no
  field for a key: a setting can only name a file that holds one.
- **Export as a file** downloads the mailbox's setups. **Import from a file** takes that file pasted in;
  one mistake, or a name already in use, adds none.
- Below feature level 2 the page shows how to turn plugins on and has no form.

## `s3-watch`: a bucket folder as an inbox

Watches one folder of an S3-compatible bucket and makes a **job of each new file**, exactly as if the
file had arrived by email. Works with AWS S3, Cloudflare R2, MinIO, Backblaze B2 and Wasabi.

| Setting | Default | What it does |
|---|---|---|
| `bucket` | required | The bucket name |
| `region` | required | The bucket's region. `auto` for Cloudflare R2 |
| `endpoint` | AWS | For any other service, its `https` address, such as `https://ACCOUNT.r2.cloudflarestorage.com`. No path, user name or password |
| `folder` | the top of the bucket | The folder to watch, ending in `/`: `scans/`, `in/acme/`. Only files directly in it are taken, not those in folders below it |
| `match` | every file | A regular expression the **file name** must match: `\.pdf$`, `^PO-\d+\.pdf$`. Shapes that can make matching explode are refused, as for rules |
| `credentials` | `platform` | `platform`: the container's role (ECS task or EC2 instance role) or its `AWS_*` settings, including a key file named by `AWS_SHARED_CREDENTIALS_FILE` ([CONFIG.md](CONFIG.md)). `files`: two key files of the plugin's own, below |
| `key-id-file`, `secret-file` | | With `credentials=files`: absolute paths of files holding the access key id and the secret key, such as `/run/secrets/r2_id` |

**Read only.** It lists and reads; it never writes, moves or deletes anything in your bucket. The
permissions it needs are `s3:ListBucket` on the bucket and `s3:GetObject` on the folder.

What it does each cycle:

1. Lists the folder (up to 10,000 files a cycle) and takes the files whose names match.
2. Skips files it has already taken. A file is new again when its contents change (its ETag) or when it
   is removed and put back. What it has taken is kept in `<data>/plugins/`; if that is lost, files are
   read again but never make a second job, because the job's id comes from the file.
3. Makes a job of each new file, like mail. Files larger than `SMPLDOC_MAX_MESSAGE_BYTES` show as a
   failed job (`TooLarge`) and are not read.

Each job it makes:

| Field | Value | Use it in a rule |
|---|---|---|
| `from` | `<plugin>@plugins.smpldoc.invalid` | `from=^scans@`: only files from this plugin |
| `to` | `<company>@plugins.smpldoc.invalid` | |
| `subject` | the file's full path in the bucket, `in/PO-4471.pdf` | `subject=^in/urgent/` |
| `filename` | the file name | `filename=^PO-` |

The file is read, made into a bundle and routed by the company's rules like any document. Files from a
bucket you named are trusted: they are not held by the sender check that applies to mail.

Keep the folder tidy: a folder with more than 10,000 files is listed only in part each cycle. Move files
elsewhere once they are processed, or let a lifecycle rule on the bucket remove them.

The container still needs a mail source ([CONFIG.md](CONFIG.md)); a plugin is a second way in, not a
replacement for it.

## `s3-put`: write a job's files to a bucket

Writes the job's files, and its values if you like, to an S3-compatible bucket at a **path you design**.
Works with AWS S3, Cloudflare R2, MinIO, Backblaze B2 and Wasabi. It is a step in a workflow: a rule's
`send` move names it, exactly as it names a webhook, or a person sends one job by hand.

```bash
python -m smpldoc plugin-add acme archive s3-put bucket=acme-archive region=eu-west-1 \
  'path=invoices/{year}/{month}/{value.invoice}/{file}' 'files=\.pdf$' values=json
python -m smpldoc plugin-test acme archive              # "ok: can reach s3://acme-archive/invoices/ ..."
python -m smpldoc rule-add acme "Archive invoices" send:archive subject=invoice
python -m smpldoc job-action acme JOB_ID send archive   # one job, by hand
```

| Setting | Default | What it does |
|---|---|---|
| `bucket`, `region`, `endpoint` | | As for `s3-watch` |
| `path` | `{company}/{date}/{job}/{file}` | Where each file goes. Text, `/` and the placeholders below |
| `files` | every file | A regular expression the **file name** must match: `\.pdf$`. The email's own text is never uploaded |
| `values` | `none` | `json`: also write the job's values as `values.json`, at the same path with `{file}` = `values.json` |
| `credentials`, `key-id-file`, `secret-file` | `platform` | As for `s3-watch` |

| Placeholder | Becomes |
|---|---|
| `{company}` | the mailbox, `acme` |
| `{job}` | the job's id |
| `{date}`, `{year}`, `{month}`, `{day}` | the day the job arrived (UTC): `2026-12-16`, `2026`, `12`, `16` |
| `{file}`, `{name}`, `{ext}` | the file's name, the name without its extension, the extension: `PO 7.pdf`, `PO 7`, `pdf` |
| `{plugin}` | the plugin's name |
| `{value.NAME}` | a value read from the job, such as `{value.invoice}`. A job without that value is **held** (`PathError`) |

**Safe paths.** The container builds every path; the plugin's process only writes them. A placeholder
becomes letters, digits, `.`, `_`, `-` and spaces, with anything else as `_`, so a file named
`../../x` or a value with a `/` can never leave the folder your template names. A piece that would be
empty, `.` or `..` becomes `_`. The plugin refuses to write any key outside the template's fixed start
(the text before the first placeholder). Two files that would land on one path hold the job: put
`{file}` or `{name}` in the path.

**Writes, never deletes.** It writes with `PUT`, so a file already at that path is replaced; the
permission it needs is `s3:PutObject` on the path (and `s3:ListBucket` for `plugin-test`, which lists the
fixed start to prove the bucket, the keys and the address, without writing).

What happens to the job:

| What | Then |
|---|---|
| Written | The job stays **ready** and gets the value `<plugin>.files`, how many were written. Rules with a condition on `value.<plugin>.files` run next, as after a webhook's answer ([INTEGRATIONS.md](INTEGRATIONS.md)) |
| No file matched `files` | The same, with `<plugin>.files` = `0` |
| The path cannot be built | **Held**, error `PathError`. Fix the template or the value, then send the job again |
| More than `SMPLDOC_MAX_MESSAGE_BYTES` to write | **Held**, `TooLarge`, before anything is read |
| The bucket refused or could not be reached | Tried 3 times (`SD-HOOK-101`), then **held** with `PluginFailed` (`SD-HOOK-102`). Three failures in a row also break the plugin (`SD-PLUG-102`): jobs sent to it meanwhile are held with `PluginBroken` |

A webhook and an upload plugin never share a name in a mailbox, because a `send` names either.

