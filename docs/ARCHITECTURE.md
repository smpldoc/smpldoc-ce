# Architecture

**Status: first code.** The core runner, the SQLite store, the file blob, a plain-text extractor, a
local reader for PDFs and images, mail from a relay or from SES through S3, rules, forwarding, bundle
writing and the journal exist, with tests. See [FEATURES.md](FEATURES.md) for what is built and
planned, [ROADMAP.md](ROADMAP.md) for what comes next, [RELAY_PROTOCOL.md](RELAY_PROTOCOL.md) for the relay, and
[DURABILITY.md](DURABILITY.md) for how every change is journaled and can be replayed, and
[RESILIENCE.md](RESILIENCE.md) for what runs inside the container and how it recovers on its own.

## The shape

One container runs the whole pipeline. It talks to the outside world only through **adapters**,
small modules behind fixed interfaces. The core never imports a cloud library.

```mermaid
flowchart LR
  S[Sender] --> SES[Amazon SES receipt rule]
  SES --> B[(Bucket: inbox/)]
  B -->|container polls| C[smpldoc container]
  C --> D[(Disk: SQLite file, a cache)]
  C -->|journal, documents, bundles| ST[(Storage: data volume or bucket)]
  C --> AI[AI service you choose]
  C --> M[Mail out: SES or SMTP]
```

| Piece | What it does | Who owns it |
|---|---|---|
| Bucket | Holds incoming raw mail under `inbox/` (SES only) | You |
| Storage | The journal, original documents and bundles: the data volume, or a bucket with `SMPLDOC_STORAGE=s3`. Your data; back it up ([RECOVERY.md](RECOVERY.md)) | You |
| Disk | Holds the SQLite database file, a copy of the journal that `restore` rebuilds, and the portal sign-ins | You |
| Container | Reads the inbox, runs each job through the pipeline, serves the portal (`smpldoc/portal/`) | This project's signed image |
| AI service | Reads documents. Optional | You |
| Mail out | Forwards a finished job. Optional | You |

The minimum you set up on AWS is: a verified domain with an MX record to SES, one bucket and one
SES receipt rule, a place to run the container with a disk, and a role that lets the container use
the bucket, send mail and call the AI service. Other clouds are a second set of adapters with the
same interfaces.

## Ports and adapters

| Port (interface) | Adapters planned |
|---|---|
| `MailIn`: a raw message appears, hand it over | `relay-pull` (built), `s3-inbox`, `imap` |
| `MailOut`: send a message | `ses-send`, `smtp` |
| `Integration`: send a job to a 3rd-party tool the operator named and read its answer ([INTEGRATIONS.md](INTEGRATIONS.md)) | `webhook` (building), `chat-message`, `lambda` |
| `Extractor`: read a document, return field values | `plain-text` (built), `bedrock` later |
| `Reader`: read a PDF or an image into pages of words, with positions and confidence | `local` (built: Poppler and Tesseract as time- and memory-limited programs), an AI service later |
| `Store`: jobs, documents, field values, history. Changed only through the journal, so it is a rebuildable view | `sqlite` (built, journaled), Postgres later |
| `Blob`: original documents | `filesystem` (built), `s3` (built) |
| `BundleStore`: one bundle (a set of files) per document, replaced whole | `filesystem` (built), `s3` (built: versions plus a `HEAD` written last) |
| `Journal`: every change, append-only and hash-chained ([DURABILITY.md](DURABILITY.md)) | `filesystem` (built), `memory` (built), `s3` (built: create-only writes) |

Every adapter must pass the same shared contract test for its port.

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
  W --> F[Forward or close]
```

Rules, forwarding and job moves are described in [ROUTING.md](ROUTING.md). The trust gate reads one normalised sender verdict (`pass`, `fail`, `unknown`). Each mail adapter
maps its source's checks to that verdict, and anything that is not `pass` is held.

## Security boundaries

- Company scoping: every record belongs to one company, and no query reads across companies.
- `domain/` imports nothing from a cloud library or an adapter. A build check fails if it does.
- Mail and attachments are data. Nothing in this project executes them.
- No telemetry, no self-update, no outbound call except to a configured service.

See [SECURITY.md](../SECURITY.md).

## Build order (tests first)

1. Shared contract tests for each port.
2. Runner behaviour: retries, resume after a crash, waiting for a person.
3. The runner must reproduce the exact step-event sequence for every pipeline path.
4. The `s3-inbox` adapter against a local S3-compatible server.
5. Company scoping.
6. The domain boundary check.
7. Container hardening checks and an image scan.
8. A local end-to-end check in Docker Compose.
9. A manual end-to-end check on AWS.
