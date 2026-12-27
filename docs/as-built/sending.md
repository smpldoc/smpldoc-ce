# As built: sending

How a job leaves the container. It goes only to a place an operator named.

### `mail-out` 1.0.0

*Since 0.1.0.* Forwards a job through any SMTP service.

- TLS is required, with the certificate and host name checked. `none` works only for a server on this machine.
- The password is used only after TLS is up, and never appears in an error.
- A busy or unreachable server is a failure that can pass and is tried again. A refused address is not.

**Expected tests**

- `tests/test_mail_out.py` (`SmtpMailOutTest`, `MemoryMailOutTest`): the message arrives whole; TLS comes before the password; a header injection is refused, not sent

### `forward-targets` 1.0.0

*Since 0.1.0.* A job is forwarded only to a named address an operator created ([ROUTING.md](../ROUTING.md#forwarding)).

- The email holds who sent it, the subject, the file names, up to 50 values, the first 20,000 characters of the text and the
  original attachments.
- At most `SMPLDOC_MAX_FORWARD_BYTES` (10 MB) and 32 files. A bigger job fails with a clear error and is never sent in part.
- Control characters are removed, so mail cannot add a header.

**Expected tests**

- `tests/test_deliver.py` (`BuildOutgoingTest`): the message names the job, its files and values; nothing from mail becomes a header; the limits are errors that are not tried again

### `webhook` 0.4.0

*Since 0.1.2.* Sends a job to a named web address, waits for the answer and keeps chosen parts of it ([INTEGRATIONS.md](../INTEGRATIONS.md)).

- The body holds the job, its values and file names. The files go too, in base64, only when the operator chooses `smpldoc.files`. An
  operator can choose which values are sent.
- `https` only, except on this machine. Redirects are never followed.
- Signed with HMAC-SHA256 when a secret is set. Each call has a key that stays the same when it is tried again.
- Waits not at all, 10 seconds, 1 or 5 minutes, or 24 hours. For a long wait the service answers `202` with a status address on
  the same host, checked from every 10 seconds to every 15 minutes.
- A service that could not be reached for 3 jobs in a row pauses its webhook for 5 minutes. Jobs wait in the queue, and one at a time tries.
- Up to 20 keys of the answer become values. A failure holds the job, or carries on, as the operator chose.

**Expected tests**

- `tests/test_hooks.py` (`ValidateTest`, `WaitTest`, `StatusAddressTest`, `BodyTest`, `SignTest`, `AnswerTest`): settings are choices from short lists; the signature is right; an answer cannot send the container to another host
- `tests/test_reading_types.py` (`HandOnTest`): the files go only to a webhook that asks for them
- `tests/test_webhook_out.py` (`WebhookOutTest`): each kind of answer is a success, a refusal or worth another try, and an error says nothing from the answer

### `plugins` 0.7.0

*Since 0.1.4.* Checks, tests and runs each action of a module in its own process ([PLUGINS.md](../PLUGINS.md)).

- A plugin is settings, never code. Each setup is checked when it is added, imported and before every run.
- A call has 60 seconds and 256 MB, and sees only its own action's settings.
- A watch or an upload is waited for at most 5 seconds. A longer call goes on beside the engine, one at a time, and a later cycle takes its
  answer, so mail never waits for a slow bucket.
- 3 failed calls in a row pause that action for 15 minutes. Mail, jobs and other plugins carry on.
- At most 20 plugins a company. Needs feature level 2; a plugin with two actions needs level 3.

**Expected tests**

- `tests/test_plugins.py` (`SettingsTest`, `StoreTest`, `ChildTest`, `KindInProcessTest`, `HostTest`, `SeenFilesTest`, `MailInTest`, `EndToEndTest`): a crash, a hang or too much memory ends one call only; a bucket that hangs holds up nothing; a paused action comes back by itself
- `tests/test_plugin_safety.py` (`VetTest`, `ImportTest`, `ModuleCodeScanTest`, `HostTest`, `TestReadsTest`): hostile setups are refused; module code uses only a short list of imports
- `tests/test_plugin_cli.py` (`PluginCommandsTest`): the commands add, list, test, import, export and delete; an import is all or nothing
- `tests/test_modules.py` (`SettingsTest`, `JournalTest`, `RollbackShapeTest`, `LevelMessageTest`, `EachActionAloneTest`, `DocsTest`): one action never sees or stops another, and setups from older versions still read

### `module-s3` 0.3.2

*Since 0.1.6.* A bucket on any S3 service: **Watch** makes a job of each new file, **Put** writes a job's files
([modules/s3.md](../modules/s3.md)). Releases 0.1.4 and 0.1.5 had the two as separate plugins, which still read.

- Providers: AWS, Cloudflare R2, Google Cloud Storage, DigitalOcean Spaces, Backblaze B2, Wasabi and MinIO.
- **Watch** only lists and reads: one folder of any length, 10,000 files a turn. A file is taken once, and again when it changes.
- **Put** only writes, at a path built from a template. A value or file name can never leave the template's fixed start.
- Neither action deletes anything.

**Expected tests**

- `tests/test_modules.py` (`ProviderTest`, `ProviderDocsTest`): each provider gives its address and region, and is on the module's page
- `tests/test_plugin_upload.py` (`SettingsTest`, `PlanTest`, `KindTest`, `HostTest`, `NamesTest`, `RunnerTest`, `WakeTest`, `CommandsTest`): each file gets its path; nothing climbs out; a path that cannot be built holds the job
- `tests/test_plugins.py` (`ChildTest`, `HostTest`, `EndToEndTest`): a dropped file becomes one ready job, also after a restart; every file of a very long folder is taken
