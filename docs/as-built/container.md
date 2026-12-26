# As built: the container

The program, its settings and the ways to run it.

### `entrypoint` 1.10.0

*Since 0.1.0.* `python -m smpldoc` and its commands ([CONFIG.md](../CONFIG.md#commands)).

- `run` is the default: the engine, the web server and the watchdog in one process.
- Exit codes: 0 worked, 1 the command failed, 2 wrong use or settings, 3 refused to start.
- `status` says which step of the set-up comes next, and works with wrong settings too.
- A data folder it makes is private to the container's user, and starts at the highest feature level.

**Expected tests**

- `tests/test_main.py` (`CliTest`, `JobsCliTest`, `EndToEndTest`): each command gives its exit code, and the real program starts, works and stops
- `tests/test_status.py` (`StatusTest`): a new container says to link first, and a working one has no next step

### `config` 1.4.2

*Since 0.1.0.* Settings from environment variables, secrets from files ([CONFIG.md](../CONFIG.md)).

- An unknown `SMPLDOC_` name stops the start, so a typing mistake cannot leave a default in place.
- A secret can be a value or a file, not both. It is never printed.
- Every number has a lowest and highest value. Every address must be `https`, except on this machine.

**Expected tests**

- `tests/test_config.py` (`ConfigTest`, `MailSourceConfigTest`, `MailOutConfigTest`, `StorageSettings`, `ReaderSettings`): the defaults are closed; each bad value is refused; no error or printout holds a secret

### `health` 1.1.1

*Since 0.1.0.* A small web server: `/healthz`, `/readyz`, `/health`, and the portal when it is on.

- `/healthz` says the process is up. `/readyz` says a collection finished recently.
- A protected page answers `401` when nobody can check who is asking.
- An error inside a page answers `500` and says nothing more. A form over the size limit is refused before it is read; only a signed-in
  person may send files.

**Expected tests**

- `tests/test_http_exposure.py` (`ServerTest`): health is public and says nothing else; unknown pages and methods are refused; a crash leaks nothing
- `tests/test_portal_run.py` (`ServerTest`): other pages go to the portal, and without one there is only health

### `exposure-check` 1.0.0

*Since 0.1.0.* Refuses to start when a protected page would be open to a network.

- Before listening: a public address with a protected page and no sign-in stops the start with exit code 3.
- After starting: every protected page is asked for without signing in, and must refuse.

**Expected tests**

- `tests/test_http_exposure.py` (`ExposureTest`): loopback always works; a public address needs a sign-in; a page that answers a stranger fails loudly

### `feature-versions` 1.0.5

*Since 0.1.2.* Each feature has its own version ([CONTRIBUTING.md](../../CONTRIBUTING.md#features-and-versions)).

- `smpldoc/features.json` names each feature's version and files. Every file has one owner.
- `status` and `/metrics` show the versions.

**Expected tests**

- `tests/test_features.py` (`FeatureVersionsTest`): both show what the register says
- `scripts/test_check_features.py` (`RegistryTest`, `OwnersTest`, `BumpTest`, `MainTest`, `RepositoryTest`): a changed file without a higher version fails the pull request

### `container` 0.1.2

*Since 0.1.0.* The image: Python, Poppler and Tesseract, and the files in `smpldoc/`.

- The base is pinned by digest. No Python packages, no build tools and no `pip`.
- Runs as user 10001. Only `/data` is written to.
- English is the one language Tesseract has in the image.

**Expected tests**

- `tests/test_container.py` (`DockerfileTest`): the pin, the user, the health check, and no secret or download in the file
- `scripts/test_image_smoke.py` (`HelpersTest`): the end-to-end test of the image runs it locked down as in the example

### `deploy-self-host` 1.2.5

*Since 0.1.0.* `compose.yaml`: one machine with Docker and a relay ([SELF_HOST.md](../SELF_HOST.md)).

- Read-only, no capabilities, no new privileges, 512 MB, 128 processes.
- The port is open on `127.0.0.1` only. Logs keep at most 3 files of 10 MB.
- Runs a signed release by its digest and starts again by itself.

**Expected tests**

- `tests/test_container.py` (`ComposeTest`): each limit above is in the file, and no token is
- `tests/test_self_host_doc.py` (`SelfHostGuideTest`): every command in the guide exists; the signature is checked before the first run
- `tests/test_cloudflare_doc.py` (`CloudflareGuideTest`): the Cloudflare guide names only settings that exist and keeps secrets out of files

### `deploy-kubernetes` 0.1.5

*Since 0.1.4.* A kustomize example under the `restricted` Pod Security Standard ([DEPLOY_KUBERNETES.md](../DEPLOY_KUBERNETES.md)).

- One pod, because the journal has one writer.
- No traffic in; only DNS and HTTPS out. The pod holds no Kubernetes token.
- Runs the same release as `compose.yaml`. Linking happens once and never replaces a working token.

**Expected tests**

- `tests/test_kubernetes.py` (`KubernetesExampleTest`): each rule above is in the files
- `tests/test_release_gates.py` (`KubernetesJobTest`): CI runs the example on a real cluster and checks that data survives a new pod

### `deploy-aws` 0.4.1

*Since 0.1.0.* CloudFormation templates for mail through SES and for bucket storage, and a compose file for a machine on AWS
([DEPLOY_AWS.md](../DEPLOY_AWS.md)).

- Buckets are private and encrypted, take TLS only, and stay when the stack is deleted.
- The policies grant only what the container uses, on its own folders. No key is stored: the machine's role is used.
- Old mail and old versions expire, so the cost stays bounded.

**Expected tests**

- `tests/test_cloudformation.py` (`MailIntakeTemplateTest`): only SES of this account can write mail, and the reader sees only the mail folders
- `tests/test_storage_template.py` (`StorageTemplateTest`): the storage policy is list, read and write under one prefix
- `tests/test_container.py` (`AwsComposeTest`): the compose file is locked down like the main one and holds no key
