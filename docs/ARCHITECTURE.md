# Architecture

How the container is built: its parts, the ports and adapters it talks through, the job pipeline, and
the journal that records every change.

## The shape

One container runs the whole pipeline. It talks to the outside world only through **adapters**, small
modules behind fixed interfaces. The core (`smpldoc/domain/`) never imports a cloud library.

```mermaid
flowchart LR
  S[Sender] --> R[Relay: hosted or your own]
  S --> SES[Amazon SES receipt rule]
  SES --> B[(Bucket: inbox/)]
  R -->|container pulls| C[smpldoc container]
  B -->|container polls| C
  C --> D[(Disk: SQLite view, sign-ins)]
  C -->|journal, documents, bundles| ST[(Storage: data volume or bucket)]
  C --> M[Mail out: SMTP]
  C --> W[Webhooks and upload plugins you named]
```

| Piece | What it does | Who owns it |
|---|---|---|
| Relay | Receives mail and hands it to the container when it asks ([RELAY_PROTOCOL.md](RELAY_PROTOCOL.md)) | The hosted relay, or you |
| Inbox bucket | Holds raw mail SES wrote under `inbox/` (instead of a relay) | You |
| Storage | The journal, original documents and bundles: the data volume, or a bucket with `SMPLDOC_STORAGE=s3`. Back it up ([RECOVERY.md](RECOVERY.md)) | You |
| Disk | The SQLite view, the portal sign-ins and the relay token | You |
| Container | Collects mail, runs each job through the pipeline, serves the portal | This project's signed image |
| Mail out, webhooks, plugins | Forward a job, or send it to a tool you named. Optional | You |

