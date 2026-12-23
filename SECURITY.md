# Security policy

smpldoc handles other people's email and documents, so it is built to be easy to inspect and hard
to misuse. This page says what it will never do, how to check a release, and how to report a
problem.

The promises below are the rules every change must meet, and the checks that enforce them are
described under "How we enforce this". The container image is built, scanned and smoke-tested on every
pull request. Releases are signed and published only by the release workflow; check a release before
you run it ([docs/RELEASES.md](docs/RELEASES.md)).

## What smpldoc will never do

- **Send your documents to us.** Documents and extracted values stay in storage you own.
- **Send a document to an AI model on its own.** Reading happens inside the container. Only if you add an
  [`openrouter` plugin](docs/modules/openrouter.md), with your own key, are pages sent to the model you named.
- **Phone home.** No usage data, no analytics, no update check. The container makes no outbound
  call except to a service you configured (your mail source, your storage bucket, your mail server,
  a webhook or plugin you named).
- **Update itself.** You choose when to upgrade.
- **Open a port for mail.** Mail arrives because the container pulls it from a relay or a bucket.
- **Run code from a message.** Attachments and mail bodies are data. They are parsed, never
  executed, and are not opened by anything that runs commands.
- **Store long-lived cloud keys** where a platform role can be used instead.
- **Run as root.** The image runs as a non-root user with a read-only filesystem and no extra Linux
  capabilities.

## How to check a release

Each release publishes:

- a container image signed with Sigstore `cosign`, pinned by digest. There is no `latest` tag.
- an SBOM (CycloneDX) and a checksums file, each with a signature bundle,
- build provenance,
- release notes with the exact `cosign verify` command.

Verify the signature before you run an image. If it fails, do not run it, and tell us. The steps, and
what can and cannot publish a release, are in [docs/RELEASES.md](docs/RELEASES.md).

## How we enforce this

- Every GitHub Action is pinned to a full commit SHA, and every base image to a digest.
- The image build applies Debian's security fixes to the base image's own packages and installs
  only Poppler and Tesseract, which read PDFs and images. A test fails the build if anything
  else is installed. A release is therefore identified by its own signed digest, not rebuilt bit for bit.
- Workflows default to read-only permissions and never use `pull_request_target`.
- CI fails on a committed secret, a personal email address, an unpinned dependency source, or a
  download piped to a shell.
- Only the release workflow publishes, only from a version tag on a commit already on `main`, with
  no build cache and no stored secret. Version tags cannot be moved or deleted.
- Pull requests run a vulnerability scan on the image, and a release scans the tagged commit again.
- The image `compose.yaml` names is scanned again every week, because new vulnerabilities are found after a
  release. A fixable high or critical one means a patch release.
- The image is built once. It gets its version tag, and the release is announced, only after that same image,
  pulled by digest, passes the end-to-end test on both `linux/amd64` and `linux/arm64`.
- OpenSSF Scorecard runs weekly and its result is public.
- Dependency updates arrive in small, reviewed pull requests, at least a week after the version was
  published. Security updates arrive as soon as they are published.

## If it is exposed to the internet by mistake

Assume someone will publish the port by accident. The design limits what that costs:

- **Mail is pulled, never pushed.** There is no inbound mail port to attack.
- **Health checks say nothing.** `/healthz` and `/readyz` return `{"status":"ok"}` and nothing else:
  no version, no counts, no names.
- **The portal answers only localhost by default.** In `local` mode a browser that reaches the port
  by IP or domain gets a page saying so, never a sign-in form. `public` mode needs an https address
  and answers only that host ([decision 0003](docs/decisions/0003-portal-access.md)).
- **No first-come admin.** The first admin needs a one-time code that only a command on the machine
  prints. Until one is waiting, `/setup` does not exist. The code is never logged.
- **Sign-in is hard to attack.** scrypt passwords of 12 characters or more; five wrong tries lock an
  email for 15 minutes; the answer never says whether an email exists; sessions last 12 hours and are
  stored as hashes; every form has a per-session token and an origin check; a strict CSP; nothing is
  loaded from anywhere else.
- **The machine always wins.** `user-reset`, `user-disable` and `sessions-revoke` take control back
  without the portal.
- **Closed by default.** The app binds `127.0.0.1` unless told otherwise. Any route that serves data
  is *protected*, and a protected route answers 401 unless a sign-in check says yes. With no sign-in
  configured it always answers 401.
- **It refuses to start open.** If you bind a non-loopback address and any protected route has no
  sign-in configured, the app exits (code 3) with a message instead of serving.
