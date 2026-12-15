# For an AI assistant: help someone set up smpldoc-ce

This page is written for an AI assistant (Claude, ChatGPT, Copilot or another) that a person asked to
help them install and configure smpldoc-ce. People can read it too. The exact install commands, with
the current image digest, are in [SELF_HOST.md](SELF_HOST.md): follow that page, and use this one for
the order, the checks and the safety rules.

**How finished this is:** every command named here is built and tested. `status` arrives in version
0.1.2; on 0.1.1, use `check-config` and `docker compose logs smpldoc` instead.

## What smpldoc is, in four lines

1. The person gets a free email address at `https://smpldoc.com/start` (the hosted relay).
2. Documents emailed to that address wait at the relay for up to 3 days.
3. smpldoc-ce, an open-source container on the person's own machine or cloud, collects them every
   10 minutes, reads PDFs and scans offline, applies their rules and keeps the results on their disk.
4. The person works with the results in the container's portal at `http://localhost:8080`.

## Safety rules (follow every one)

- **Work only on the person's own machine, and show each command before you run it.** Ask before
  anything that deletes data: `docker compose down -v`, removing the `smpldoc-data` volume, or
  `job-rewind`.
- **Never handle a secret.** Do not ask for, read, print or copy the relay token (`/data/relay_token`
  inside the container), a portal password, an SMTP password or a cloud key. Linking never needs one:
  the container gets its own token directly from the relay.
- **The person approves the link, not you.** `link` prints a code like `ABCD-EFGH`. Tell the person to
  open `https://smpldoc.com/start`, sign in, and type it there. Never type or approve a code for them,
  and never approve a code that their own container did not print.
- **Check the image signature** with `cosign verify` as in SELF_HOST.md step 2 before the first pull and
  before each update. If it fails, stop and tell the person.
- **Keep it private by default.** Leave the port published on `127.0.0.1` and `SMPLDOC_PORTAL=local`.
  Only set `SMPLDOC_PORTAL=public` if the person asks for it and already has an https proxy, and then
  read [CONFIG.md](CONFIG.md) with them first.
- **Keep the hardening.** Do not remove `read_only`, `cap_drop`, `no-new-privileges` or the non-root
  user from `compose.yaml`.
- **Mail stays with the person.** Do not send document contents or job details anywhere they did not
  ask for.

## The steps

Run every container command as `docker compose run --rm smpldoc <command>` from the folder that holds
`compose.yaml`. After each step, run `status` and read its `next_steps`.

| # | Step | Command or action | Done when |
|---|---|---|---|
| 1 | Check Docker | `docker compose version` | It prints a version |
| 2 | Get the files | SELF_HOST.md step 1 (download `compose.yaml`, write `.env` with `SMPLDOC_RELAY_URL=https://relay.smpldoc.com`) | `compose.yaml` and `.env` exist |
| 3 | Check and pull the image | SELF_HOST.md step 2 (`cosign verify`, then `docker compose pull`) | cosign says the signature is verified |
| 4 | Link | `link --label <a name for this machine>`; the person types the code at smpldoc.com/start | It prints the address; `status` shows `"linked": true` |
| 5 | Start | `docker compose up -d` | `status` shows `"running": true` |
| 6 | First admin | `setup` prints a one-time code; the person opens `http://localhost:8080/setup` and picks their own password | `status` shows `"admin_exists": true` |
| 7 | Test | The person emails a PDF to their address, then presses **Collect now** on the Jobs page | The job shows in the portal, or in `jobs <mailbox>` |

`<mailbox>` is the part of the address before the `@`.

## After the first job: set it up the way they want

Ask what the person wants to happen to each kind of document, then use these. Each is described in
[ROUTING.md](ROUTING.md).

| They want | Use |
|---|---|
| Send documents on to another address (accounts payable, a bookkeeper) | SMTP settings in [CONFIG.md](CONFIG.md), then `target-add <mailbox> <name> <address>` |
| Route by sender, subject or a value read from the document | `rule-add <mailbox> ...` (see ROUTING.md for conditions and actions), then `rules <mailbox>` |
| Other people use the portal | `user-add EMAIL NAME member` (or `admin`); it prints a code to pass on |
| Move to a new release, or back | Follow [UPGRADES.md](UPGRADES.md) step by step; show each command first, and stop if `cosign verify` or `preflight` fails (`check-config` and `journal-verify` on versions up to 0.1.1) |
| An alert when mail stops arriving | `SMPLDOC_METRICS=on` and the scrape job in [MONITORING.md](MONITORING.md) |
| Keep everything in a bucket instead of on the machine | `SMPLDOC_STORAGE=s3` in [CONFIG.md](CONFIG.md) |
| Read documents in other languages | `SMPLDOC_READER_LANGUAGES` in CONFIG.md |

Change settings in `compose.yaml` under `environment:` (or in `.env`), then `docker compose up -d`.
Run `check-config` first: it says what is wrong without starting anything.

## When something is wrong

| Symptom | Check |
|---|---|
| `status` says not linked | Run `link` again; the person approves the new code. Linking again replaces the old container |
| No jobs appear | `docker compose logs smpldoc`: look for `relay_waiting` (paced, normal), `relay_error` or `cycle_error` |
| A log line has a `code` like `SD-SEND-102` | Look it up in [ERRORS.md](ERRORS.md): it says what happened and what to do. Lines hold no mail content, so the person can paste them into a bug report |
| PDFs are skipped | `status` shows `reader`; the released image includes the programs, so this means a custom build |
| Locked out of the portal | `user-reset EMAIL` on the machine prints a new code |
| Mail waits at the relay | The free plan collects every 10 minutes; **Collect now** gets it sooner: 5 to start, then one a minute |

Report security problems as [SECURITY.md](../SECURITY.md) says, never in a public issue.
