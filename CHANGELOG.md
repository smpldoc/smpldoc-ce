# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **The company, date, total and number of an invoice or receipt are found wherever they are printed**: under a heading,
  in a box, or far to the right of their label, as `company`, `date`, `total` and the document's number. Each is weighed
  from the whole page: a total against the subtotal and tax, the lines above it and what was paid; the company against
  the buyer, a slogan and a stamp. When two answers are about as likely, the value is left out. US dates are assumed
  (`docs/BUNDLE_FORMAT.md`, `docs/TYPES.md`).
- **A line such as `Amount due: 7.66` keeps its name only where it agrees with the value reasoned from the page.** The
  values beside known labels are the ones that are no company, date, total or number of the document.

### Changed

- **Photos and scans are read several times.** A page in pixels is drawn at the size Tesseract reads best, turned upright
  when it lies on its side, upside down or leaning, and read up to seven ways; the readings are put together word by
  word, and a doubtful digit is settled by what the page adds up to. A scanned page takes about 6 seconds on one core
  and a photo about 4; all the readings of one page share the time limit one reading had, and a clean page that two
  readings agree on is read no more.
- **A TIFF is read like a scan**, page by page, when it is one a scanner or a fax service writes (strips that are plain
  or packed by PackBits, LZW, Deflate or fax group 4).
- The example `compose.yaml`, the Kubernetes example, the README and the self-hosting and release guides run the
  signed 0.3.1 image by its digest.

## [0.3.1] - 2026-12-30

### Added

- **One answer on `/health`**: `working`, or `needs repair` with each part, what happened and what to do (`docs/OPERATIONS.md`,
  "One answer"). The container proves it with a sample document of its own, which goes from an email to a result every 30 minutes
  and never shows as a job. A stopped reader or a full disk is named without waiting for mail. With bucket storage it
  writes one small object, `check/sample`.
- **A relay that fails now and then is said** (`SD-MAIL-106`), also when a collection in between worked.
- **Workflows** (`docs/WORKFLOWS.md`): a file that takes a document through up to 5 steps, such as write it to a bucket, ask another app, then
  forward it. Saving names each mistake by step and line, **Try it** runs the whole workflow on a sample and sends nothing, and a file moves
  from one container to another without its keys. Workflows need feature level 5 (`docs/UPGRADES.md`).
- **System health in the portal**, for admins: the answer on top, then each part with what to do, and **Check now**.
- **A Grafana dashboard and guide** (`docs/GRAFANA.md`), and one number to alert on, `smpldoc_healthy`.
- **An AI app can ask "is smpldoc healthy?"** with a fourth read-only tool, `system_health` (`docs/ASK_AI.md`).

### Removed

- **Health is no longer sent to the relay.** `SMPLDOC_RELAY_HEALTH` does nothing now, so nothing about your container shows on
  smpldoc.com. A container that still has it starts as before; remove the setting when you can.

### Changed

- A notice with a long name in it, such as the file paths of a dry run, wraps on a phone.
- **Up to 100 emails a collection**, instead of 10 (`SMPLDOC_BATCH`). What a machine cannot begin within 4 minutes is handed back and comes
  first in the next collection.
- **A webhook whose service is away pauses, and its jobs wait** (`SD-HOOK-103`). They go out by themselves when it answers again.
- **Uploads go on beside the other work.** Mail is collected and read while a slow bucket takes its time.
- **Several emails at once.** While one email is worked on, the next ones are fetched from the relay and their documents
  read beside it. How many fits the container's processors and memory by itself; `SMPLDOC_PARALLEL` sets it by hand. Jobs keep
  their order and show the same steps (`docs/OPERATIONS.md`, "Several emails at once").
- The example `compose.yaml`, the Kubernetes example, the README and the self-hosting and release guides run the
  signed 0.2.2 image by its digest.
- `docs/RELAY_PROTOCOL.md` says that each request names the container's version, what the hosted relay does with it,
  and that a relay may slow a client down.

## [0.2.2] - 2026-12-27

### Fixed

- **A sender is trusted only for their own domain.** Mail counts as checked when DKIM or SPF passed for the domain of the
  sender the job shows. A pass for any other domain leaves the job held (`docs/DEPLOY_AWS.md`, "How mail is treated").
- **An email or a document is taken whole or not at all.** One that is cut off on the way, from the relay or a bucket, is
  not acknowledged and is asked for again.
- **A document is on the disk before the container says it has it**, so a power cut leaves the whole file. Each file is
  checked when it is read, and storing the same document again puts a damaged one right.
- **A slow bucket never holds up mail.** A watch that takes longer than 5 seconds goes on beside the other work.
- **A watch takes every file of a folder of any length**, 10,000 at a time (`docs/modules/s3.md`).
- **A value printed as `Name: value` is given once**, under the name on the page.
- The Jobs page keeps its words and buttons whole on every screen width.

### Changed

- The foot of the portal names the version you run and links to its notes on smpldoc.com.
- The example `compose.yaml`, the Kubernetes example, the README and the self-hosting and release guides run the
  signed 0.2.1 image by its digest.

## [0.2.1] - 2026-12-26

### Added

- **Every document gets a type as it is read** (`docs/TYPES.md`): `bill`, `receipt`, `statement`, `order`, `delivery`, `contract`,
  `resume`, `identity`, or `document` for the rest. Add **your own tags**, found by the words always printed on a document. Rules
  can use both.
- **Values from invoices laid out in columns**, with the value beside or under its label, and the shop, date and total of a
  receipt. A bill or a receipt with no total says so. Word files and emails that have only an HTML version are read too.
- **Folders** (`docs/FOLDERS.md`) for clients, teams or job openings, filled by a +tag on your address, by sender or by type, with
  a count of what waits. A folder can be private to the people you list.