What runs inside the container, and how it recovers on its own: [OPERATIONS.md](OPERATIONS.md#self-healing).

## Ports and adapters

| Port (interface) | Adapters |
|---|---|
| `MailIn`: a raw message appears, hand it over | `relay-pull`, `s3-inbox`, `memory` (tests) |
| `MailOut`: send a message | `smtp` (any SMTP service, including SES) |
| `Integration`: send a job to a tool the operator named and read its answer ([INTEGRATIONS.md](INTEGRATIONS.md)) | `webhook`, a plugin with an upload action such as `s3` **Put** ([modules/s3.md](modules/s3.md)) |
| `Extractor`: read a document, return field values | `plain-text` |
| `Reader`: read a PDF or an image into pages of words, with positions and confidence | `local`: Poppler and Tesseract as time- and memory-limited programs. Behind it, only when set up: an AI model through the `openrouter` plugin ([modules/openrouter.md](modules/openrouter.md)) |
| `Store`: jobs, documents, field values, history. Changed only through the journal | `sqlite` |
| `Blob`: original documents | `filesystem`, `s3` |
| `BundleStore`: one bundle per document, replaced whole | `filesystem`, `s3` (versions plus a `HEAD` written last) |
| `Journal`: every change, append-only and hash-chained | `filesystem`, `memory`, `s3` (create-only writes) |

Every adapter passes the same shared contract test for its port (`tests/contracts.py`).

## The job pipeline

An email becomes one job. The runner moves it through these steps, retrying each with backoff and
writing a step event for every change:

```mermaid
flowchart LR
  E[Mail arrives] --> I[Ingest: parse, find company, trust gate]
  I -->|untrusted| H[Held]
  I -->|duplicate| X[Skipped]
  I --> R[Extract]
  R --> B[Bundle]
  B --> U[Rules]
  U --> W{{Wait for a person}}
  W --> F[Forward, send or close]
```

Rules, forwarding and job moves are in [ROUTING.md](ROUTING.md). The trust gate reads one normalised
sender verdict (`pass`, `fail`, `unknown`). Each mail adapter maps its source's checks to that verdict,
and anything that is not `pass` is held. Bundles are described in [BUNDLE_FORMAT.md](BUNDLE_FORMAT.md).

## The journal

smpldoc never loses mail, never changes anything without a record of it, and can always go back to an
earlier state and process again. It does this with plain files and nothing extra to run.

### The rules

1. **Nothing changes except through the journal.** Every change to a company, rule, forward target,
   job, document or value is an event appended to the journal *before* it is visible anywhere else. A
   test fails the build if any code writes state another way.
2. **The journal is append-only.** An event is never edited or deleted. Undoing something is a new
   event.
3. **Every event has a GUID, a sequence number and a hash.** The hash covers the event and the hash of
   the one before it, so a missing, reordered or edited event is found by `journal-verify`.
4. **The database is a view.** SQLite holds the current state for fast reads and remembers the last
   event it applied. It can be deleted at any time and rebuilt from the journal.
5. **Files are written before the event that names them.** Originals and bundles are stored by content
   hash first, so an event never points at a file that is not there.
6. **Mail is confirmed to its source last.** The container acknowledges a message to the relay (or
   moves it out of the inbox bucket) only after the event recording it is in the journal. If the
   container dies before that, the source hands the message out again and the job's idempotent key
   skips the copy already recorded.
7. **The container is a worker, not the source of truth.** The journal, the originals and the bundles
   live in storage you own. A new container pointed at the same storage rebuilds itself and carries on.

### An event

```json
{
  "seq": 1042,
  "id": "0b9f3c3e-6a0f-4f1e-9a7c-2f4f2d6f1b8e",
  "at": "2026-11-30T14:02:11.384Z",
  "type": "job.created",
  "company": "c_0193...",
  "actor": "runner",
  "data": { "v": 1, "...": "everything needed to apply it, including the ids it creates" },
  "prev": "9d1c...",
  "hash": "4ab2..."
}
```

- `seq` is gap-free and orders everything. `id` is a random UUID, unique across machines.
- `at` and every id the event creates are decided once, written into the event, and reused when the
  event is replayed, so a replay produces exactly the same state.
- `actor` says who caused it: `runner`, `cli`, a person's sign-in, or `replay`.
- `data.v` is the version of the event's shape (none means 1). A version stops at an event it cannot
  read, with `SD-STORE-105`, instead of guessing ([UPGRADES.md](UPGRADES.md#feature-level)).
- `hash` is the SHA-256 of the event without `hash`, in canonical JSON. `prev` is the previous hash.

### Writing a change

```
decide   read current state, check the move is allowed (for example: only a held job can be reviewed)
journal  append the event and wait until it is durable
apply    update SQLite and its "last applied" mark in one transaction
```

A move that is not allowed writes no event and returns "no". There is one writer at a time: each write
holds the journal's lock from "decide" to "apply", so the running container and a command run beside
it take turns on one gap-free journal. Before deciding, the writer applies any events it has not seen
yet, so an event written just before a crash is applied the next time anything writes or starts.

The SQLite view refuses every write unless the journal is applying an event, and a test fails the
build if a write method is added without an event type, or if any code reaches into the database
directly.

### Going back and processing again

| You want to | Command | What happens |
| --- | --- | --- |
| Check nothing is missing or edited | `journal-verify` | Walks the hash chain and reports the first bad event |
| Rebuild after losing the container or the database | `restore` | Checks the journal, keeps the old database aside, and fills a fresh one by applying every event in order. Refused while the container runs (it holds `run.lock`) |
| See the state at an earlier moment | `replay --to SEQ NEW_FILE.db` | Writes a separate database as of event SEQ, for reading. Never overwrites a file |
| Put one job back as it was | `job-rewind COMPANY JOB SEQ` | Appends a `job.restored` event holding the job's status, flags and values at SEQ. A queued forward comes back too, so it is sent again |
| Move between the data folder and a bucket | `storage-copy --to s3` (or `--to folder`) | Copies documents and bundles, then every event create-only, and checks the copy ([RECOVERY.md](RECOVERY.md#between-folder-storage-and-a-bucket)) |
| Read a job again | `job-action COMPANY JOB reprocess` | Appends a `job.moved` event back to `extracting`; the runner reads the unchanged original again |

Nothing is ever rewound by deleting events. Going back is always a new event, so the history shows it.

### Where it is stored

| What | Where | Notes |
| --- | --- | --- |
| Journal | `journal/` in your storage, one file per event, named by `seq` | Small JSON files, written once |
| Originals and documents | `blobs/<company>/<first two letters>/<hash>` in a folder, `blob/<company>/<hash>` in a bucket | Written once, never changed |
| Bundles | `bundles/` ([BUNDLE_FORMAT.md](BUNDLE_FORMAT.md)) | Rebuilt from originals when the format changes |
| Current state | SQLite on the container's disk | A cache. `restore` rebuilds it |
| Local notes: `strikes.json`, `upgrade.json`, `relay-pace.json` | The data folder | Work counts, the last version switch and the relay's observed pace. Not events: losing them loses nothing |
| Secrets (relay token, mail password) | Your platform's secret store or secret files | Never in the journal or the bucket |

Storage is a folder on a volume or an S3-compatible bucket (AWS S3, Cloudflare R2, MinIO), chosen with
`SMPLDOC_STORAGE` ([CONFIG.md](CONFIG.md)). In a bucket, each journal event is written create-only
(`If-None-Match: *`), so a second writer fails instead of overwriting, and a bundle's files are written
under a new version before its `HEAD` is switched to it. Turn on bucket versioning so a mistaken
overwrite of a file outside the journal can be recovered.

A database server or a document database would be a second service to run and keep alive, and neither
holds large files well, so a bucket would be needed anyway. Plain files are the cheapest durable store,
readable without smpldoc, and they outlive any one version of the software.

## Security boundaries

- Company scoping: every record belongs to one company, and no query reads across companies.
- `domain/` imports nothing from a cloud library or an adapter. A build check fails if it does.
- Mail and attachments are data. Nothing in this project executes them.
- No telemetry, no self-update, no outbound call except to a configured service.

See [SECURITY.md](../SECURITY.md).
