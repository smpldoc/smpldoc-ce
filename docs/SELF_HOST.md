# Run it yourself

How to run smpldoc-ce on one machine you control, with mail coming in through a relay. This is the
shortest path from nothing to a working container. For SES and a bucket in your own AWS account
instead of a relay, read [DEPLOY_AWS.md](DEPLOY_AWS.md).

**How finished this is:** version 0.1.4 is released as a signed image. The container, the relay link,
the portal and the commands below are built and tested.

## What you need

- A machine with Docker and Docker Compose: a small cloud server, a home server, or your laptop.
  1 CPU and 1 GB of memory is enough. It needs outbound HTTPS only. No port is opened to the internet.
  Docker Desktop on Windows or a Mac works too; Apple Silicon Macs get the `arm64` image, which every
  release tests before it is announced.
- A relay to pull mail from. Either:
  - the hosted relay at [smpldoc.com/start](https://smpldoc.com/start/): sign in, and it gives you an
    email address. It has a free plan, and its limits are shown on that page. Its address for step 1
    is `https://relay.smpldoc.com`.
  - or a relay you run yourself, using the open protocol in [RELAY_PROTOCOL.md](RELAY_PROTOCOL.md).

smpldoc-ce only ever talks to the relay you name in step 1, and to an SMTP server if you set one up
for forwarding.

## 1. Get the compose file and name your relay

```bash
mkdir smpldoc && cd smpldoc
curl -fsSLO https://raw.githubusercontent.com/smpldoc/smpldoc-ce/main/compose.yaml
printf 'SMPLDOC_RELAY_URL=%s\n' https://relay.smpldoc.com > .env
```

Put your own relay's address in `.env` instead if you run one.

## 2. Check the image and pull it

`compose.yaml` names the 0.1.4 image by its digest, `sha256:a46b56240a25f246207c562f5d2fea787d84ccc4109d78d9f513860c4d551fa7`, so it can never change
under you. Check that the release workflow signed it, with
[cosign](https://docs.sigstore.dev/cosign/system_config/installation/) 3 or later (cosign 2 does not find the signature):

```bash
cosign verify ghcr.io/smpldoc/smpldoc-ce@sha256:a46b56240a25f246207c562f5d2fea787d84ccc4109d78d9f513860c4d551fa7 \
  --certificate-identity-regexp '^https://github.com/smpldoc/smpldoc-ce/.github/workflows/release.yml@refs/tags/v' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
docker compose pull
```

If the check fails, stop and [report it](../SECURITY.md#reporting-a-vulnerability). The image runs as
a non-root user with a read-only filesystem; `compose.yaml` keeps those settings, so leave them in
place. To build from source instead, see the comment in `compose.yaml`.

## 3. Link the container to your relay

```bash
docker compose run --rm smpldoc link --label my-server
```

It prints a short code such as `KQ7F-M2XD`. Open the relay's page (for the hosted relay,
[smpldoc.com/start](https://smpldoc.com/start/)), sign in, and type the code within 10 minutes. The
command then prints `linked: <your address>` and exits.

The relay hands the container its own token, which is saved on the data volume where only the
container's user can read it. You never see or copy it. Linking again gives a new token and cuts off
the old one, so run this again if you move to a new machine.

## 4. Start it

```bash
docker compose run --rm smpldoc check-config
docker compose up -d
docker compose logs -f smpldoc
```

`check-config` says what is set and what is wrong without starting anything. At any time,
`docker compose run --rm smpldoc status` (0.1.2 and later) prints what is set up and the next step as
JSON; it never prints a secret. An AI assistant helping you can use it too ([AI_SETUP.md](AI_SETUP.md)). The log shows a
`started` line, then a line each time it collects mail. On the hosted relay's free plan mail is
collected every 10 minutes. To see a test email sooner, press **Collect now** on the portal's Jobs page
(step 5): 5 to start, then one more each minute.

## 5. Open the portal

```bash
docker compose run --rm smpldoc setup
```

This prints a one-time code, good for 30 minutes. On the same machine, open
`http://localhost:8080/setup`, enter the code, and choose your email and a password (12 characters or
more). You are the first admin. Invite others from **People**, or with
`docker compose run --rm smpldoc user-add EMAIL NAME member`; each invite prints a code you pass on.

The portal answers only `localhost` by default, so nobody on the network can reach a sign-in page.
From another computer, use an SSH tunnel (`ssh -L 8080:127.0.0.1:8080 your-server`). To serve it on a
real domain, put an https proxy in front and set `SMPLDOC_PORTAL=public` and
`SMPLDOC_PUBLIC_URL=https://docs.example.com` ([CONFIG.md](CONFIG.md)). Locked out? Run
`user-reset EMAIL` on the machine; it always works.

## 6. Send a document and look at the job

Email a PDF, a scan or an image to the address from step 3. Once it has been collected it shows on
the portal's **Jobs** page. From 0.1.2, the search box there finds jobs by sender, subject, file name or a
value read from the document. From the command line:

```bash
docker compose run --rm smpldoc jobs <mailbox>
docker compose run --rm smpldoc job <mailbox> <job id>
```

`<mailbox>` is the part of your address before the `@`. Each job's documents are kept as bundles in
the data volume ([BUNDLE_FORMAT.md](BUNDLE_FORMAT.md)). To send jobs on to another address, set up
SMTP and forward targets ([ROUTING.md](ROUTING.md)).

## Keep it running

- **Updates:** nothing updates itself. For a new release, follow [UPGRADES.md](UPGRADES.md): save the
  digest you run now, check the new one as in step 2, put it in `compose.yaml`, pull, run
  `check-config` and `journal-verify` with it, then `docker compose up -d`. It also says how to roll back.
- **Backups:** everything is in the `smpldoc-data` volume. Back it up, or keep the journal and
  documents in a bucket instead (`SMPLDOC_STORAGE=s3` in [CONFIG.md](CONFIG.md)) so the machine holds
  nothing you need. How to back up, recover and move to another machine or cloud: [RECOVERY.md](RECOVERY.md).
- **If it was down:** the relay keeps mail it has not handed out for a few days, and the container
  picks it up when it starts again. A job that was half done when the container stopped carries on
  ([DURABILITY.md](DURABILITY.md)).
- **Health:** `curl http://127.0.0.1:8080/healthz` on the machine itself.
- **Monitoring** (0.1.2 and later): set `SMPLDOC_METRICS=on` and point Prometheus or Grafana Alloy at
  `http://127.0.0.1:8080/metrics`. Alert when the last collection is older than 30 minutes
  ([MONITORING.md](MONITORING.md)).
- **Stop for good:** `docker compose down`. Add `-v` only if you also want to delete every job and
  document.

## Without linking

If you would rather manage the token yourself (for example in a secret store), put it in a file and
point `SMPLDOC_RELAY_TOKEN_FILE` at it instead of running `link`. See [CONFIG.md](CONFIG.md).
