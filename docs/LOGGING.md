# Logging

How the container writes its log, so you can tell an engine fault from a portal fault, follow one job
through every step, and report a problem without sharing any mail. Codes: [ERRORS.md](ERRORS.md).

**How finished this is:** built and tested (`tests/test_logs.py`, `tests/test_error_codes.py`), in
0.1.2 and later. It is step 1 of safe upgrades ([UPGRADES.md](UPGRADES.md)).

## Where the log goes

One JSON object per line, on standard error. Docker keeps it (`docker compose logs smpldoc`), and any
log tool reads it: CloudWatch, Loki, Grafana Alloy, or `jq` on the machine. The container sends it
nowhere itself.

Both example compose files keep at most three log files of 10 MB each, so the log cannot fill the
machine's disk. On ECS or Kubernetes, the platform's own log driver and retention apply instead.

```bash
docker compose logs --since 1h smpldoc | grep '"lane": "engine"'
docker compose logs --since 1h smpldoc | grep '"level": "error"'
docker compose logs smpldoc | grep '"trace": "<job id>"'
```

## Lanes

Every line is in exactly one lane. A problem in one lane does not mean the others are broken.

| Lane | Who writes it | Parts (`component`) |
|---|---|---|
| `engine` | Collecting mail and every step of a job | `engine.mail_in`, `engine.runner`, `engine.extract`, `engine.bundle`, `engine.rules`, `engine.finish`, `engine.deliver`, `engine.send`, `engine.health_report` (the opt-in report to the relay; it marks no part) |
| `ui` | The portal: sign-in, job moves, people | `ui.portal`, `ui.auth`, `ui.jobs`, `ui.people` |
| `lifecycle` | Starting and stopping, and what the container needs from you | `lifecycle.container`, `lifecycle.portal`, `lifecycle.upgrade` |

The journal is the fourth record: who changed what, kept for good ([DURABILITY.md](DURABILITY.md)).
The log never copies it.

## A line

```json
{"ts": "2026-12-14T10:02:31.384Z", "level": "warn", "lane": "engine", "component": "engine.extract",
 "event": "step.retry", "version": "0.1.2", "code": "SD-READ-101", "trace": "4f1c…", "company": "c_0193…",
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

A job's lines, in order, are its trace: when each step ran, how long it took, which attempt failed,
and the portal action that moved it, if any. The same steps are kept with the job and shown on its
page in the portal.

## What a line never holds

A sender, recipient, subject, file name, document text, a value read from a document, a password, a
token or a key. Error messages are not logged because they can quote a document; only the error's
class name is. Ids (job, company, portal user) are logged; names and addresses are not.

This is checked twice. A test reads every log call in the source and fails on a field with one of
those names, on a line outside its lane, and on a warning or error without a listed code. In a
running container, a field with one of those names is dropped before the line is written, and the
line says so (`dropped`).

## More detail

Set `SMPLDOC_LOG=debug` ([CONFIG.md](CONFIG.md)) to add one line per step that worked, with its
timing. It never adds content. The default is `info`.

## Reporting a problem

Copy the lines with `"level": "error"` and their `trace`, plus the output of
`docker compose run --rm smpldoc status`. Neither holds mail or secrets. A single command that
collects this is planned ([UPGRADES.md](UPGRADES.md)).
