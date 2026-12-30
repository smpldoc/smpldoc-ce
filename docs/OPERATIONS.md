# Operating smpldoc

How to watch a running container, what it fixes on its own, and how much one container takes. Every
error code is in [ERRORS.md](ERRORS.md). Backups and moves are in [RECOVERY.md](RECOVERY.md).

## Logs

One JSON object per line, on standard error. Docker keeps it (`docker compose logs smpldoc`), and any
log tool reads it: CloudWatch, Loki, Grafana Alloy, or `jq` on the machine. The container sends it
nowhere itself.

Both example compose files keep at most three log files of 10 MB each, so the log cannot fill the
disk. On ECS or Kubernetes, the platform's own log driver and retention apply.

```bash
docker compose logs --since 1h smpldoc | grep '"lane": "engine"'
docker compose logs --since 1h smpldoc | grep '"level": "error"'
docker compose logs smpldoc | grep '"trace": "<job id>"'
```

### Lanes

Every line is in exactly one lane. A problem in one lane does not mean the others are broken.

| Lane | Who writes it | Parts (`component`) |
|---|---|---|
| `engine` | Collecting mail and every step of a job | `engine.mail_in`, `engine.runner`, `engine.extract`, `engine.bundle`, `engine.rules`, `engine.finish`, `engine.deliver`, `engine.send` |
| `ui` | The portal: sign-in, job moves, people | `ui.portal`, `ui.auth`, `ui.jobs`, `ui.people` |
| `lifecycle` | Starting and stopping, and what the container needs from you | `lifecycle.container`, `lifecycle.portal`, `lifecycle.upgrade` |

