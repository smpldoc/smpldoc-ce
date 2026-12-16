# Durability: the journal

**Status: agreed 2026-11-30. Built: the journal, every write through it, restore, replay and rewind,
bucket storage, and linking to the relay (steps 3 to 7).**

smpldoc must never lose mail, never change anything without a record of it, and always be able to go
back to an earlier state and process again. This page is the contract for how that works. It is the
same idea as a workflow engine's event history, built from plain files, with nothing extra to run.

## The rules

1. **Nothing changes except through the journal.** Every change to a company, rule, forward target,
   job, document or value is an event appended to the journal *before* it is visible anywhere else.
   A test fails the build if any code writes state another way.
2. **The journal is append-only.** An event is never edited or deleted. Undoing something is a new
   event.
3. **Every event has a GUID, a sequence number and a hash.** The hash covers the event and the hash
   of the one before it, so a missing, reordered or edited event is detected by `journal verify`.
4. **The database is a view.** SQLite holds the current state for fast reads and remembers the last
   event it applied. It can be deleted at any time and rebuilt from the journal.
5. **Files are written before the event that names them.** Originals and bundles are stored by
   content hash first, so an event never points at a file that is not there.
6. **Mail is confirmed to its source last.** The container acks a message to the relay (or deletes it
   from the inbox bucket) only after the event recording it is in the journal. If the container dies
   before that, the source hands the message out again and the journal's idempotent job key skips the
   copy already recorded.
7. **The container is a worker, not the source of truth.** The journal, the originals and the bundles
   live in storage you own: a folder on a volume, or an S3-compatible bucket. A new container pointed
   at the same storage rebuilds itself and carries on.

## What an event looks like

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

## Writing a change

```
decide   read current state, check the move is allowed (for example: only a held job can be reviewed)
journal  append the event and wait until it is durable
apply    update SQLite and its "last applied" mark in one transaction
```

A move that is not allowed writes no event and returns "no". There is one writer at a time: each write
holds the journal's lock from "decide" to "apply", so the running container and a command run beside
it (`add-company`, `rules`) take turns on one gap-free journal. Before deciding, the writer applies any
events it has not seen yet. If the container stops between journal and apply, that same catch-up
applies the missing event the next time anything writes or starts.

How it is enforced: the SQLite view refuses every write unless the journal is applying an event, and
a test fails the build if a write method is added without an event type, or if any code reaches into
the database directly. A data folder written before the journal existed is refused at start.

## Going back and processing again

| You want to | Command | What happens |
| --- | --- | --- |
| Check nothing is missing or edited | `journal verify` | Walks the hash chain and reports the first bad event |
| Rebuild after losing the container or the database | `restore` | Checks the journal, keeps the old database aside, and fills a fresh one by applying every event in order. Refused while the container runs (it holds `run.lock`) |
| See the state at an earlier moment | `replay --to SEQ NEW_FILE.db` | Writes a separate database as of event SEQ, for reading. Never overwrites a file |
| Put one job back as it was | `job-rewind COMPANY JOB SEQ` | Appends a `job.restored` event holding the job's status, flags and values at SEQ. A queued forward comes back too, so it is sent again |
| Move between the data folder and a bucket | `storage-copy --to s3` (or `--to folder`) | Checks the journal, copies documents and bundles, then every event create-only, and checks the copy. Never changes the source. Refused while the container runs or if the target has a journal ([RECOVERY.md](RECOVERY.md#between-folder-storage-and-a-bucket)) |
| Read a job again | `job-action COMPANY JOB reprocess` | Appends a `job.moved` event back to `extracting`; the runner reads the unchanged original again |

Nothing is ever rewound by deleting events. Going back is always a new event, so the history shows it.

## Where it is stored

| What | Where | Notes |
| --- | --- | --- |
| Journal | `journal/` in your storage, one file per event, named by `seq` | Small JSON files, written once |
| Originals and documents | `blobs/<company>/<first two letters>/<hash>` on a folder, `blob/<company>/<hash>` in a bucket | Written once, never changed |
| Bundles | `bundles/` (`BUNDLE_FORMAT.md`) | Rebuilt from originals when the format changes |
| Current state | SQLite on the container's disk | A cache. `restore` rebuilds it |
| Secrets (relay token, mail password) | Your platform's secret store or secret files | Never in the journal or the bucket. Link the container again after a rebuild |

Storage is a folder on a volume or an S3-compatible bucket (AWS S3, Cloudflare R2, MinIO), chosen with
`SMPLDOC_STORAGE` ([CONFIG.md](CONFIG.md)). In a bucket, each journal event is written create-only
(`If-None-Match: *`), so a second writer fails instead of overwriting, and a bundle's files are written
under a new version before its `HEAD` is switched to it. Turn on bucket versioning so even a mistaken
overwrite of a file outside the journal can be recovered.

Recovering a lost container on bucket storage: start a new container with the same settings, run
`restore` (it rebuilds the SQLite view from the bucket's journal), link it to the relay again, and start
it. Mail the old container never confirmed is handed out again by the relay. Step by step, with backups and
moving to another cloud: [RECOVERY.md](RECOVERY.md).

## Why not a database server or a document database

A database server or a document database would be a second service to run, pay for and keep alive,
and the container would stop when it is down. Neither holds large files well, so a bucket is needed
anyway. Plain files in a bucket are the cheapest durable store there is, readable without smpldoc,
and they outlive any one version of the software. A durable workflow engine or an external database
can still be added later through the same ports; the free edition never needs one.
