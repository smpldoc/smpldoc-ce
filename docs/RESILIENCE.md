# Resilience and self-healing

**Status: built (self-healing 1.0.0).** What runs inside the container, what watches what, and how the
container gets itself out of trouble when nobody is looking. Per-part health and alerts are in
[MONITORING.md](MONITORING.md); the journal that makes every restart safe is in [DURABILITY.md](DURABILITY.md).

## What is inside the container

One process, `python -m smpldoc run`, with three long-running threads. Everything it keeps is on the
data volume (or the bucket), so the process itself can be stopped and started again at any moment.

```mermaid
flowchart TB
  subgraph platform[Your platform: the Docker restart policy]
    subgraph container[smpldoc container]
      init[init process: passes stop signals on, reaps reader programs]
      subgraph proc[python -m smpldoc run]
        subgraph engine[Engine loop: main thread]
          mailin[Collect mail: relay or bucket]
          steps[Job steps: ingest, extract, bundle, rules, finish]
          out[Forward by SMTP, or send to a webhook]
          flow[Flow check: is queued work moving?]
          mailin --> steps --> out
          steps --> flow
        end
        subgraph web[Web server thread, supervised]
          probes["/healthz /readyz /health /metrics"]
          portal[Portal]
        end
        dog[Watchdog thread]
        reader[[Reader programs: Poppler, Tesseract. Time and memory limited]]
        rules[[Rules check: a 2 second subprocess]]
        steps --> reader
        steps --> rules
        dog -. watches the pulse .-> engine
      end
    end
  end
  vol[(Data volume: smpldoc.db, journal/, blobs/, bundles/, accounts.db, strikes.json, upgrade.json)]
  engine --> vol
  portal --> vol
  platform -. starts again on exit .-> proc
```

| Piece | What it does | Runs as |
|---|---|---|
| Engine loop | Every `SMPLDOC_POLL_SECONDS`: finish work left over, send queued forwards and webhook calls, collect new mail, check the flow | Main thread |
| Job steps | `ingest → extract → bundle → rules → finish`, each retried three times with backoff, each writing a step event ([ROUTING.md](ROUTING.md)) | Inside the engine loop |
| Reader | Reads PDFs and images with Poppler and Tesseract | A separate program per call, with a time and a memory limit |
| Rules check | Runs routing patterns | A separate program, stopped after 2 seconds |
| Web server | Health pages and the portal | Its own thread, started again if it stops (`SD-UI-202`) |
| Watchdog | Ends the process if the engine is busy and stops making progress | Its own thread |
| Journal | Every change, written first, so the database can always be rebuilt ([DURABILITY.md](DURABILITY.md)) | Files on the volume, or the bucket |