- **The document stands beside its values** in the portal, page by page, and a person can put a value right. Download it as it
  came, or a scan as a searchable PDF.
- **Upload** documents in the portal, from a computer or a phone, and **Forward** or **Close** them from the list in one press.
- **Search the full text** of every document, and let **an AI app on the same machine** search and read them, read only
  (`docs/ASK_AI.md`). Run `reindex` once after upgrading to add older documents.
- **Automations and webhooks are set up in the portal.** A webhook can receive the files themselves, and an email can say when a
  document is held.

### Changed

- The third number of a version is for fixes and additions; the second is for a larger step (`docs/RELEASES.md`, "Versions").
- A TIFF is forwarded as a searchable PDF. The original is kept as it came.
- A new data folder starts at the highest feature level (`docs/UPGRADES.md`). Tags, folders and the held notice need level 4.
- The example `compose.yaml`, the Kubernetes example, the README and the self-hosting and release guides run the
  signed 0.2.0 image by its digest.

## [0.2.0] - 2026-12-26

### Added

- **An AI model of your choice as a second reader** (`docs/modules/openrouter.md`), with your own OpenRouter key. Off until
  you add the `openrouter` plugin. **Read** asks it for your fields when a document could not be read, and the job waits for a
  person unless you say otherwise. It fills in a fixed form, and every value is checked against the line it says it copied, so
  half a name or a chatty answer is refused. A value that is not among the words found on the page makes the job wait.
- **Compare**, in the same plugin: about 1 in 100, 1 in 10 or 1 in 2 jobs that were read well also go to the model, and the
  portal, the job's history and `/metrics` show where the two readers differ. It never changes a job.
- **Every problem is a number you can alert on.** `/metrics` counts each warning and error by its code
  (`smpldoc_problems_total`) and each PDF and image by whether it could be read (`smpldoc_documents_total`), all from
  `0` at the start. Ready-made alert rules are in `deploy/monitoring/smpldoc-rules.yaml` (`docs/OPERATIONS.md`, "Alerts").
- **`/health` and the portal say when many documents cannot be read** (`SD-READ-104`): at least 5 of the last 20.
  Each one is logged with its reason (`SD-READ-103`).
- **As-built pages for every feature** (`docs/as-built/`): what it does, how it is built, its limits, and the tests that are
  expected to prove it. The tests fail when a page, a version or a named test is out of step.
- **`docs/EVENTS.md` explains every event in the log**, so a person or an AI assistant can read a log on its own.

### Fixed

- **`link` says so when the address is not a relay's.** An address that answers with a web page gives a plain message
  and exit code 1.
- **An email is never blamed for the relay going away.** However often the connection drops while an email is fetched or
  acknowledged, it gets no strike and becomes one normal job (`docs/OPERATIONS.md`, "Self-healing").
- **Watched folders are read while the relay or the inbox bucket cannot be reached.** Their files become jobs as usual,
  and mail is tried again as always (`docs/PLUGINS.md`).
- **A plugin call uses at most 256 MB of memory**, half of the example container. The limit, and the size of an upload,
  grow with `SMPLDOC_MAX_MESSAGE_BYTES`.
- **A watch in trouble pauses alone, whatever the trouble is.** A plugin process the machine has no room to start, or
  any other error around a call, counts as a failed call of that action (`SD-PLUG-101`, then `SD-PLUG-102`), while mail
  and the other plugins carry on.
- **`SMPLDOC_MAX_MESSAGE_BYTES` limits files, not the folder's listing**, so a small limit works with a full folder.

### Changed

- **The portal has the look of smpldoc.com**: the same type, green keys for buttons, chips for tabs, and a job's history
  drawn as one line of steps. Every page, button and command works as before. The title font comes with the container
  and is served by the portal, so nothing is loaded from anywhere else.
- **Keyboard users can skip the portal's header**: the first Tab on every page is a link to its content.
- The example `compose.yaml`, the Kubernetes example, the README and the self-hosting and release guides run the
  signed 0.1.6 image by its digest.
- **The version number says what a release holds**: the third number is bug fixes, the second is new features
  (`docs/RELEASES.md`, "Versions").

## [0.1.6] - 2026-12-23

### Added

- **A job held for its sender says so on its page**: the sender could not be verified, so a person checks it.
- **`SD-MAIL-105`: the inbox bucket refused the container's credentials, or it has none.** Other trouble reaching
  the inbox bucket is logged as `SD-MAIL-101`, like trouble reaching the relay (`docs/ERRORS.md`).
- **A Put `files` pattern is matched under the same 2-second limit as rules.** One that takes longer holds the job
  with `PatternTimedOut` (`docs/modules/s3.md`).
- **The engine waits out a storage outage.** When the disk is full, or the storage bucket refuses or does not
  answer, mail goes back to its source and jobs wait without a strike, `/health` shows `engine.storage` as
  `down` with the code `SD-STORE-106`, and everything carries on by itself once writes work again
  (`docs/OPERATIONS.md`, "Storage that stops taking writes").
- **Reprocessing a set-aside email reads the original in full**, as a new job, held unless its sender was
  trusted (`docs/OPERATIONS.md`, "A job that keeps breaking").
- **Every plugin setup passes one full check before it is saved and again each time before it runs**: its shape,
  hidden characters, patterns, address and key files. One that does not pass is refused with the reason
  (`docs/PLUGINS.md`, "Checked before it runs"). A scan in the tests keeps the module code to a short list of
  imports.

### Changed

- **`preflight` names the feature level the data folder is at**, and its `feature_level` check fails when the
  database is at a level above what the image reads (`docs/UPGRADES.md`, "Feature level").
