# Relay protocol (v1 draft)

How the container pulls mail from a relay. The relay can be the hosted service or anything that
speaks this protocol, so anyone can run their own. The client is `smpldoc/adapters/relay_pull.py`;
`tests/fake_relay.py` is a minimal server, and the shared `MailIn` contract tests pin the behaviour.

## Why pull

The container only makes outbound requests. It opens no inbound port for mail, so a container that
is exposed to the internet by mistake still has no mail endpoint to attack.

## Rules for the client

- The relay URL must be `https`. Plain `http` is accepted only for loopback, for local tests.
- Every request carries `Authorization: Bearer <token>`. The token is sent to the configured relay
  only. Redirects are never followed, so the token cannot be forwarded elsewhere.
- Responses are size-capped (25 MB for a raw message by default) and every request has a timeout.
- The relay's verdict is one of `pass`, `fail`, `unknown`. Anything else is read as `unknown`.
  Anything that is not `pass` is held, never extracted.

## Calls

| Call | Meaning | Answer |
|---|---|---|
| `GET /v1/messages?limit=N&lease=S` | Hand out up to N (1 to 100) messages and hide them for S seconds | `200 {"messages":[{"id","receipt","sender","recipient","verdict","size"}],"waiting":W}`. `waiting` (optional) is how many emails are still at the relay; the container shows it on `/metrics` |
| `GET /v1/messages?limit=N&lease=S&collect=now` | The same, sooner than the pace allows, when a person asks | `200` as above plus `"collect_now":{"remaining":R}`, or `429` with `Retry-After` when used up |
| `GET /v1/messages/{receipt}/raw` | The exact raw message | `200 message/rfc822` bytes |
| `POST /v1/messages/{receipt}/ack` | Done with it. The relay deletes it | `204` |
| `POST /v1/messages/{receipt}/nack` | Give it back to be delivered again | `204` |

`429` with `Retry-After: SECONDS` on `GET /v1/messages` means "too soon": the relay paces collection
(the hosted free tier allows one collection every 10 minutes, up to 100 messages). The container waits
that long (at most 65 minutes) and stays healthy; reading, acking and giving back are never paced.

`collect=now` is sent only when a person presses **Collect now** in the portal. The hosted relay allows
5 to start, then one more each minute, and never saves more than 5. If the paced collection is due
anyway, nothing is spent. A relay that does not know `collect=now` simply ignores it.

## Health report

Off unless the operator sets `SMPLDOC_RELAY_HEALTH=on` (`smpldoc/relay_health.py`). Then, when the
container starts and at most every 10 minutes after, it sends the relay it already collects from, with the
same token, the state of each part from `/health` ([MONITORING.md](MONITORING.md#health-per-part)):

| Call | Meaning | Answer |
|---|---|---|
| `POST /v1/health {"version","parts":{"engine.deliver":{"status":"degraded","code":"SD-SEND-101"},...}}` | Which parts work now | `204`. A relay that does not know the call answers `404`; the container logs it and carries on |

Part names, states (`ok`, `unknown`, `off`, `degraded`, `down`) and codes only: never a job, a company, an
address, a time or an error message. A report that fails is logged by class (`engine.health_report`) and
tried again at the next turn; it never marks a part. The hosted relay keeps only the latest report and
shows a broken part on the person's account page, with a link to its code in [ERRORS.md](ERRORS.md).

## Linking a container

A container gets its token by pairing, not by a person copying it:

| Call | Meaning | Answer |
|---|---|---|
| `POST /v1/link {"label"}` | Start linking. No token needed | `200 {"user_code","device_code","expires_in","interval","verify_url"}` |
| `POST /v1/link/token {"device_code"}` | Ask whether a person approved the code, no faster than `interval` | `428` waiting, `429` slow down, `410` expired or used, `200 {"token","address","pull_url"}` |

The container shows `user_code` and `verify_url`; a signed-in person types the code there. The
`device_code` never leaves the container. `python -m smpldoc link` does this and saves the token to
`<data dir>/relay_token` (mode 600), which is used when no token setting is given. Linking again
replaces the token, so the previous container stops working.

`401` or `403` means the token is wrong. An unacked message comes back after its lease runs out,
so a crash never loses mail. Receipts are opaque and URL-quoted by the client.

## What the hosted relay adds (private service, not in this repo)

Email Routing catch-all, a per-company queue, sign-up, and a free tier: one issued address, 5,000
emails a month, up to 1,000 waiting, held 3 days. Over the monthly limit, mail is rejected at receive
time; when the queue is full, the sender is told to retry later. The relay keeps a message only until it is acked or
its retention window passes.