The journal is the fourth record: who changed what, kept for good
([ARCHITECTURE.md](ARCHITECTURE.md#the-journal)). The log never copies it.

### A line

```json
{"ts": "2026-12-14T10:02:31.384Z", "level": "warn", "lane": "engine", "component": "engine.extract",
 "event": "step.retry", "version": "0.1.4", "code": "SD-READ-101", "trace": "4f1c…", "company": "c_0193…",
 "step": "extract", "span": "extract#1", "attempt": 1, "ms": 30012, "error": "TimeoutExpired"}
```

| Field | Always | Meaning |
|---|---|---|
| `ts` | yes | UTC time, to the millisecond |
| `level` | yes | `debug`, `info`, `warn` or `error` |
| `lane`, `component` | yes | Which lane and which part of it wrote the line |
| `event` | yes | What happened, such as `relay_waiting`, `step.retry`, `portal.sign_in` |
| `version` | yes | The running version |
| `code` | on `warn` and `error` | A code from [ERRORS.md](ERRORS.md) |
| `trace` | on job lines | The job id. Every line about one job has it, engine and portal alike |
| `span` | on step lines | The step and attempt, such as `extract#2` |
| `ms` | on step lines | How long that attempt took |
| `error` | on failures | The error's class name only, never its message |

Every event, with what it means and the fields it carries, is in [EVENTS.md](EVENTS.md), so a person or an AI assistant can
read a log without the source.

A job's lines, in order, are its trace: when each step ran, how long it took, which attempt failed,
and the portal action that moved it. The portal shows the same steps on the job's page.

Set `SMPLDOC_LOG=debug` ([CONFIG.md](CONFIG.md)) to add one line per step that worked, with its
timing. It never adds content.

### What a line never holds

A sender, recipient, subject, file name, document text, a value read from a document, a password, a
token or a key. Error messages are not logged because they can quote a document; only the error's
class name is. Ids (job, company, portal user) are logged; names and addresses are not.

A test reads every log call in the source and fails on a field with one of those names, on a line
outside its lane, and on a warning or error without a listed code. In a running container, a field
with one of those names is dropped before the line is written, and the line says so (`dropped`).

To report a problem, attach the file `report` writes ([UPGRADES.md](UPGRADES.md#report-a-problem)).

## Health per part

`GET /health` says which part of the container works and which does not, so an alert can say
"forwarding is down" instead of "smpldoc is down". It is always on, answers on the same port with no
sign-in, like `/healthz`, and holds part names, states, codes and times only: never a job, a company,
an address or an error message.

```bash
curl -s http://127.0.0.1:8080/health
```

```json
{"status": "warn", "version": "0.3.1",
 "answer": {"state": "needs repair", "repair": [
  {"part": "engine.deliver", "name": "Forwarding", "code": "SD-SEND-104", "what": "Forwarding is paused after ...",
   "do": "Fix the mail server or its settings ..."}]},
 "checks": {
  "engine.mail_in": [{"status": "pass", "componentType": "component", "observedValue": "ok"}],
  "engine.deliver": [{"status": "warn", "componentType": "component", "observedValue": "degraded",
                      "output": "SD-SEND-104", "time": "2026-12-14T10:02:11Z"}],
  "ui.portal":      [{"status": "pass", "componentType": "component", "observedValue": "ok"}]}}
```

### One answer

`answer` says it in one word, for a person or an AI app:

| `state` | What it means |
|---|---|
| `working` | No part is in trouble, and the container's own sample document went the whole way in the last 90 minutes |
| `needs repair` | `repair` names each part in trouble, what happened (`what`) and what to do (`do`) |
| `checking` | No part is in trouble, but the sample has not been through yet, such as just after a start |

**The sample document.** Every 30 minutes, and again 5 minutes after a failure, a small PDF made by the container goes from
an email to a result: saved, read (a page of text and a drawn page, as a scan is), and moved by a rule. It uses the same reader,
rules and disk as your documents, but a scratch folder and a journal of its own, so it never shows as a job or in
the numbers. With bucket storage it also writes one small object, `check/sample`, over the last one, and reads it back.

- Trouble shows without waiting for mail: storage (`SD-STORE-106`), reading (`SD-READ-105`) or rules (`SD-RULE-103`).
- It does not try forwarding, webhooks or plugins, because that would send something out. Those are judged by your own jobs, and
  `plugin-test` tries a plugin.
- **A relay that fails now and then** shows too. Each failure clears when the next collection works, so 3 separate failures in the
  last 20 tries say `SD-MAIL-106`. One long outage counts once.

### Each part

| Part | What it is | When it fails |
|---|---|---|
| `engine.mail_in` | Collecting mail from the relay or the inbox bucket | `degraded`: new mail waits at its source. `SD-MAIL-106` when it fails again and again |
| `engine.runner` | The loop that runs each collection | `down` |
| `engine.extract` | Reading documents | `degraded`: other jobs carry on. `SD-READ-104` when at least 5 of the last 20 documents could not be read, `SD-READ-105` when the sample could not |
| `engine.storage` | The journal, originals, bundles and saved results | `down`: nothing can be saved, so mail and jobs wait ([below](#storage-that-stops-taking-writes)) |
| `engine.rules` | Routing rules | `degraded`: jobs wait for a person |
| `engine.deliver` | Forwarding by email | `degraded`: forwards wait in the queue |
| `engine.send` | Sending jobs to webhooks ([INTEGRATIONS.md](INTEGRATIONS.md)) | `degraded`: the job is held, or carries on, as the webhook's `on-fail` says. `SD-HOOK-103`: a webhook is paused and its jobs wait in the queue |
| `engine.plugins` | Plugins ([PLUGINS.md](PLUGINS.md)) | `degraded`: one plugin action is paused or a plugin is refused; mail, jobs, other actions and other plugins carry on. It is `ok` only when no plugin is in trouble; a refused one counts for as long as it is refused. `plugins COMPANY` says which |
| `engine.flow` | Queued work is moving, and no work was set aside in the last hour ([below](#says-it-is-working-but-nothing-comes-out)) | `degraded` (`SD-RUN-105`, `SD-RUN-103`): forwards or webhook calls wait; the rest keeps working |
| `ui.portal` | The portal | `degraded`: the engine keeps working |
| `lifecycle.upgrade` | The first jobs after the last upgrade ([UPGRADES.md](UPGRADES.md#after-the-switch)) | `degraded` (`SD-UPG-101`): roll back. The engine keeps working |

- Each part is `ok`, `degraded`, `down`, `unknown` (it has not run yet) or `off` (not set up, such as
  forwarding without a mail server). `output` is the code of the problem.
- The page's `status` is `pass`, `warn` if a part is degraded, or `fail` if storage or the engine loop
  is down. A `fail` answers `503`, so a load balancer or uptime check sees it.
- A part comes back to `ok` as soon as it works again, or an hour after its last problem if it has not
  run since. The shape follows the IETF draft for health check responses.
- **Forwarding pauses itself.** After 3 forwards fail in a row, forwarding pauses for 5 minutes
  (`SD-SEND-104`). Forwards made meanwhile wait in the queue; then one try decides whether to carry on.
- **A webhook pauses itself** in the same way, each on its own (`SD-HOOK-103`): after its service could not be reached for 3 jobs
  in a row, later jobs wait in the queue, one tries every 5 minutes, and all follow when it answers.
- **The portal is started again** if its web server stops on an error (`SD-UI-202`); the engine is
  not touched.
- **Admins see it in the portal:** a line at the top of every page names each part that is not
  working, with its code and a link to what to do.

**In the portal**, Admin, **System health** shows the answer, then each part with what to do, and **Check now** sends the sample
document through at once. **An AI app** on the same machine can ask too ([ASK_AI.md](ASK_AI.md)).

Health stays with you: the container sends it to no one, not to the relay and not to smpldoc.com.

## Metrics

Off unless you turn it on. Add one setting to the container and restart it:

```yaml
SMPLDOC_METRICS: "on"
```

The container then answers `GET /metrics` in the Prometheus text format on its usual port:

```bash
curl http://127.0.0.1:8080/metrics
```

The page holds numbers and times only, never anything that came from mail. It has no sign-in, like
`/healthz`. The example `compose.yaml` publishes the port on `127.0.0.1` only. If you serve the portal
on a domain through a proxy (`SMPLDOC_PORTAL=public`), block `/metrics` at the proxy, or leave metrics off.

| Metric | Type | Meaning |
|---|---|---|
| `smpldoc_last_collect_success_timestamp_seconds` | gauge | Unix time of the last collection that worked. `0` until the first one |
| `smpldoc_last_collect_attempt_timestamp_seconds` | gauge | Unix time of the last collection, whether it worked or not |
| `smpldoc_last_collect_ok` | gauge | `1` if the last collection worked, else `0` |
| `smpldoc_next_collect_timestamp_seconds` | gauge | When the relay said the next collection is due. `0` if it has not said |
| `smpldoc_collect_errors_total` | counter | Collections that failed since the container started |
| `smpldoc_jobs_total{outcome}` | counter | Jobs handled since the start: `completed`, `failed`, `held`, `delivered` and more |
| `smpldoc_documents_total{result}` | counter | PDFs and images given to the reader: `read`, or why not: `unreadable`, `timeout`, `encrypted`, `too-large`, `too-many-pages`, `no-reader` |
| `smpldoc_ai_jobs_total{action,outcome}` | counter | With an [`openrouter`](modules/openrouter.md) plugin, jobs that went to the model. `read`: `answered`, `unclear`, `no-answer`. `compare`: `same`, `different`, `no-answer` |
| `smpldoc_ai_compared_values_total{result}` | counter | Values read by both readers: `same`, `different`, `only-ai`, `only-built-in` |
| `smpldoc_problems_total{code,level}` | counter | Warnings and errors, by their code from [ERRORS.md](ERRORS.md). Every code is listed from the start, at `0` |
| `smpldoc_relay_waiting_messages` | gauge | Emails still waiting at the relay after the last collection. Shown only when the relay says |
| `smpldoc_last_cycle_seconds` | gauge | How long the last good cycle took |
| `smpldoc_cycle_seconds_total` | counter | Time spent in good cycles. `rate()` of it is the share of time the runner is busy |
| `smpldoc_cycles_total` | counter | Good cycles since the start |
| `smpldoc_info{version}` | gauge | Always `1`; the label is the running version |
| `smpldoc_feature_info{feature,version}` | gauge | Always `1`; one per feature in the image, with its own version |
| `smpldoc_healthy` | gauge | `1` while the [answer](#one-answer) is `working`, else `0` |
| `smpldoc_component_up{component}` | gauge | `1` if the part works, `0` if it is degraded or down; parts that are off are left out |

Counters start again at zero when the container restarts. Use `increase()` or `rate()` on them.

### Collect it

Prometheus, or Grafana Alloy sending to Grafana Cloud, on the same machine:

```yaml
scrape_configs:
  - job_name: smpldoc
    scrape_interval: 60s
    static_configs:
      - targets: ["127.0.0.1:8080"]
```

### Alerts

The relay sets the pace of collection. Alert when the last good collection is older than a few of its
intervals, for example 30 minutes:

```promql
time() - smpldoc_last_collect_success_timestamp_seconds > 1800
```

| Question | Query |
|---|---|
| Does it work? | `smpldoc_healthy == 1` |
| Is a part down? | `smpldoc_component_up == 0` |
| Is mail piling up at the relay? | `smpldoc_relay_waiting_messages > 100` |
| Are collections failing? | `increase(smpldoc_collect_errors_total[1h]) > 3` |
| Did any job fail today? | `increase(smpldoc_jobs_total{outcome="failed"}[1d]) > 0` |
| Which problems came up in the last hour? | `increase(smpldoc_problems_total[1h]) > 0` |
| What share of documents cannot be read? | `sum(increase(smpldoc_documents_total{result!="read"}[1d])) / sum(increase(smpldoc_documents_total[1d]))` |
| How often do the two readers disagree? | `sum(increase(smpldoc_ai_compared_values_total{result="different"}[7d])) / sum(increase(smpldoc_ai_compared_values_total[7d]))` |
| Is the container up at all? | `up{job="smpldoc"} == 0` |

Ready-made rules for these are in [`deploy/monitoring/smpldoc-rules.yaml`](../deploy/monitoring/smpldoc-rules.yaml), in the
format Prometheus, Mimir and Grafana Cloud read. A dashboard, and how to set up both: [GRAFANA.md](GRAFANA.md).

Mail the container has not collected waits at the relay, so an alert can wait for working hours.

## Self-healing

### What is inside the container

One process, `python -m smpldoc run`, with three long-running threads. Everything it keeps is on the
data volume (or the bucket), so the process can be stopped and started again at any moment.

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
  vol[(Data volume: smpldoc.db, journal/, blobs/, bundles/, accounts.db, strikes.json, upgrade.json, relay-pace.json)]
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
| Journal | Every change, written first, so the database can always be rebuilt | Files on the volume, or the bucket |

The journal makes a restart cheap and safe, so "end it and start it again" is the main recovery tool.

### Who restarts what

| Layer | Watches | Recovery |
|---|---|---|
| A step | One action on one job | Tried 3 times with backoff, then the job is marked failed with a code |
| The strike guard | One job, forward, webhook call or message | An unexpected error is logged (`SD-RUN-102`) and the rest of the cycle goes on. After 3 broken tries it is set aside (`SD-RUN-103`) |
| The storage guard | The disk or the storage bucket | Mail waits at its source and jobs wait, with no strike, until writes work again (`SD-STORE-106`) |
| Forwarding breaker | The mail server | After 3 failures in a row, forwards wait in the queue and one try every 5 minutes decides when to resume (`SD-SEND-104`) |
| Engine loop | A whole cycle | Waits longer after each failed cycle, up to 8 times the poll interval, and carries on |
| Web server supervisor | The portal and health pages | Starts the server again, waiting longer each time, up to 30 seconds |
| Watchdog | The engine's progress | Ends the process (`SD-RUN-104`, exit code 70) |
| Your platform | The process | Starts it again: `restart: unless-stopped` in both example compose files. On ECS or Kubernetes, the service does the same |
| The journal | The data | A restarted container carries on from the last event: unfinished jobs and queued forwards resume |

**A restart policy is required.** Without one, the watchdog's exit stops the container for good. Plain
Docker does not restart a container that is only marked unhealthy, which is why the watchdog ends the
process instead of relying on the image's `HEALTHCHECK`.

### Something too large

Every way in has a size limit, checked before the data is read into memory:

| Limit | Default | Setting |
|---|---|---|
| One email | 25 MB | `SMPLDOC_MAX_MESSAGE_BYTES` (up to 100 MB) |
| One file for the reader | 25 MB, 100 pages | `SMPLDOC_READER_MAX_PAGES` |
| One reader program | 120 seconds a call, 512 MB of memory | fixed |
| One plugin call | 60 seconds, 256 MB of memory | grows with `SMPLDOC_MAX_MESSAGE_BYTES` |
| One forward | 10 MB, 32 files | `SMPLDOC_MAX_FORWARD_BYTES` |
| The container | 512 MB of memory, 128 processes | `mem_limit`, `pids_limit` in `compose.yaml` |

A message over the limit is **not fetched**. It shows in the portal as a failed job, `TooLarge`, with
its sender and no files, and the log says `SD-MAIL-103`. It is acknowledged at the relay, so it is
never handed out again. A file the reader cannot handle is noted on the job (`too-large`,
`too-many-pages`, `timeout`) and the rest of the job carries on.

### Documents that cannot be read

One file that cannot be read is noted on its job (`SD-READ-103`, with the reason) and the job carries on. When at least 5 of
the last 20 documents cannot be read, `/health` and the portal say so (`SD-READ-104`): that points at the scanner, the sender
or the machine rather than at one file. It clears by itself when newer documents can be read, or after a day. Files that
are locked with a password or over a limit are not counted: the reader works.

### A job that keeps breaking

Before it starts a job, a forward, a webhook call or a new message, the engine takes a **strike** in
`strikes.json` on the data volume, and clears it only when the work ends cleanly. So every way the work
can break leaves a strike behind: an unexpected error, a crash, the kernel ending the process for using
too much memory, or the watchdog ending a hang. A restart reads the file, so the count carries on.

- On an error the cycle goes on to the next piece of work, so one bad job never stops the others.
- After **3** broken tries the work is set aside: a job is marked failed with `Quarantined` and a
  `guard` step event; a queued forward or webhook call is taken off the queue; a message that broke the
  engine before it became a job is kept as a failed job holding its raw mail, unread, so nothing is lost.
- A person reprocesses it from the portal or with `job-action` once the cause is fixed. For a message that
  was set aside unread, that reads the original email in full as a new job, and closes the set-aside one
  with the new job's id in its history. The new job is `held` unless the email's sender was trusted, as for
  any email.

### A relay that goes away in the middle of an email

An email that could not be fetched gets no strike, however often it happens: the relay hands it out again when its
lease ends. An email that was saved but could not be acknowledged is worked on at once, and is known when it comes
again, so it stays one job. The log says `message.waits`, and `/health` shows the outage at the next collection
(`SD-MAIL-101`).

### Storage that stops taking writes

A full disk, or a storage bucket that refuses or does not answer, is never held against the work that met
it. `/health` shows `engine.storage` as `down` (`SD-STORE-106`), and:

- **New mail** goes back to its source and is tried again at each collection. The hosted relay keeps mail
  nobody has collected for 3 days.
- **Jobs in progress** wait and are finished later. They get no strike.
- **A forward or webhook call** keeps its strikes, because it may have gone out just before the write
  failed. After 3 it is taken off the queue, so it is never sent over and over.

Work carries on by itself, and `engine.storage` returns to `ok`, once the storage takes writes again.

### Working, but hung

The engine ticks a **pulse** as it works: each cycle, each piece of work, each step attempt and each
page the reader reads. Between cycles it rests the pulse, so a long wait for the relay is never a
hang. If the engine is busy and the pulse has not moved for `SMPLDOC_HANG_SECONDS` (default 1800), the
watchdog writes `SD-RUN-104` and ends the process. The platform starts it again and the journal resumes
the work. The job that hung keeps its strike, so a job that hangs every time is set aside after three
tries. `SMPLDOC_HANG_SECONDS=0` turns the watchdog off.

Every call that can wait has its own limit (relay 30 s, bucket 30 s, SMTP and webhooks their own, the
database 10 s, the reader per page), so the watchdog is the last line of defence.

### Says it is working, but nothing comes out

After each cycle the engine checks that queued work is moving:

- a forward queued with nothing done for `SMPLDOC_STALL_MINUTES` (default 60),
- a webhook call queued for as long (a slow webhook that answered `202` has its own deadline instead),
- a job still unfinished after the cycle.

When it finds any, it writes `SD-RUN-105` with the counts, and `/health` shows `engine.flow` as
`degraded`. It says so again each hour while it lasts, and writes `jobs.moving` when it clears. After an
upgrade, the canary compares the first jobs with the ones before
([UPGRADES.md](UPGRADES.md#after-the-switch)), and the alert on the last collection catches mail that
stops arriving.

| Setting | Default | Meaning |
|---|---|---|
| `SMPLDOC_HANG_SECONDS` | `1800` | Busy with no progress for this long ends the process. `0` turns the watchdog off; otherwise 300 to 86400 |
| `SMPLDOC_STALL_MINUTES` | `60` | Queued work not moving for this long is reported (5 to 10080) |

## Load and scaling

### Measure it

```bash
python -m smpldoc load                 # every company, the last 7 days
python -m smpldoc load acme --days 30  # one company, a longer window
```

It reads only the step history the container already keeps, and prints counts and times, never what a
job holds:

```text
Load over the last 7 days (all companies)
  jobs           900 (128.6 a day), busiest day 147, busiest hour 26
  not finished   0
  webhook calls  0
  time per job   median 5.4s, 95% 9.0s, slowest 9.4s
  steps (95%)    extract 8.6s, bundle 0.3s, rules 0.1s, finish 0.0s
  one container  takes in up to 60 an hour (SMPLDOC_BATCH=10 every 600s: the relay's pace), finishes up to 402 an hour
  busiest hour   used 43% of that

> a) One container, as it is. Nothing to change
  b) Take more mail per pull (batching): raise SMPLDOC_BATCH, or lower SMPLDOC_POLL_SECONDS
  c) Plan for parallel work (queue processing): shorten the slowest step first, then add workers
```

While it runs, with metrics on:

| Question | PromQL |
|---|---|
| How busy is the runner (0 to 1)? | `rate(smpldoc_cycle_seconds_total[1h])` |
| How long does one cycle take? | `smpldoc_last_cycle_seconds` |
| How much is waiting at the relay? | `smpldoc_relay_waiting_messages` |
| Jobs an hour | `increase(smpldoc_jobs_total{outcome="completed"}[1h])` |

A busy share that stays above 0.5, or mail waiting at the relay that keeps growing, means it is time to
look at answers b and c.

### Several emails at once

While the runner works on one email, the next ones are already being fetched from the relay, and their documents read,
beside it. The runner still takes every email in order and is the only one that writes, so the history stays one ordered
list and each job shows the same steps as before.

**How many** fits the container by itself, and is worked out again before each collection: one reader more than it has
processors, as long as each has 150 MB of free memory, at most 8, and 3 more emails fetched than documents read. The log says it
once each time it changes (`event: size`). `SMPLDOC_PARALLEL` names a number instead; `1` works on one email with nothing beside it.

| Container | Documents read at once |
|---|---|
| 1 processor, 512 MB | 2 |
| 2 processors, 1 GB | 3 |
| 4 processors, 2 GB | 5 |

- **A document that could not be read beside others is read again alone**, so short memory never makes a good one unreadable.
- **After a crash** nobody can tell which email caused it. For 15 minutes the container then works on one email with nothing
  beside it, so only the one that breaks it collects strikes and is set aside.
- Files from a watched folder and mail from a bucket are still taken one at a time.

### The two limits

One container runs one runner. Each cycle it finishes work left over, takes up to `SMPLDOC_BATCH`
emails, works through them in order, then waits.

| Limit | What sets it | Per hour |
|---|---|---|
| **Taking mail in** | `SMPLDOC_BATCH` emails a pull, one pull every `SMPLDOC_POLL_SECONDS`, or the relay's pace if that is slower | `SMPLDOC_BATCH × 3600 / seconds between pulls` |
| **Finishing jobs** | How long one job takes (95th percentile), including a webhook call made while finishing | `3600 / seconds per job` |

The smaller one is the container's capacity. `load` says "busy" when the busiest hour used half of it
or more, so a burst twice the usual size is still taken without a backlog.

- **The relay sets the pace.** It hands out up to 100 messages a pull, and answers `429` with
  `Retry-After` when asked too soon; the container follows `Retry-After`. It notes the pace it saw in
  `relay-pace.json` in the data folder (a number of seconds and a time), and `load` and the portal's
  Jobs page use it. Until a pace is seen, `load` uses `SMPLDOC_POLL_SECONDS` and says so. The hosted
  relay shows its limits at [smpldoc.com/start](https://smpldoc.com/start/).
- **A pull stays within the lease** (5 minutes). The relay hides mail it handed out for that long. After
  4 minutes the container begins no more emails of that pull and hands the rest back (`collect.handed_back`), so they
  are first in the next pull. A larger `SMPLDOC_BATCH` is safe on a slow machine; `load` says how many finish.

Rough numbers for one runner, at half of capacity:

| A job takes (95%) | Finishes an hour | Comfortable busiest hour | Largest batch within the lease |
|---|---|---|---|
| 1 s (text and small PDFs) | 3,600 | 1,800 | 100 |
| 10 s (scanned pages, read with OCR) | 360 | 180 | 30 |
| 60 s (a webhook that waits the full minute) | 60 | 30 | 5 |

### The three answers

**a) One container, as it is.** The busiest hour used under half of what it can do. Change nothing.

**b) Take more per pull (batching).** Mail arrives faster than the pulls take it. Raise
`SMPLDOC_BATCH` to the number `load` suggests (twice the busiest hour, within the lease). Without a
relay, lowering `SMPLDOC_POLL_SECONDS` also helps. With a relay, its pace is the upper limit.

**c) Parallel work.** Each job takes long enough that one runner cannot keep up with the busiest hour.
Shorten the slowest step, which `load` names:

- `extract` is reading. Lower `SMPLDOC_READER_MAX_PAGES` to skip very long files.
- `finish` with webhook calls: answer at once and let smpldoc check back (a `202`,
  [INTEGRATIONS.md](INTEGRATIONS.md)). A job waiting on a check back does not hold the runner.

Giving the container more processors and memory also helps: it reads more documents at once by itself. If that is not
enough, open an issue with the output of `load`.