- **A watched file becomes the same email, byte for byte, each time it is fetched**, so its original is
  stored once however often it is tried.
- **A watch reports reading and listing apart.** `plugin-test` reads one file as well as listing the folder, and
  a watch whose files cannot be read shows as broken with `SD-PLUG-102`, while new files are still tried.
- **`/health` shows `engine.plugins` as `ok` only when no plugin is in trouble**, and names a refused setup for
  as long as it is refused. A setup added again under the same name runs at once.
- **The portal names a setting filled in under an action that is off**, and keeps what was typed.
- **A job page with no values says so in a plain sentence** that screen readers read as text.
- **Command boxes in the portal scroll with the keyboard** on a narrow screen.
- **Plugins are modules with actions.** `s3-watch` and `s3-put` are now one module, `s3`, with two actions
  you switch on: `actions=watch`, `actions=put` or `actions=watch,put`. The bucket's settings are asked
  once; each action's own settings carry its name (`watch.folder`, `put.path`). Each action runs, fails and
  pauses on its own, so a broken **Put** leaves **Watch** running; `plugins COMPANY`, the portal and
  `plugin-test` show and check each action. The portal shows one form per module with a switch per action.
  Setups and export files from 0.1.4 and 0.1.5 are read as `s3` with that one action
  (`docs/modules/s3.md`, `docs/PLUGINS.md`).
- **`provider` for the `s3` module.** Pick the service by name, `aws`, `r2` (Cloudflare R2), `gcs` (Google
  Cloud Storage and Firebase Storage), `spaces` (DigitalOcean Spaces), `b2` (Backblaze B2), `wasabi` or
  `minio`, and the module works out its address; `region` is optional where the service needs none. Setups
  with `endpoint` alone work as before (`docs/modules/s3.md`, "Providers").
- **Feature level 3**: one plugin with more than one action. Below it, a plugin with one action is saved the
  way 0.1.5 reads it, so rolling back stays safe (`docs/UPGRADES.md`, "Feature level").
- **The image that was tested is the image that is released.** `_manual:release` builds the image once and pushes
  it as `<version>-candidate`. After every check passes on `linux/amd64` and `linux/arm64`, a second step
  gives the same digest the version tag. The commands to verify a release are the same
  (`docs/RELEASES.md`, "How a release is made").
- The example `compose.yaml`, the Kubernetes example, the README and the self-hosting and release guides run
  the signed 0.1.5 image by its digest.

### Documentation

- The AWS guide names the checks CI runs on the CloudFormation templates: `tests/test_cloudformation.py`
  and `tests/test_storage_template.py`.
- The recovery and settings guides say which storage providers keep object versions, and that on
  Cloudflare R2 a second copy is what brings back a deleted file.
- `tests/test_doc_claims.py` checks that every CI check a doc names is one a workflow runs, and that
  versioning advice covers R2.
- The feature register (`smpldoc/features.json`) lists each feature's version, description and files.

## [0.1.5] - 2026-12-18

### Added

- **A pull request text check** (`scripts/check_pr_text.py`, run by CI on pull requests): the title, description
  and commit messages must not carry a secret, a private chat or session link, a personal address, or a
  `Co-Authored-By:` or `Claude-Session:` trailer, because a squash merge copies them into `main`. The secret
  check (here and in `scripts/check_repo.py`) also knows Stripe, Clerk, Google, npm, PyPI, GitLab, Docker Hub,
  Anthropic, OpenAI, SendGrid and Slack webhook key shapes.

- **`SMPLDOC_RELAY_HEALTH=on`**, off by default: the container tells the relay it collects from which of its
  parts work, at start and at most every 10 minutes, with the same token. Each part's name, state and error
  code from `/health`, never a job, a company, an address or a message. The hosted relay shows a broken part
  on the account page with a link to the fix. Relay only; a failed report is logged and never stops the
  container (`docs/RELAY_PROTOCOL.md`, "Health report").

- **A Cloudflare guide** (`docs/DEPLOY_CLOUDFLARE.md`): take mail in through the relay, keep the journal,
  originals and bundles in an R2 bucket, and open the portal on your own domain through Cloudflare Tunnel
  with Cloudflare Access in front, with no open port. It also says why the engine itself does not run on
  Cloudflare Workers or Containers.
- **`s3-put`**, an upload plugin kind (`docs/PLUGINS.md`): a rule's `send` move (or a person) sends a job to it, and it writes
  the job's files, and its values as `values.json` if you like, to an S3-compatible bucket at a path built
  from `{company}`, `{job}`, `{date}`, `{file}`, `{value.NAME}` and other placeholders. Every placeholder is
  cleaned to a safe path piece, and the plugin writes nothing outside the template's fixed start. The job
  gets `<plugin>.files` for rules to read next; a failure holds it. A webhook and an upload plugin never
  share a name in a mailbox.

### Changed

- **The relay sets the pace; the container no longer assumes one.** The portal's Collect now line and the
  `load` command used a fixed collection pace and allowance. Now the container notes the pace the relay
  keeps, from its `429` answers, in `relay-pace.json` in the data folder (a number and a time only). The
  portal shows that pace, or "Your relay sets how often mail is collected." until it has seen one, and
  `load` uses it, or says plainly that the relay's pace is not known yet.
- **CI tests on Python 3.15**, the Python the image has shipped since 0.1.2, and runs the whole unit suite
  inside the built image as well, before a pull request merges and before a release publishes. The release
  check also lints and keeps the coverage floor, like a pull request. Dependabot no longer proposes a new
  Python minor or major version for the base image; that change is made on purpose.
- The base image is the same official Python image, by the same digest, pulled from Amazon ECR Public
  (`public.ecr.aws/docker/library/python`) instead of Docker Hub, and the Kubernetes check pins its kind node
  image by digest from Google's public Docker Hub mirror. Neither needs a login.
