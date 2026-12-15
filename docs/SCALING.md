# Scaling: how much one container takes, and what to do when it is not enough

How to measure the load on a smpldoc container, what limits it, and the three answers: leave it, take more
per pull (batching), or work on several jobs at once (queue processing).

**How finished this is:** measuring is built (`load` command and `/metrics`, tests in `tests/test_load.py`).
Parallel work (answer c) is designed below but not built.

## Measure it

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

While it runs, with `SMPLDOC_METRICS=on` ([MONITORING.md](MONITORING.md)):

| Question | PromQL |
|---|---|
| How busy is the runner (0 to 1)? | `rate(smpldoc_cycle_seconds_total[1h])` |
| How long does one cycle take? | `smpldoc_last_cycle_seconds` |
| How much is waiting at the relay? | `smpldoc_relay_waiting_messages` |
| Jobs an hour | `increase(smpldoc_jobs_total{outcome="completed"}[1h])` |

A busy share that stays above 0.5, or mail waiting at the relay that keeps growing, means it is time to look
at answers b and c.

## The two limits

One container runs one runner. Each cycle it finishes work left over, takes up to `SMPLDOC_BATCH` emails,
works through them one at a time, then waits. Two things limit it, and `load` shows both:

| Limit | What sets it | Per hour |
|---|---|---|
| **Taking mail in** | `SMPLDOC_BATCH` emails a pull, one pull every `SMPLDOC_POLL_SECONDS`, or the relay's pace if that is slower | `SMPLDOC_BATCH × 3600 / seconds between pulls` |
| **Finishing jobs** | How long one job takes (95th percentile), including a webhook call made while finishing | `3600 / seconds per job` |

The smaller one is the container's capacity. `load` compares it with the busiest hour, and says "busy" when
the busiest hour used half of it or more, so a burst twice the usual size is still taken without a backlog.

Two settings bound the batch:

- **The relay hands out up to 100 at a time**, and its free plan once every 10 minutes. So the most a container
  linked to the free plan can take in is 600 an hour. The free plan's 5,000 emails a month is about 7 an hour on
  average, so the limit is the burst, not the average.
- **A pull must be finished within the relay's lease** (5 minutes). The relay hides mail it handed out for that
  long. If the batch is not finished by then, the rest is handed out again. `load` caps its suggestion at what fits
  and warns if `SMPLDOC_BATCH` is already larger.

Rough numbers for one runner, at half of capacity:

| A job takes (95%) | Finishes an hour | Comfortable busiest hour | Largest batch within the lease |
|---|---|---|---|
| 1 s (text and small PDFs) | 3,600 | 1,800 | 100 |
| 10 s (scanned pages, read with OCR) | 360 | 180 | 30 |
| 60 s (a webhook that waits the full minute) | 60 | 30 | 5 |

## The three answers

### a) One container, as it is

The busiest hour used under half of what it can do. Change nothing. This is where nearly every operator is,
and where the project means you to stay: one process, one SQLite file, one journal, nothing else to run.

### b) Take more per pull (batching)

Taking mail in is the limit: the work is quick, but mail arrives faster than the pulls take it. Raise
`SMPLDOC_BATCH` to the number `load` suggests (twice the busiest hour, within the lease). Without a relay,
lowering `SMPLDOC_POLL_SECONDS` also helps. With the relay's free plan at 100 a pull, the plan is the
limit.

**What batching is:** taking a group of emails at a set time and working through it before the next. Simple,
cheap, one process, and the relay is asked less often. The cost: an email waits for the next pull, and a slow job
delays the rest of its batch.

### c) Plan for parallel work (queue processing)

Finishing jobs is the limit: each job takes long enough that one runner cannot keep up with the busiest hour.

1. **Shorten the slowest step first.** `load` names it.
   - `extract` is reading. Lower `SMPLDOC_READER_MAX_PAGES` to skip very long files.
   - `finish` with webhook calls: answer at once and let smpldoc check back (a `202`, [INTEGRATIONS.md](INTEGRATIONS.md)).
     A job waiting on a check back does not hold the runner.
2. **Then work on several jobs at once.** Not built yet: see below.

**What queue processing is:** jobs wait in a list, and each worker takes the next one the moment it is free.
No fixed batch, so a slow job holds one worker, not the whole batch. smpldoc already keeps that list: a job's
status (`received`, `extracting`, a queued forward or webhook) is its place in the queue, and the runner drains
it every cycle. What is missing is more than one worker.

## Later: a controller and workers (not built)

When answer c keeps coming back after the slowest step is shortened, the container splits into one
**controller** and several **workers**. This section fixes the scope so the code built now does not get in the
way.

| Piece | Does | Stays |
|---|---|---|
| Controller | Takes mail in, writes the journal and the store, serves the portal, hands out work, records results | One. The journal has one writer, so it stays the single source of truth and can be replayed |
| Worker | Takes one job's documents, reads them (Poppler, Tesseract, later an AI service), returns pages and values | Many, and stateless: no database, no journal, no secrets except what reading needs |

Reading is the step to move first. It is the slowest step and the only one that is a pure function: bytes in,
pages out, already behind the `Reader` port and already run as a time- and memory-limited program.

Three ways to run the workers, cheapest first:

| | How | Needs | Fits |
|---|---|---|---|
| **a** | Worker processes inside the same container, one per CPU core | Nothing new | A bigger machine is enough |
| **b** | Worker containers fed by a queue the operator owns (Amazon SQS) | A queue and its permissions | Several machines, steady load |
| **c** | AWS Lambda per document | A function and its role | Bursts; you pay per document. The free tier (1 million calls and 400,000 GB-seconds a month) covers about 40,000 ten-second reads at 1 GB |

Sizing rule for later: workers needed = busiest hour × seconds per job ÷ 1,800 (half of an hour, the same
headroom as above), rounded up.

### How n8n does it, and what we take from it

n8n, a workflow tool many smpldoc users already run, has the same two shapes. In **regular mode**, one process
does everything. In **queue mode**, a main process takes triggers and webhooks and creates executions, Redis holds
the queue, and workers run the executions. Each worker runs 10 at once by default (`--concurrency`), and
`N8N_CONCURRENCY_PRODUCTION_LIMIT` caps work in first-in, first-out order. It also warns against SQLite in queue mode.

What we take: start as one process, keep the queue in the store, cap the work in flight, and split into a
controller and workers only when measured load says so. What we leave out: a separate broker like Redis. The
store already is the queue, and one more always-on service is exactly the upkeep this project avoids.

Sources: [n8n queue mode](https://docs.n8n.io/hosting/scaling/queue-mode/),
[n8n concurrency control](https://docs.n8n.io/hosting/scaling/concurrency-control/),
[n8n performance](https://docs.n8n.io/hosting/scaling/performance-benchmarking/).
