# Run it yourself

How to run smpldoc-ce on one machine you control, with mail coming in through a relay. This is the
shortest path from nothing to a working container. For SES and a bucket in your own AWS account
instead of a relay, read [DEPLOY_AWS.md](DEPLOY_AWS.md).

**How finished this is:** the container, the relay link and the commands below are built and tested.
There is no published image yet, so step 2 builds it from this repository. Once the first release is
out, step 2 changes to pulling a signed image by its digest ([RELEASES.md](RELEASES.md)). There is no
web portal yet: you look at jobs with commands.

## What you need

- A machine with Docker and Docker Compose: a small cloud server, a home server, or your laptop.
  1 CPU and 1 GB of memory is enough. It needs outbound HTTPS only. No port is opened to the internet.
- A relay to pull mail from. Either:
  - the hosted relay at [smpldoc.com/start](https://smpldoc.com/start/): sign in, and it gives you an
    email address. It has a free plan, and its limits are shown on that page. Its address for step 1
    is `https://relay.smpldoc.com`.
  - or a relay you run yourself, using the open protocol in [RELAY_PROTOCOL.md](RELAY_PROTOCOL.md).

smpldoc-ce only ever talks to the relay you name in step 1, and to an SMTP server if you set one up
for forwarding.

## 1. Get the files and name your relay

```bash
git clone https://github.com/smpldoc/smpldoc-ce.git
cd smpldoc-ce
printf 'SMPLDOC_RELAY_URL=%s\n' https://relay.smpldoc.com > .env
```

`.env` is ignored by git. Put your own relay's address there instead if you run one.

## 2. Build the image

```bash
docker compose build
```

This takes a few minutes the first time. The image runs as a non-root user with a read-only
filesystem; `compose.yaml` keeps those settings, so leave them in place.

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

`check-config` says what is set and what is wrong without starting anything. The log shows a
`started` line, then a line each time it collects mail. On the hosted relay's free plan mail is
collected about once an hour, so a test email can take up to an hour to show up.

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
the portal's **Jobs** page, or from the command line:

```bash
docker compose run --rm smpldoc jobs <mailbox>
docker compose run --rm smpldoc job <mailbox> <job id>
```

`<mailbox>` is the part of your address before the `@`. Each job's documents are kept as bundles in
the data volume ([BUNDLE_FORMAT.md](BUNDLE_FORMAT.md)). To send jobs on to another address, set up
SMTP and forward targets ([ROUTING.md](ROUTING.md)).

## Keep it running

- **Updates:** `git pull`, then `docker compose build` and `docker compose up -d`. Nothing updates
  itself.
- **Backups:** everything is in the `smpldoc-data` volume. Back it up, or keep the journal and
  documents in a bucket instead (`SMPLDOC_STORAGE=s3` in [CONFIG.md](CONFIG.md)) so the machine holds
  nothing you need.
- **If it was down:** the relay keeps mail it has not handed out for a few days, and the container
  picks it up when it starts again. A job that was half done when the container stopped carries on
  ([DURABILITY.md](DURABILITY.md)).
- **Health:** `curl http://127.0.0.1:8080/healthz` on the machine itself.
- **Stop for good:** `docker compose down`. Add `-v` only if you also want to delete every job and
  document.

## Without linking

If you would rather manage the token yourself (for example in a secret store), put it in a file and
point `SMPLDOC_RELAY_TOKEN_FILE` at it instead of running `link`. See [CONFIG.md](CONFIG.md).