- The example `compose.yaml`, the Kubernetes example, the README and the self-hosting and release guides run
  the signed 0.1.4 image by its digest. Docs that said "the release after 0.1.3" now name 0.1.4.

### Removed

- The optional Docker Hub login in `_auto:deploy` and its decision record (0007). CI reads no secret.

### Documentation

- The docs are shorter and describe only what is built. Logging, monitoring, self-healing and scaling
  are one page, `docs/OPERATIONS.md`; the journal is a section of `docs/ARCHITECTURE.md`. The roadmap,
  the feature list, the portal design notes and three internal decision records are removed: the
  README has a short "What's next", each feature's status and one-line description are in
  `smpldoc/features.json`, and the brand rules are in `CONTRIBUTING.md`. The hosted relay's limits are
  shown at smpldoc.com/start instead of in these pages. The docs name Python 3.15. Comments in the code
  and tests that linked the merged pages point to the new ones (patch versions for those features).

## [0.1.4] - 2026-12-16

### Added

- **`deploy/aws/storage.yaml`**: a CloudFormation template for `SMPLDOC_STORAGE=s3`. It makes a private,
  encrypted, versioned bucket kept when the stack is deleted, a policy that can list, read and write under
  one folder and never delete, an EC2 instance profile and an ECS task role that use it, and an output
  with the four settings. No access key is made. `docs/DEPLOY_AWS.md` shows how to use it.

- **Plugins** (`docs/PLUGINS.md`). A management layer for typed setups of kinds that ship in the image:
  `plugin-kinds`, `plugin-add`, `plugins`, `plugin-test`, `plugin-delete`, `plugin-import` and
  `plugin-export`. Every setup is checked against its kind's settings before it is saved or run, and a
  typo or a wrong type is refused with the reason. Each call into a plugin runs in its own short-lived
  process with a time and memory limit; three failures in a row pause that plugin for 15 minutes
  (`SD-PLUG-101`, `SD-PLUG-102`), a setup this version refuses is never run (`SD-PLUG-103`), and
  `/health` shows the new part `engine.plugins`. Mail, jobs and other plugins carry on. Plugins are
  journal events at **feature level 2**: run `feature-level raise` (after a backup) to use them.
- **Admin → Plugins** in the portal: list each mailbox's plugins with their state, test, add (a form
  built from the kind's settings), delete, export to a file and import from one, with the same checks
  as the commands. Below feature level 2 it says how to turn plugins on.