These are threads in one process rather than separate services because one small container is the
whole product: the journal makes a restart of the process cheap and safe, so "end it and start it again"
is the main recovery tool. When `load` says one container is not enough, the reading steps move out
into workers (see [The controller and workers](#the-controller-and-workers)).

## Who restarts what

Each layer recovers what it can and hands the rest to the layer above it.

| Layer | Watches | Recovery |
|---|---|---|
| A step | One action on one job | Tried 3 times with backoff, then the job is marked failed with a code |
| The strike guard | One job, forward, webhook call or message | An unexpected error is logged (`SD-RUN-102`) and the rest of the cycle goes on. After 3 broken tries it is set aside (`SD-RUN-103`) |
| Forwarding breaker | The mail server | After 3 failures in a row, forwards wait in the queue and one try every 5 minutes decides when to resume (`SD-SEND-104`) |
| Engine loop | A whole cycle | Waits longer after each failed cycle, up to 8 times the poll interval, and carries on |
| Web server supervisor | The portal and health pages | Starts the server again, waiting longer each time, up to 30 seconds |
| Watchdog | The engine's progress | Ends the process (`SD-RUN-104`, exit code 70) |
| Your platform | The process | Starts it again: `restart: unless-stopped` in both example compose files (one machine, and the AWS stack). On ECS or Kubernetes, the service does the same |
| The journal | The data | A restarted container carries on from the last event: unfinished jobs and queued forwards resume |

**A restart policy is required.** Without one, the watchdog's exit stops the container for good. Plain
Docker does not restart a container that is only marked unhealthy, which is why the watchdog ends the
process instead of relying on the image's `HEALTHCHECK`.

## The four ways it goes wrong, and what happens

### Something that should work does not (a 10 GB file)

Every way in has a size limit, checked before the data is read into memory:

| Limit | Default | Setting |
|---|---|---|
| One email | 25 MB | `SMPLDOC_MAX_MESSAGE_BYTES` (up to 100 MB) |
| One file for the reader | 25 MB, 100 pages | `SMPLDOC_READER_MAX_PAGES` |
| One reader program | 120 seconds a call, 512 MB of memory | fixed |
| One forward | 10 MB, 32 files | `SMPLDOC_MAX_FORWARD_BYTES` |
| The container | 512 MB of memory, 128 processes | `mem_limit`, `pids_limit` in `compose.yaml` |

A message over the limit is **not fetched**. It shows in the portal as a failed job, `TooLarge`, with
its sender and no files, and the log says `SD-MAIL-103`. It is acknowledged at the relay, so it is never
handed out again. (Before self-healing it was fetched, refused and handed out again every cycle until
the relay dropped it.) A file the reader cannot handle is noted on the job (`too-large`,
`too-many-pages`, `timeout`) and the rest of the job carries on.

### A job that keeps breaking (a poison job)

Before it starts a job, a forward, a webhook call or a new message, the engine takes a **strike** in
`strikes.json` on the data volume, and clears it only when the work ends cleanly. So every way the work
can break leaves a strike behind: an unexpected error, a crash, the kernel ending the process for using
too much memory, or the watchdog ending a hang. A restart reads the file, so the count carries on.

- On an error the cycle goes on to the next piece of work, so one bad job never stops the others.
- After **3** broken tries the work is set aside instead of tried again: a job is marked failed with
  `Quarantined` and a `guard` step event; a queued forward or webhook call is taken off the queue; a
  message that broke the engine before it became a job is kept as a failed job holding its raw mail,
  unread, so nothing is lost.
- A person reprocesses it from the portal or with `job-action` once the cause is fixed.

### Working, but hung

The engine ticks a **pulse** as it works: each cycle, each piece of work, each step attempt and each
page the reader reads. Between cycles it rests the pulse, so a long wait (the relay can ask for an hour)
is never a hang. If the engine is busy and the pulse has not moved for `SMPLDOC_HANG_SECONDS` (default
1800, 30 minutes), the watchdog writes `SD-RUN-104` and ends the process. The platform starts it again
and the journal resumes the work. The job that hung keeps its strike, so a job that hangs every time is
set aside after three tries. `SMPLDOC_HANG_SECONDS=0` turns the watchdog off.

Every call that can wait already has its own limit (relay 30 s, bucket 30 s, SMTP and webhooks their
own, the database 10 s, the reader per page), so the watchdog is the last line, for what nobody thought of.

### Says it is working, but nothing comes out

After each cycle the engine checks that queued work is moving:

- a forward queued with nothing done for `SMPLDOC_STALL_MINUTES` (default 60),
- a webhook call queued for as long (a slow webhook that answered `202` has its own deadline instead),
- a job still unfinished after the cycle.

When it finds any, it writes `SD-RUN-105` with the counts, and `/health` shows the `engine.flow` part
("Jobs moving") as `degraded`. It says it again each hour while it lasts, and writes `jobs.moving` when
it clears. Two more checks cover the same question from other sides: after an upgrade the canary
compares the first jobs with the ones before ([UPGRADES.md](UPGRADES.md#after-the-switch)), and with
`/metrics` on, an alert on "no collection for an hour" catches mail that stops arriving
([MONITORING.md](MONITORING.md)).

## Settings

| Name | Default | Meaning |
|---|---|---|
| `SMPLDOC_HANG_SECONDS` | `1800` | Busy with no progress for this long ends the process. `0` turns the watchdog off; otherwise 300 to 86400 |
| `SMPLDOC_STALL_MINUTES` | `60` | Queued work not moving for this long is reported (5 to 10080) |

## The controller and workers

Planned, and built only when `load` says one container is not enough ([SCALING.md](SCALING.md)). The
container already splits along the line a separate worker would use:

- **Controller**: the engine loop, the journal (the only writer), rules, forwarding, webhooks, the portal
  and the watchdog. One per data folder, as today.
- **Worker**: the reading steps (the reader programs, later an AI service). It holds no state: it takes
  a document, returns a reading, and can be killed at any time.

The strike guard becomes the worker lease: the controller hands a document to a worker with a time
limit, takes a strike, and when the lease runs out the document goes to another worker; after three
broken tries it is set aside exactly as today. Workers report their own `/health`, and the controller
shows each worker as a part.
