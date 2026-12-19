# Run it yourself

How to run smpldoc-ce on one machine you control, with mail coming in through a relay. This is the
shortest path from nothing to a working container. For SES and a bucket in your own AWS account
instead of a relay, read [DEPLOY_AWS.md](DEPLOY_AWS.md).

## What you need

- A machine with Docker and Docker Compose: a small cloud server, a home server, or your laptop.
  1 CPU and 1 GB of memory is enough. It needs outbound HTTPS only. No port is opened to the internet.
  Docker Desktop on Windows or a Mac works too; Apple Silicon Macs get the `arm64` image, which every
  release tests before it is announced.
- A relay to pull mail from. Either:
  - the hosted relay at [smpldoc.com/start](https://smpldoc.com/start/): sign in, and it gives you an
    email address, and shows its limits. Its address for step 1 is `https://relay.smpldoc.com`.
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

`compose.yaml` names the 0.1.5 image by its digest, `sha256:931a77c422246b6eeeed71198d471f5b0235227aaa59915830a9fde3d2b20a59`, so it can never change
under you. Check that the release workflow signed it, with
[cosign](https://docs.sigstore.dev/cosign/system_config/installation/) 3 or later (cosign 2 does not find the signature):

```bash
cosign verify ghcr.io/smpldoc/smpldoc-ce@sha256:931a77c422246b6eeeed71198d471f5b0235227aaa59915830a9fde3d2b20a59 \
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
[smpldoc.com/start](https://smpldoc.com/start/)), sign in, and type the code before it expires (the
command says when). The command then prints `linked: <your address>` and exits.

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
`docker compose run --rm smpldoc status` prints what is set up and the next step as JSON; it never
prints a secret. An AI assistant helping you can use it too ([AI_SETUP.md](AI_SETUP.md)). The log shows
a `started` line, then a line each time it collects mail. The relay sets how often that is. To see a
test email sooner, press **Collect now** on the portal's Jobs page (step 5).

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
the portal's **Jobs** page. The search box there finds jobs by sender, subject, file name or a value
read from the document. From the command line:

```bash
docker compose run --rm smpldoc jobs <mailbox>
docker compose run --rm smpldoc job <mailbox> <job id>
```

`<mailbox>` is the part of your address before the `@`. Each job's documents are kept as bundles in
the data volume ([BUNDLE_FORMAT.md](BUNDLE_FORMAT.md)). To send jobs on to another address, set up
SMTP and forward targets ([ROUTING.md](ROUTING.md)).

## Keep it running

- **Updates:** nothing updates itself. For a new release, follow [UPGRADES.md](UPGRADES.md): save the
  digest you run now, check the new one as in step 2, put it in `compose.yaml`, pull, run `preflight`
  with it, then `docker compose up -d`. It also says how to roll back.
- **Backups:** everything is in the `smpldoc-data` volume. Back it up, or keep the journal and
  documents in a bucket instead (`SMPLDOC_STORAGE=s3` in [CONFIG.md](CONFIG.md)) so the machine holds
  nothing you need. How to back up, recover and move to another machine or cloud: [RECOVERY.md](RECOVERY.md).
- **If it was down:** the relay keeps mail it has not handed out, and the container picks it up when
  it starts again. A job that was half done when the container stopped carries on
  ([ARCHITECTURE.md](ARCHITECTURE.md#the-journal)).
- **Health:** `curl http://127.0.0.1:8080/health` on the machine itself shows each part.
- **Monitoring:** set `SMPLDOC_METRICS=on` and point Prometheus or Grafana Alloy at
  `http://127.0.0.1:8080/metrics`. Alert when the last collection is too old
  ([OPERATIONS.md](OPERATIONS.md#alerts)).
- **Stop for good:** `docker compose down`. Add `-v` only if you also want to delete every job and
  document.

## Without linking

If you would rather manage the token yourself (for example in a secret store), put it in a file and
point `SMPLDOC_RELAY_TOKEN_FILE` at it instead of running `link`. See [CONFIG.md](CONFIG.md).
