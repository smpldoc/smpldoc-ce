# 3rd-party integrations

Send a job to a tool you already use, wait for its answer, and carry on with it. The useful part of a
workflow tool, with nothing new to learn or run: you name a webhook once, then a rule or a person sends
jobs to it. Every setting is a choice from a short list. There are no templates and no code.

Webhooks are set up in the portal, under Admin, Webhooks, or with commands. A `send` can also name a plugin with an upload action, which writes
the job's files to a bucket ([modules/s3.md](modules/s3.md#put)).

## Webhooks

A webhook is a named HTTPS address. It works with anything that takes a JSON `POST`: n8n, Zapier, Make,
Power Automate, or your own script or API.

```bash
python -m smpldoc hook-add acme approvals https://n8n.example.com/webhook/approve keep=status,result.ref wait=1m
python -m smpldoc hooks acme
python -m smpldoc rule-add acme "Approve invoices" send:approvals subject=invoice
python -m smpldoc job-action acme JOB_ID send approvals     # or send one job by hand
python -m smpldoc hook-delete acme approvals
```

| Setting | Choices | Default | What it does |
|---|---|---|---|
| `fields=` | value names, comma-separated | every value | Which of the job's values to send |
| `wait=` | `none`, `10s`, `1m`, `5m`, `24h` | `10s` | How long to wait for the answer in all. One call may take up to a minute; a slow service can answer `202` and be checked back on ([below](#slow-services)). `none` sends without reading the answer |
| `keep=` | answer keys, comma-separated; a dot reaches inside (`result.status`) | nothing | Which parts of the answer become job values, named `<webhook>.<key>` |
| `on-fail=` | `hold`, `carry-on` | `hold` | When no good answer comes: hold the job for a person, or leave it ready |

**Only a named webhook can be used**, so a rule, a command or anything in a document can never send a job
to an address you did not choose. The address must be `https`. Plain `http` is allowed only to this
machine (`localhost`, `127.0.0.1`, `::1`), and it cannot hold a user name or password.

## What is sent

One `POST` with a JSON body:

```json
{
  "smpldoc": 1,
  "hook": "approvals",
  "job": {"id": "…", "from": "billing@vendor.example", "to": "acme@…", "subject": "March invoice", "received_at": "…"},
  "values": {"invoice": "4471", "total": "980.00"},
  "files": [{"name": "invoice.pdf", "type": "application/pdf", "size": 48213}]
}
```

- `values` holds the first value of each name, or only the names in `fields=`.
- `files` lists the attachments' names, types and sizes. The files themselves go only to a webhook that asks for them: add
  `smpldoc.files` to `fields=`, or tick "Send the files too" in the portal. Each file then has a `content_base64`. More than
  `SMPLDOC_MAX_FORWARD_BYTES` in one job is not sent (`TooLarge`).
- Everything in `job` and `values` came from an email: treat it as untrusted data.

Headers:

| Header | Value |
|---|---|
| `Smpldoc-Job` | The job id |
| `Idempotency-Key` | The same for the same job, webhook and body, so a retry or a repeat after a restart looks like the same call |
| `Smpldoc-Signature` | `t=<unix time>,v1=<hex>`: HMAC-SHA256 of `<unix time>.` followed by the body, with your secret. Sent when `SMPLDOC_HOOK_SECRET_FILE` is set |

To check a call, recompute the HMAC with the same secret, compare it in constant time, and refuse a time
more than five minutes old. Make a secret with `openssl rand -hex 32` ([CONFIG.md](CONFIG.md)).

## The answer

Any `2xx` is success. With `keep=` and a wait other than `none`, the answer must be a JSON object. The keys you
listed become job values: `{"status": "approved", "result": {"ref": 7}}` with `keep=status,result.ref`
gives `approvals.status = approved` and `approvals.result.ref = 7`. Only text, numbers and true/false are kept,
cut to 1,000 characters. A missing key is skipped. Sending again replaces that webhook's earlier answer.
The job stays `ready`, with the answer next to the values read from its documents, unless a rule moves it
([below](#rules-on-the-answer)).

## Slow services

A service that needs longer than one call can answer `202 Accepted` with the address where its answer will
be: a `Location` header, or `"status_url"` in a JSON body. A relative address is read against the webhook's
address. smpldoc then:

- marks the job as waiting (`jobs` shows `[waiting on: approvals]`) and goes on with other jobs;
- checks the address with a `GET` after 10s, 30s, 1m, 2m, 5m, 10m, then every 15 minutes, or after the
  service's `Retry-After` (kept between 10 seconds and an hour);
- treats another `202`, or a busy or unreachable service, as "not yet" and checks again later;
- reads any other `2xx` as the answer, exactly like a direct one;
- gives up when the `wait=` time runs out (`HookTimedOut`), and applies the `on-fail` choice.

The status address **must be on the webhook's own host** (the same scheme, host and port). An answer
pointing anywhere else is refused (`HookBadAnswer`), so a service can never send smpldoc to an address you
did not name. A `202` without an address, or to a webhook with `wait=none`, is read like any other `2xx`. Each check carries `Smpldoc-Job` and, with a secret, a `Smpldoc-Signature` over `<unix time>.`
followed by the status address. After a restart, waiting jobs are checked at once, then on the same steps.

## Rules on the answer

A rule condition can read any value with `value.NAME`: one read from the documents (`value.invoice`) or
one kept from an answer (`value.approvals.status`).

```bash
python -m smpldoc rule-add acme "Approve invoices" send:approvals subject=invoice
python -m smpldoc rule-add acme "Approved" forward:accounts 'value.approvals.status=^approved$'
python -m smpldoc rule-add acme "Rejected" hold 'value.approvals.status=^rejected$'
```

When an answer arrives, only the rules with a condition on that webhook's answers (`value.approvals.…`) run,
so the rule that sent the job does not send it again. Their move is made with the answer, in one step:
`close`, `hold`, `review`, `forward:TARGET`, or `send:OTHER` to pass the job to the next webhook. Two
matching rules that disagree flag the job `[needs review]`, as for new mail. Two guards keep a chain short:
a rule cannot send the job back to the webhook that just answered, and after 10 answers a job is not sent on
again. Either guard leaves the job `ready` and says why in its history (`loop` or `limit`).

## When it fails

| What happened | Retried | Then |
|---|---|---|
| Not reachable, timed out, `408`, `425`, `429`, `5xx` | 3 tries with back-off | The `on-fail` choice |
| `4xx`, or a redirect (never followed) | No | The `on-fail` choice |
| Answer over 256 KB, or not a JSON object when keys are kept | No | The `on-fail` choice |
| A status address on another host, or not a usable address | No | The `on-fail` choice |
| No final answer within the `wait=` time | Checked back until then | The `on-fail` choice |
| The webhook was deleted | No | The job stays ready |

**When the service is away.** After it could not be reached for 3 jobs in a row, the webhook pauses for 5 minutes (`SD-HOOK-103`).
Jobs for it wait in the queue. Then one job tries, once: when the service answers, all of them follow by themselves, and when it
does not, the pause starts again and the job keeps its place. Only the first 3 jobs take the `on-fail` choice. Other webhooks carry on.

The job's error and history say which one happened (`HookUnreachable`, `HookRefused`, `HookBadAnswer`,
`HookTimedOut`, `NoSuchHook`). Nothing the service answered is stored apart from the kept keys. Every send, answer and
failure is a journal event, so it can be replayed ([ARCHITECTURE.md](ARCHITECTURE.md#the-journal)). The log says
`SD-HOOK-101` on each retry and `SD-HOOK-102` when it gives up ([ERRORS.md](ERRORS.md)), and
`/health` shows webhooks as their own part, `engine.send` ([OPERATIONS.md](OPERATIONS.md#health-per-part)).

## Safety

- Outbound only: smpldoc calls out and waits, or checks back. It opens no port for the answer.
- TLS is verified and redirects are never followed. Checks back go only to the webhook's own host.
- Only the addresses you named are called. Like every outbound call, mail, storage and plugins, it is
  one you configured ([SECURITY.md](../SECURITY.md)).