- **`s3-watch`**, the first plugin kind: watch a folder of an S3-compatible bucket (AWS S3, Cloudflare
  R2, MinIO, Backblaze B2, Wasabi) and make a job of each new file whose name matches a pattern. Read
  only. Rules can tell its jobs apart by `from` (the plugin) and `subject` (the file's path).
- `storage-copy --to s3|folder` moves the journal, documents and bundles from the data folder into a
  bucket, or back, so an install can start on one machine and move to a bucket later, or leave a cloud.
  It checks the journal before and after, writes the journal last and create-only, never changes the
  source, and refuses a running container or a target that already has a journal (`docs/RECOVERY.md`).
- `SMPLDOC_STORAGE_REGION=auto`, the region Cloudflare R2's own docs give, is accepted when
  `SMPLDOC_STORAGE_ENDPOINT` is set. `us-east-1` still works for R2.

- **`docs/IDENTITY.md`**: how the container proves who it is to the relay, buckets, mail servers and
  webhooks; the exact access policy for bucket storage and for mail in; a token for one R2 bucket, a
  MinIO user and an IAM user; secrets on Docker Compose, Kubernetes and ECS; and what is not built yet.
  A test keeps its policies equal to what the code and the AWS template use.

- **S3 keys from a file.** `AWS_SHARED_CREDENTIALS_FILE` names a key file in the AWS credentials format
  (profile `AWS_PROFILE`, default `default`), so a Cloudflare R2 or MinIO key, or an AWS key used from
  outside AWS, can be a Docker or Kubernetes secret instead of an environment variable. Only static keys
  are read: a profile that would run a command, assume a role or sign in is refused, `~/.aws` is never
  read unless named, and no error quotes the file. Roles stay the preferred way on AWS (`docs/CONFIG.md`).

- **Self-healing.** The container now gets itself out of four kinds of trouble on its own
  (`docs/RESILIENCE.md`, which also shows what runs inside the container):
  - Mail over `SMPLDOC_MAX_MESSAGE_BYTES` is no longer fetched again every cycle until the relay drops
    it. It is refused once, acknowledged, and shows as a failed job, `TooLarge` (`SD-MAIL-103`).
  - One job, forward or webhook call that breaks on an unexpected error no longer stops the rest of the
    cycle (`SD-RUN-102`). After three broken tries, counted across crashes and restarts in
    `strikes.json`, it is set aside for a person (`SD-RUN-103`, `Quarantined`).
  - A watchdog ends the process when the busy engine makes no progress for `SMPLDOC_HANG_SECONDS`
    (default 30 minutes), so the restart policy starts it again and the journal resumes the work
    (`SD-RUN-104`, exit code 70).
  - Forwards and webhook calls queued with nothing done for `SMPLDOC_STALL_MINUTES` (default 60) are
    reported (`SD-RUN-105`), and `/health` shows the new part `engine.flow` as degraded.
- **Kubernetes example** (`deploy/kubernetes`, `docs/DEPLOY_KUBERNETES.md`): one locked-down pod for EKS,
  AKS, GKE or your own cluster. It passes the `restricted` Pod Security Standard, has no Kubernetes API
  token, publishes nothing outside the cluster, lets nothing connect in, and links to the relay once from
  an init step. Every pull request applies it to a throwaway cluster and checks it.
- **Weekly scan of the released image.** `_auto:deploy` now also runs every Monday, and scans the image
  `compose.yaml` names, for both platforms, against new vulnerability data. A failed run means a patch
  release.
- **Every release tests the image people actually pull.** After publishing, `_manual:release` pulls the
  image back by digest with no sign-in, checks its signature and runs the end-to-end and PDF and image
  tests on `linux/amd64` and on `linux/arm64` (Apple Silicon Macs on Docker Desktop, AWS Graviton). Until
  now the arm64 image was never run before release. The GitHub release stays a draft until both pass.

### Changed

- New guide `docs/RECOVERY.md`: what to back up, what to do for each kind of failure, and how to move to
  another machine or another cloud from a copy of your storage. The image test now moves a data folder
  to a new volume with the guide's commands and checks the jobs, journal and portal admin come across.
- Docs: `ARCHITECTURE.md` no longer shows the database being backed up to the bucket (it is a cache the
  journal rebuilds); `DURABILITY.md` gives the documents' folder layout, which differs from the bucket's;
  `CONFIG.md` says to use `us-east-1` as the region for Cloudflare R2.
- Both example compose files cap the container's log at three files of 10 MB, so a busy or failing
  container cannot fill the machine's disk. Docker keeps logs without limit by default.
- The relay adapter raises `MessageTooLarge` for a message over the size limit, instead of a
  relay error that made the runner try it again.

- The example `compose.yaml`, the README and the self-hosting and release guides run the signed 0.1.3
  image by its digest. Docs that said "the release after 0.1.2" now name 0.1.3.

### Documentation

- `docs/RELEASES.md` and decision 0002 said `main` takes changes only through reviewed pull requests
  with passing checks. The repository rules do not enforce that: only maintainers can change `main`,
  and it cannot be deleted or force-pushed. The docs now say so, and that a release re-runs every
  check on the tagged commit before it publishes.

## [0.1.3] - 2026-12-16

### Added

- **A canary after every upgrade.** The container notes each version switch in the data folder, then
  compares the first 20 jobs (or 24 hours) after it with the 100 jobs before it. When jobs fail or stall
  clearly more often, it recommends a rollback: in `status`, in `/health` (`lifecycle.upgrade`), in the
  portal's status line for admins, and as `SD-UPG-101` in the log. It never rolls back on its own. See
  `docs/UPGRADES.md`, After the switch.
- **`report` command.** One support file for a bug report: versions, which settings are set, counts,
  the preflight results, the canary, and with `--logs -` the last 500 lines of `docker compose logs`
  cut down to their safe fields. Built from an allowlist, so nothing from mail and no secret is in it.
  See `docs/UPGRADES.md`, Report a problem.

### Changed

- The example `compose.yaml` and the self-hosting guide run the signed 0.1.2 image by its digest.
- **Releases pass the same gates as a pull request, on the tagged commit.** Before anything is published,
  `_manual:release` now runs the upgrade test, builds the image, scans it for fixable high and critical
  vulnerabilities, reads PDFs and images inside it, and runs the end-to-end test below. Before, a
  release ran the unit tests only and relied on the pull request's image checks.

### Tests

- **End-to-end test of the built image** (`scripts/image_smoke.py`), on every pull request and every
  release. With the hardening flags users run, it sends mail through a local stand-in relay and checks
  that a rule holds one job and the other is read, sets up the first portal admin, signs in and sees
  both jobs, that the portal refuses another host and a form from another site, that data survives a
  restart, and that neither the relay token nor any mail text reaches the log.

### Documentation

- Checking a release needs cosign 3 or later: releases are signed by cosign 3, and cosign 2 reports
  "no signatures found". `docs/RELEASES.md` and `docs/SELF_HOST.md` say so. Docs that said "the
  release after 0.1.1" now name 0.1.2.

## [0.1.2] - 2026-12-15

### Added

- **The smpldoc brand.** The portal shows the smpldoc icon and wordmark in its header and as the
  browser tab icon, served by the portal itself (`/static/icon.svg`), so it still loads nothing from
  anywhere else. The README carries the logo, and `docs/assets/brand/` holds the icon, logo, avatar and
  social preview for anyone writing about the project. See `docs/DESIGN.md`, Brand.
- **Webhooks, the first 3rd-party integration.** Name a webhook once (`hook-add`), then send jobs to it
  with a `send:NAME` rule or `job-action ... send NAME`. smpldoc posts the job and its values as JSON,
  waits up to a minute, and keeps the answer keys you chose as job values. Calls are signed when
  `SMPLDOC_HOOK_SECRET_FILE` is set, carry an idempotency key, are retried when the service is busy, and
  hold the job for a person if no good answer comes. Works with n8n, Zapier, Make or your own API.
  Guide: `docs/INTEGRATIONS.md`.
- **Slow webhooks and rules on answers.** A webhook can answer `202` with a status address on its own
  host; smpldoc checks back without blocking other jobs, for up to 24 hours (`wait=5m` or `wait=24h`).
  Rules can read any value with `value.NAME`, including a webhook's answer, and move the job on when the
  answer arrives: close, hold, forward, or send it to the next webhook. Guards stop a job looping
  between webhooks.

- **`load` command: how busy is this container?** It reads the step history and prints jobs a day, the
  busiest hour, the time per step and per job, how many jobs one container can take in and finish in an
  hour, and one of three answers: leave it, take more per pull (`SMPLDOC_BATCH`, within the relay's lease),
  or plan for parallel work. `/metrics` adds the time spent in cycles, so `rate()` gives the busy share.
  Counts and times only. Guide: `docs/SCALING.md`.

- **Feature versions.** Each feature in the image has its own version in `smpldoc/features.json`, shown by
  `status` and on `/metrics` (`smpldoc_feature_info`). Every file belongs to one feature, and CI fails a
  pull request that changes a feature without raising its version. Decision 0004.

- **Search on the Jobs page.** Type words to find jobs by sender, subject, file name or a value read
  from the document. Every word must match; it works with the status tabs.
- **Monitoring.** With `SMPLDOC_METRICS=on`, `/metrics` serves the Prometheus text format: when mail
  was last collected, whether it worked, when the next collection is due, jobs handled and how many
  emails still wait at the relay. Numbers and times only. Guide: `docs/MONITORING.md`.
- **`status` command.** One JSON answer that says what is set up (relay link, portal admin, reader,
  mailboxes, jobs) and the next step. Made for a person or an AI assistant helping with setup
  (`docs/AI_SETUP.md`). It never prints a secret.

- **Log lanes and error codes.** Every log line names its lane (`engine`, `ui` or `lifecycle`) and the
  part that wrote it, so an engine fault and a portal fault never look alike. Every warning and error
  carries a code such as `SD-SEND-102`, explained in `docs/ERRORS.md`. Lines about a job carry its id
  as `trace`, and each step's retries and failures are logged with their attempt and duration.
  `SMPLDOC_LOG=debug` adds a line per step that worked. Lines never hold mail content, and a test
  reads every log call in the source to keep it that way. Guide: `docs/LOGGING.md`.

- **Health per part.** `/health` says which part works and which does not: collecting mail, the
  engine loop, reading, storage, rules, forwarding and the portal, each with the code of its last
  problem. It answers `503` only when storage or the engine loop is down. With metrics on,
  `smpldoc_component_up` has the same per part. Admins see a line in the portal naming each part
  that needs attention. Codes and states only, never mail content. Guide: `docs/MONITORING.md`.
- **Forwarding pauses itself** after 3 failures in a row, for 5 minutes (`SD-SEND-104`): forwards made
  meanwhile wait in the queue instead of failing.
- **The portal is started again** if its web server stops on an error (`SD-UI-202`).
- **Feature level.** Every journal event records the version of its shape, and every data folder has
  a feature level that only the operator raises (`feature-level`, `feature-level raise`). A new
  version keeps writing what the version before it reads until then, so rolling back stays safe. A
  version that meets data a newer one wrote stops at start with `SD-STORE-105` instead of misreading
  it. Every version reads level 1 today; `status` shows the level. Guide: `docs/UPGRADES.md`.
- **`preflight` command.** One read-only check of your data with a new image before you switch to it:
  settings, the journal, the feature level, a rebuild of the database compared with yours, the
  newest 200 bundles, the reader programs and your rules. It prints JSON with what to do next and
  exits `1` if anything fails. It takes no lock and writes nothing, so it runs beside the old
  container. The upgrade guide uses it in place of `check-config` and `journal-verify`.
- **Upgrade test on every pull request.** Data made by each of the last three releases is upgraded to
  the new code, used, rolled back and used again, with a stand-in relay and mail server. The check
  fails if any old job reads differently, so a change that breaks an upgrade or a rollback cannot be
  merged. See `docs/UPGRADES.md`, How upgrades are tested.

### Changed

- **The example compose files start a small init process first** (`init: true`). It passes stop signals
  on and cleans up the PDF and image reader programs. Each pull request's CI summary now shows the
  image's size, layers, packages, known vulnerabilities and seconds to healthy. Decision 0005 compares
  the build with current guidance and with how n8n builds its image.
- **The portal is always light**, also on devices set to dark, so it looks the same for everyone.
- Log lines carry `lane`, `component` and `version`, and their time is to the millisecond. Event names
  are unchanged.
- The example `compose.yaml` and the self-hosting guide run the signed 0.1.1 image by its digest.
- The example compose files give the container 60 seconds to stop (`stop_grace_period`), so an upgrade
  lets a long reading step finish before the new version starts.

### Fixed

- **Job table on mid-size screens.** On the Jobs page, a status badge such as "closed" no longer breaks
  across two lines, and the received time stays on one line. Long senders and subjects wrap instead.

### Documentation

- **Upgrades.** `docs/UPGRADES.md`: how to check a new release against your data before switching,
  switch, and roll back, and the parts being built to make that safer. Decision 0006 records that an
  upgrade is a checked restart, never a live code swap.

## [0.1.1] - 2026-12-12

### Added

- **Collect now.** A button on the portal's Jobs page asks the relay to collect right away instead of
  waiting for its pace, and says how many are left or when the next one is ready. The hosted relay's
  free plan now collects every 10 minutes and allows 5 collect-nows to start, then one more each minute.
  Relays that do not know the ask ignore it.

### Changed

- The example `compose.yaml` and the self-hosting guide run the signed 0.1.0 image by its digest
  instead of building from source, and the guide checks its signature with cosign first.
- The guide downloads `compose.yaml` from `main`: the copy at the `v0.1.0` tag was written before the
  image existed, so it still built from source. Found in the first end-to-end run.

## [0.1.0] - 2026-12-12

The first release. A minor version starts the 0.1 line; every release after it is a patch by default
(decision 0001).

### Added

- The portal. One sign-in, two roles: members see jobs and move them (mark ready, hold, close, reopen,
  read again, forward); admins also invite people, manage forward targets and see the relay link. Plain
  server-rendered pages with one stylesheet, no JavaScript, light and dark, and a phone layout.
- Safe first run (decision 0003). `setup` prints a one-time code on the machine; the portal's setup
  page exists only while a code waits. `users`, `user-add`, `user-reset`, `user-disable`,
  `user-enable`, `user-role` and `sessions-revoke` take control back from the machine.
- `SMPLDOC_PORTAL` (`local` by default, `public`, `off`) and `SMPLDOC_PUBLIC_URL`. `local` answers only
  requests addressed to localhost; `public` needs an https address and answers only that host.
- A guide to running smpldoc-ce on one machine (`docs/SELF_HOST.md`): build the image, link it to a
  relay with a short code, start it, and see jobs. The example `compose.yaml` now uses `link`, which
  saves the token on the data volume, instead of a token file someone has to copy by hand. A token file
  (`SMPLDOC_RELAY_TOKEN_FILE`) still works.
- Release workflow (`_manual:release`). It publishes only from a version tag on a commit already on
  `main`: a multi-platform image signed with Sigstore, with provenance and an SBOM, plus signed release
  files and notes that give the exact `cosign verify` command. The workflow checks each signature
  before it creates the release, publishes no `latest` tag, and uses no build cache or stored secret.
  Releases are patch bumps by default. `docs/RELEASES.md` explains how to check a release.
- Quick-read cards (roadmap step 9). Every bundle's `card.json` now says what the document is (invoice,
  bill, receipt, statement, contract, delivery note, purchase order, letter, form), its category, its
  parties, its issued and due dates, its totals and currency, its language and a one-sentence summary,
  made offline by readable rules in `smpldoc/domain/card.py`. Anything unclear is left out: an ambiguous
  date such as 03/04/2026, an amount in two currencies, or a document that matches no kind clearly
  (`document`). Works in English, German, French, Spanish, Italian, Dutch and Portuguese.
- PDFs and images are read (roadmap step 8, issue #9). PDF, TIFF, JPEG and PNG attachments are read on the
  container itself: a PDF's own text and word positions by Poppler, and scans and images by Tesseract, with
  each word's confidence. `Name: value` lines become field values, and each document's bundle holds its
  pages, words, blocks, lines and fields with the words they came from. The file's kind is decided from its
  first bytes. Each read runs as a separate program with time, memory, CPU and file-size limits, in a
  private scratch folder; a file that cannot be read is skipped with a reason code and never fails the job.
  New settings `SMPLDOC_READER`, `SMPLDOC_READER_LANGUAGES` and `SMPLDOC_READER_MAX_PAGES`. The `started`
  log line names the reading programs and their versions. CI reads real PDFs and images inside the built
  image with the hardening flags.

### Fixed

- The container now names itself (`User-Agent: smpldoc-ce/<version>`) on every call to the relay.
  Python's default agent is refused by Cloudflare's browser check (error 1010), so `link` and mail
  pickup failed with a 403 against the hosted relay.

### Security

- `scripts/check_repo.py` now also fails on a personal email address (anything but reserved example
  and no-reply addresses) and on a private chat or session link, and requires `.github/CODEOWNERS`.
- Dependabot waits seven days after a version is published before proposing a routine update.

### Documentation

- `docs/RELEASES.md`: what a release contains, what is never published, and how to check one.
  Decisions `0001` (patch releases by default) and `0002` (releases only from reviewed tags).
- `docs/DURABILITY.md`: the journal design. Every change is an append-only, hash-chained event before
  it is visible; SQLite is a rebuildable view; files are written before the events that name them; mail
  is confirmed to its source last; and any state can be restored, replayed to an earlier point and
  processed again. The roadmap puts it first (steps 3 to 7), with bucket storage and linking to the relay.
- `docs/RELAY_PROTOCOL.md` states the hosted relay's current free tier.
- The README says what is built today, shows how a job flows in four steps, and maps the docs.
  `docs/README.md` lists every page by purpose. `docs/DESIGN.md` records the agreed look for the
  future portal: calm, stable, friendly, one green accent, system fonts, CSS only.

### Changed

- The SQLite store is now a view: it refuses any write that is not the journal applying an event. A
  data folder written before the journal existed is refused at start (there is no release yet, so
  start from an empty folder). The journal's lock is now held per write instead of for the life of the
  process.
- Base image moved from Debian 12 (bookworm) to Debian 13 (trixie), same Python 3.12, pinned by
  digest. The bookworm image carried a fixable high-severity PAM finding that its upstream image had
  not yet picked up, which failed the image scan. The build now also applies Debian's security fixes
  to the packages already in the image (no new packages), so a lagging upstream image cannot fail the
  scan gate or ship a fixable finding.

### Added

- Linking to the relay (roadmap step 7). `python -m smpldoc link` asks the relay for a short code, shows
  it with the page to type it on, waits politely, and saves the token the relay hands over to
  `<data dir>/relay_token` (mode 600, never printed). The issued address's mailbox becomes the company,
  so mail is filed with no other setup. With no token setting, the saved token is used. Collection
  honours the relay's pace: `429` with `Retry-After` is waited out (at most 65 minutes) and the
  container stays healthy. `docs/RELAY_PROTOCOL.md` documents both.
- Bucket storage (roadmap step 6, `docs/DURABILITY.md`). With `SMPLDOC_STORAGE=s3` the journal,
  documents and bundles live in an S3-compatible bucket (AWS S3, Cloudflare R2, MinIO), so the container
  is only a worker: a new one on the same bucket runs `restore` and carries on. Journal events are
  written create-only, so a second writer fails rather than overwriting one. A bundle's files are
  written under a new version before its `HEAD` switches to it. `journal-verify`, `restore` and `replay`
  read the bucket. The SQLite view and the lock files stay on the local disk. Standard library only,
  reusing the SigV4 signer.
- Restore, replay and rewind (roadmap step 5, `docs/DURABILITY.md`). `restore` checks the journal,
  keeps the old database aside and rebuilds it from every event; it refuses while the container runs,
  which now holds `<data dir>/run.lock` for its whole life (a second container on the same folder is
  refused too). `replay --to SEQ FILE` writes the state as of one event to a new file, for reading.
  `job-rewind COMPANY JOB SEQ` puts a job back as it was by appending a `job.restored` event; nothing in
  the journal is ever removed, so a replay still ends in the same place.
- Every change goes through the journal (roadmap step 4, `docs/DURABILITY.md`). Each write holds the
  journal's lock, applies events it has not seen, tries the change, appends one event (method,
  arguments, the ids it creates and its time) only if something changed, then commits the database
  with "applied up to this event". A crash between the event and the commit is repaired on the next
  write or start. Replaying the journal into an empty database gives exactly the same database. The
  running container and commands run beside it share one gap-free journal.
- The journal (roadmap step 3, `docs/DURABILITY.md`): a `Journal` port for an append-only, hash-chained
  record of every change. Each event has a gap-free number, a random UUID, a time, a type, the company,
  who caused it, its data, and the hash of the event before it. The folder adapter writes one file per
  event under `<data dir>/journal/`, durably before returning, never overwrites one, and lets only one
  process write at a time. `python -m smpldoc journal-verify` walks the chain and names the first
  missing, reordered or edited event. Nothing writes to the journal yet; step 4 routes every change
  through it.
- Bundles are written (roadmap step 2). Each readable document (plain text today) becomes a v1.0 bundle in
  `<data dir>/bundles/<company>/<bundle id>/`, written whole or not at all, with a `bundle` step event. A new
  `BundleStore` port with a folder adapter and an in-memory adapter that pass one shared contract test, a
  pure writer (`domain/bundle_writer.py`), and `Store.get_company`. Every bundle it writes passes the
  validator, including through the real service in `tests/test_main.py`. PDFs and images are skipped with a
  recorded reason until they can be read.
- Image job in CI: the container is stopped hard and started again on the same volume, and the data it
  wrote (a company) must still be there. It also writes a CycloneDX software bill of materials and keeps
  it with the run for 30 days. `tests/test_release_gates.py` keeps these steps from being removed.
- `docs/ROADMAP.md` (Chapter 2: the document bundle) and the draft bundle contract
  `docs/BUNDLE_FORMAT.md`. Planning only, no behaviour change.
- Bundle format v1.0: a JSON Schema per bundle file, a fictional example bundle, and a validator that
  checks hashes, sizes, safe paths, unlisted files, word references and the card size, reads newer
  minor versions leniently and refuses a newer major. A small standard-library JSON Schema checker
  that refuses any keyword it does not implement. `bundle-validate FOLDER` (refuses links).
- Repository scaffold: license, security policy, contribution guide, code of conduct, issue and
  pull request templates, and Dependabot for GitHub Actions.
- `scripts/check_repo.py` and its tests. It fails the build on an unpinned action or base image,
  a workflow without read-only permissions, `pull_request_target`, a download piped to a shell, or
  a committed secret.
- `_auto:deploy` and `scorecard` workflows.
- Architecture overview in `docs/ARCHITECTURE.md`.
- Core: domain models, the five ports (`MailIn`, `Blob`, `Extractor`, `Store`) and the job runner
  (ingest, extract, close) with retries, step events, crash resume, a sender trust gate and
  company scoping.
- Adapters: `relay-pull` mail (https only, bearer token, no redirects, size cap), in-memory mail,
  SQLite store, file blob, plain-text extractor.
- Shared contract tests for every port, a domain-boundary check, and a fake relay for tests.
- `docs/RELAY_PROTOCOL.md` and `docs/FEATURES.md`.
- Entry point `python -m smpldoc` (`run`, `check-config`, `add-company`), environment-only config
  with secret files and unknown-setting errors, and a closed health server.
- Exposure safety: refuses a public bind when a protected route has no sign-in, probes protected
  routes anonymously at start, protected routes fail closed.
- `s3-inbox` mail source for Amazon SES: reads a private bucket, hands each message out once, moves
  collected mail to `processed/` and anything oversize or unroutable to `quarantine/`, and trusts only the
  topmost `Authentication-Results` header that names `amazonses.com`.
- AWS SigV4 signing on the standard library (checked against AWS's documented examples and botocore) and
  credential providers for env keys, ECS task roles and EC2 roles through IMDSv2.
- `SMPLDOC_MAIL_SOURCE` and the S3 settings; `jobs` and `job` commands.
- Routing rules (from, to, subject, body, file name, format; review, hold, close, forward) with the old
  product's agree-or-conflict behaviour, saved-pattern screening, and evaluation in a time-limited
  subprocess. Job moves with the old product's transition table.
- Forwarding by SMTP (TLS required, certificate checked, password used only after TLS) to named forward
  targets only, with retries for temporary failures and none for permanent ones, size caps, and header
  and terminal-escape injection defences. Crash-safe: a queued forward survives a restart and is sent once.
- Commands: `rules`, `rule-add/enable/disable/delete`, `targets`, `target-add/delete`, `job-action`, `resolve`.
- **Changed:** a job now finishes as `ready` (a person decides) instead of `done`; `done` means forwarded.
  Step names are ingest, extract, rules, finish, deliver. Reprocessing replaces a job's values.
- `docs/ROUTING.md`.
- `deploy/aws/mail-intake.yaml` (SES rule, private bucket, least-privilege role), `deploy/aws/compose.yaml`
  and `docs/DEPLOY_AWS.md`.
- Hardened `Dockerfile` (digest-pinned base, non-root, health check) and example `compose.yaml`
  (read-only, no capabilities, loopback port, secret file). CI builds the image, scans it with
  Trivy and smoke-tests it with the same hardening flags.
