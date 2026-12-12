# 0003: Portal access is set up from the machine, and closed until it is

- Status: accepted
- Date: 2026-12-12

## Context

The portal is the first part of smpldoc-ce that serves data over HTTP. People will run it on a
laptop, a home server and a public cloud machine, and some will publish its port by mistake. Its
first sign-in must not be a race: on a fresh install, whoever reaches the page first must not
become the administrator.

Inside a container, the app cannot tell a local request from a remote one: the image listens on all
interfaces, and the port mapping decides who can reach it. So "only from localhost" cannot be
enforced by looking at the network. What the operator does have, and an attacker does not, is
access to the machine: the terminal, `docker compose run`, the data volume.

## Options

- **a.** The first person to open the portal creates the administrator. Simple, and the race above.
- **b.** The administrator is created by a command on the machine, and the portal only signs in.
  Safe, but every new person needs the operator at a terminal.
- **c.** A command on the machine prints a one-time setup code. The portal's setup page works only
  with that code, and only while one is waiting. After that, the administrator invites people from
  the portal, and the machine can always take control back.

## Decision

**c.**

- **First run.** `python -m smpldoc setup` prints a one-time code to the terminal that ran it. The
  code is 120 random bits, lasts 30 minutes, works once, and is stored only as a hash. It is never
  written to the log. Until a code is waiting, `/setup` answers 404. Five wrong tries cancel the code.
- **One sign-in, two roles.** Everyone signs in on the same page. A **member** works with jobs: reads
  them and moves them (review, hold, close, reopen, reprocess, forward). An **admin** also manages
  people, forward targets and the relay link. The admin pages live under `/admin`.
- **People are invited.** An admin adds a person by email and role, and gets a one-time code to hand
  to them. The person sets their own password with it. No email is sent.
- **The machine always wins.** Commands on the machine list people, reset a password (a new
  one-time code), disable a person and end every session. Losing the only admin password is never
  fatal.
- **Closed unless the operator opens it.** `SMPLDOC_PORTAL` is `local` (default), `public` or `off`.
  - `local`: the portal answers only requests addressed to `localhost`, `127.0.0.1` or `[::1]`. A
    browser that reaches a mistakenly published port by IP or domain gets a page saying so, never a
    sign-in form, so no one types a password over plain HTTP.
  - `public`: needs `SMPLDOC_PUBLIC_URL` with `https://`, or the app refuses to start. Only requests
    for that host are answered. Cookies are `Secure` with the `__Host-` prefix, and HSTS is sent.
  - `off`: no portal routes at all; health checks only.
- **Sign-in is hard to attack.** Passwords are at least 12 characters, hashed with scrypt. Five
  wrong passwords for one email lock it for 15 minutes, and the answer never says whether the email
  exists. Sessions last 12 hours, are stored only as hashes, and every form carries a per-session
  token and is checked against the page's origin. Pages send a strict Content-Security-Policy and
  load nothing from anywhere else.
- **People and sessions live in `accounts.db` on the data folder,** not in the journal. They are
  access settings, not job history. With bucket storage, a new machine starts with no people: the
  operator runs `setup` again.

## Consequences

- A fresh install exposed to the internet by mistake shows nothing usable: no setup page without a
  code from the machine, and in the default `local` mode, no sign-in form at all.
- The operator needs a terminal once, at setup. After that, the admin works from the browser.
- A forgotten password is fixed from the machine, never by email, so there is no reset email to abuse.
- OIDC sign-in (Entra, Cognito, Okta, Clerk) comes later as a second way in. It will use the same
  roles and the same "the machine always wins" commands.
