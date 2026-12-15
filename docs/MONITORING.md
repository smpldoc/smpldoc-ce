# Monitoring

How to watch smpldoc-ce from Prometheus, Grafana or any tool that reads the Prometheus text format,
and get an alert when mail stops arriving.

**How finished this is:** built and tested (`tests/test_metrics.py`), in version 0.1.2 and later. Off
unless you turn it on.

## Turn it on

Add one setting to the container (in `compose.yaml`, under `environment:`) and restart it:

```yaml
SMPLDOC_METRICS: "on"
```

The container then answers `GET /metrics` on its usual port. On the machine itself:

```bash
curl http://127.0.0.1:8080/metrics
```

The page holds numbers and times only, never a sender, subject, mailbox name or anything else that came
from mail. It has no sign-in, like `/healthz`. The example `compose.yaml` publishes the port on
`127.0.0.1` only, so only programs on the same machine can read it. If you serve the portal on a
domain through a proxy (`SMPLDOC_PORTAL=public`), block `/metrics` at the proxy, or leave metrics off.

## What it shows

| Metric | Type | Meaning |
|---|---|---|
| `smpldoc_last_collect_success_timestamp_seconds` | gauge | Unix time of the last collection that worked. `0` until the first one |
| `smpldoc_last_collect_attempt_timestamp_seconds` | gauge | Unix time of the last collection, whether it worked or not |
| `smpldoc_last_collect_ok` | gauge | `1` if the last collection worked, else `0` |
| `smpldoc_next_collect_timestamp_seconds` | gauge | When the relay said the next collection is due. `0` if it has not said |
| `smpldoc_collect_errors_total` | counter | Collections that failed since the container started |
| `smpldoc_jobs_total{outcome}` | counter | Jobs handled since the start: `completed`, `failed`, `held`, `delivered` and more |
| `smpldoc_relay_waiting_messages` | gauge | Emails still waiting at the relay after the last collection. Shown only when the relay says |
| `smpldoc_last_cycle_seconds` | gauge | How long the last good cycle took |
| `smpldoc_cycle_seconds_total` | counter | Time spent in good cycles. `rate()` of it is the share of time the runner is busy ([SCALING.md](SCALING.md)) |
| `smpldoc_cycles_total` | counter | Good cycles since the start |
| `smpldoc_info{version}` | gauge | Always `1`; the label is the running version |

Counters start again at zero when the container restarts. Use `increase()` or `rate()` on them.

## Collect it

**Grafana Alloy or Prometheus on the same machine.** A Prometheus scrape job:

```yaml
scrape_configs:
  - job_name: smpldoc
    scrape_interval: 60s
    static_configs:
      - targets: ["127.0.0.1:8080"]
```

Grafana Cloud's free tier works the same way through Grafana Alloy: add the scrape job above to Alloy
and it sends the numbers to your Grafana Cloud stack.

## Alert when mail stops

The hosted relay's free plan collects every 10 minutes. Alert when the last good collection is more than
30 minutes old:

```promql
time() - smpldoc_last_collect_success_timestamp_seconds > 1800
```

Other useful checks:

| Question | Query |
|---|---|
| Is mail piling up at the relay? | `smpldoc_relay_waiting_messages > 100` |
| Are collections failing? | `increase(smpldoc_collect_errors_total[1h]) > 3` |
| Did any job fail today? | `increase(smpldoc_jobs_total{outcome="failed"}[1d]) > 0` |
| Is the container up at all? | `up{job="smpldoc"} == 0` |

The hosted relay keeps mail it has not handed out for 3 days, so an alert on a Friday evening can wait
for Monday morning without losing anything.
