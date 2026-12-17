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
| `smpldoc_component_up{component}` | gauge | `1` if the part works, `0` if it is degraded or down; parts that are off are left out (0.1.2 and later) |

Counters start again at zero when the container restarts. Use `increase()` or `rate()` on them.

## Health per part

`GET /health` says which part of the container works and which does not, so an alert can say
"forwarding is down" instead of "smpldoc is down". It is always on, answers on the same port with no
sign-in, like `/healthz`, and holds part names, states, codes and times only: never a job, a company,
an address or an error message. Built in 0.1.2 and later.

```bash
curl -s http://127.0.0.1:8080/health
```

```json
{"status": "warn", "version": "0.1.2",
 "checks": {
  "engine.mail_in": [{"status": "pass", "componentType": "component", "observedValue": "ok"}],
  "engine.deliver": [{"status": "warn", "componentType": "component", "observedValue": "degraded",
                      "output": "SD-SEND-104", "time": "2026-12-14T10:02:11Z"}],
  "ui.portal":      [{"status": "pass", "componentType": "component", "observedValue": "ok"}]}}
```

| Part | What it is | When it fails |
|---|---|---|
| `engine.mail_in` | Collecting mail from the relay or the inbox bucket | `degraded`: new mail waits at its source |
| `engine.runner` | The loop that runs each collection | `down` |
| `engine.extract` | Reading documents | `degraded`: other jobs carry on |
| `engine.storage` | Bundles and saved results | `down`: nothing can be saved |
| `engine.rules` | Routing rules | `degraded`: jobs wait for a person |
| `engine.deliver` | Forwarding by email | `degraded`: forwards wait in the queue |
| `engine.send` | Sending jobs to webhooks ([INTEGRATIONS.md](INTEGRATIONS.md)) | `degraded`: the job is held, or carries on, as the webhook's `on-fail` says |
| `engine.plugins` | Plugins ([PLUGINS.md](PLUGINS.md)) | `degraded`: one plugin is paused or refused; its files wait, and mail, jobs and other plugins carry on. `plugins COMPANY` says which |
| `engine.flow` | Queued work is moving, and no work was set aside in the last hour ([RESILIENCE.md](RESILIENCE.md)) | `degraded` (`SD-RUN-105`, `SD-RUN-103`): forwards or webhook calls wait; the rest keeps working |
| `ui.portal` | The portal | `degraded`: the engine keeps working |
| `lifecycle.upgrade` | The first jobs after the last upgrade ([UPGRADES.md](UPGRADES.md#after-the-switch)) | `degraded` (`SD-UPG-101`): roll back. The engine keeps working |

- Each part is `ok`, `degraded`, `down`, `unknown` (it has not run yet) or `off` (not set up, such as
  forwarding without a mail server). `output` is the code of the problem ([ERRORS.md](ERRORS.md)).
- The page's `status` is `pass`, `warn` if a part is degraded, or `fail` if storage or the engine loop
  is down. A `fail` answers `503`, so a load balancer or uptime check sees it.
- A part comes back to `ok` as soon as it works again, or an hour after its last problem if it has not
  run since. The shape follows the IETF draft for health check responses.
- **Forwarding pauses itself.** After 3 forwards fail in a row, forwarding pauses for 5 minutes
  (`SD-SEND-104`). Forwards made meanwhile wait in the queue instead of failing; then one try decides
  whether to carry on. Collecting mail already slows down by itself when the source fails.
- **The portal is started again** if its web server stops on an error (`SD-UI-202`); the engine is
  not touched.
- **Admins see it in the portal:** a line at the top of every page names each part that is not
  working, with its code.

With `SMPLDOC_METRICS=on`, `/metrics` also has `smpldoc_component_up{component="engine.deliver"}`:
`1` if the part works, `0` if it is degraded or down. Alert on a part:

```promql
smpldoc_component_up == 0
```

To see a broken part on the relay's account page as well, set `SMPLDOC_RELAY_HEALTH=on`: the same part
names, states and codes go to the relay every 10 minutes ([RELAY_PROTOCOL.md](RELAY_PROTOCOL.md#health-report)).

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