- **It tests itself.** After starting, the app calls each protected route with no credentials and
  exits if any answers. This catches a wiring mistake in a future release.
- **Typos fail loudly.** An unknown `SMPLDOC_*` setting is an error, so a misspelt safe setting
  never silently falls back.
- **Secrets stay out of sight.** The relay token is read from a file (`SMPLDOC_RELAY_TOKEN_FILE`) or
  the environment, is never logged or printed, and is sent only to the configured relay. Logs and
  step events hold ids, counts and error class names, never document text.
- **The container is locked down:** non-root user, read-only root filesystem, all Linux
  capabilities dropped, no new privileges, memory and process limits, a private data directory
  (mode 700), log files capped at 30 MB, and the example compose file publishes the port on `127.0.0.1` only.
  The Kubernetes example does the same under the `restricted` Pod Security Standard, with no API token,
  a `ClusterIP` service only and a NetworkPolicy that lets nothing in ([DEPLOY_KUBERNETES.md](docs/DEPLOY_KUBERNETES.md)).

## If you read mail from S3 (Amazon SES)

- **No keys.** Use an ECS task role or an EC2 instance role. The container reads them from AWS's fixed
  link-local addresses (never from a setting), over IMDSv2 only, without following redirects.
- **Least privilege.** The stack's policy can list `inbox/`, read and delete in `inbox/`, and write to
  `processed/` and `quarantine/`. Nothing else.
- **Sender checks cannot be forged.** The verdict comes only from the topmost `Authentication-Results`
  header and only if it names SES. A header the sender wrote, or one lower down, is ignored.
- **Nothing is deleted outright**, and a listing that contains XML entity declarations is refused.

## Rules and forwarding

- **Forwarding goes only to named targets** an operator created. A rule or a command cannot name an
  arbitrary address, so a mistake or a hostile mail cannot send documents somewhere new.
- **Nothing from a mail can inject a header or an escape code.** Subjects, names and values are stripped of
  control characters before they go into an outgoing message or onto a terminal, and the SMTP client refuses
  a header that contains a line break.
- **SMTP needs TLS** (STARTTLS or implicit TLS, certificate and host name checked), and the password is sent
  only after TLS is up and never appears in an error. Plain text is allowed only to a server on this machine.
- **Rules cannot freeze the service.** Risky patterns are refused when saved, and evaluation runs in a
  separate process with a two-second limit.
- **A job is never lost to a rule or a mail-out problem:** it stays `ready` with the reason recorded.

## Reading PDFs and images

Documents are untrusted input, and Poppler and Tesseract are programs written in C. So:

- **The file's kind comes from its first bytes**, never from its name or the sender's content type.
- **Each file is read by a separate program**, never through a shell, with a clean environment, a time
  limit, and memory, CPU and file-size limits set before it starts. One PDF page is drawn at a time, never
  more than 5000 pixels on its long side, and the page count is checked first.
- **Input sits in a private scratch folder** (mode 700, under the data folder) that is removed after each read.
- **A file that cannot be read is skipped with a short code** (`unreadable`, `timeout`, ...). It never fails
  the job, and nothing from the document reaches a log or an error.
- **Nothing is sent anywhere.** Both programs run offline. A CI job reads real PDFs and images inside the
  built image, with the same hardening flags the image runs with.

## Design limits you should know

- A single container cannot wall one internal component off from another the way separate
  services can. A flaw in Poppler or Tesseract would run as the container's own user, with its data. The code keeps those boundaries instead, and a build check fails if domain code
  imports a cloud library or an adapter.
- The portal answers only localhost by default. If you set `SMPLDOC_PORTAL=public`, you are responsible
  for the proxy, its TLS certificate and who can reach it. Consider a VPN or an access proxy in front.

## Supported versions

Security fixes are made on the `main` branch and included in the next release. Run the latest
version.

## Reporting a vulnerability

Please do not report security vulnerabilities through public issues, discussions, or pull
requests.

Report them privately through GitHub:
**[Report a vulnerability](https://github.com/smpldoc/smpldoc-ce/security/advisories/new)**
(the **Security** tab, then **Report a vulnerability**).

Please include:

- A description of the issue and its impact.
- Steps to reproduce, or a proof of concept.
- The affected version or commit.

## What to expect

- We aim to acknowledge reports within 3 business days.
- We'll keep you updated while we investigate and fix the issue.
- We'll coordinate a disclosure date with you and credit you in the advisory, unless you'd rather
  stay anonymous.

Please give us reasonable time to release a fix before disclosing publicly.
