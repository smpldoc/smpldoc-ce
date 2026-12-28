# As built: collecting

How documents get into the container. Every source implements the same port, `MailIn` (list, fetch, acknowledge, give back),
and passes the same contract, `MailInContract` in `tests/contracts.py`.

### `mail-in-relay` 1.3.0

*Since 0.1.0.* Pulls mail from a relay over HTTPS ([RELAY_PROTOCOL.md](../RELAY_PROTOCOL.md)).

- Outbound only. The container opens no port for mail.
- A collection asks for up to 100 emails (`SMPLDOC_BATCH`) and leases them for 5 minutes. What is not begun after 4 minutes is handed back. An email that is not acknowledged
  in that time is handed out again.
- The token goes to the configured relay only. A redirect is never followed. Plain `http` works on loopback only.
- An answer is taken whole or not at all. An email that was cut off on the way is not acknowledged and is asked for again.
- Each call may take 30 seconds. An email over `SMPLDOC_MAX_MESSAGE_BYTES` is refused.
- A sender verdict that is not `pass` or `fail` counts as `unknown`.

**Expected tests**

- `tests/test_relay_pull.py` (`RelayPullContractTest`, `RelayPullSafetyTest`): the contract holds; every call carries the token and the version; redirects, plain `http`, a wrong token, an oversized email, one cut off on the way and a garbled answer are refused

### `relay-link` 1.0.3

*Since 0.1.0.* Pairs the container with a relay by a short code, and collects at the pace the relay asks for
([SELF_HOST.md](../SELF_HOST.md)).

- `link` shows a code, waits while a person approves it on the relay's page, and saves the token in `<data>/relay_token`,
  readable by the container's user only. The token is never printed.
- The name before the `@` of the address becomes the company.
- Linking again replaces the token and keeps the company.
- While it waits, a lost connection is tried again, and a relay that asks to slow down adds 5 seconds between tries.
- A relay that answers `429` during a collection is asked again when it says, at most 65 minutes later. That is not an error.

**Expected tests**

- `tests/test_link.py` (`Linking`, `Pace`): the token is saved privately or not at all; an expired code, a refusal and an address that is not a relay each give a plain message and exit code 1; the loop waits as the relay says and stays healthy

### `collect-now` 1.2.0

*Since 0.1.1.* The **Collect now** button on the Jobs page: asks the relay to collect sooner than its pace.

- The portal asks, the engine wakes and collects, and the page says how it went. One ask is used once.
- An upload wakes the engine too, without asking the relay for anything.
- The relay decides how many asks are left. The app assumes no pace and no allowance.
- The pace the relay was seen to keep is noted in `<data>/relay-pace.json`: one number and a time.

**Expected tests**

- `tests/test_collect_now.py` (`RelayPullCollectNowTest`, `CollectorTest`, `PaceTest`, `NoPlanLimitsTest`, `LoopTest`, `RunnerTest`, `PortalCollectNowTest`): an ask cuts the wait short once; a used-up allowance is shown and the loop carries on; the button needs a signed-in form and is shown only with a relay

### `mail-in-s3` 1.1.2

*Since 0.1.0.* Reads mail that Amazon SES writes to a bucket ([DEPLOY_AWS.md](../DEPLOY_AWS.md)).

- An email is `<prefix><mailbox>/<id>`. Read mail moves to `processed/`. Mail with no mailbox, or over the size limit,
  moves to `quarantine/`. Nothing is deleted.
- The sender verdict comes only from the topmost `Authentication-Results` header, and only when it names
  `SMPLDOC_S3_AUTHSERV_ID`. The sender is the envelope's return path.
- `pass` means that DKIM passed for the sender's domain or one above it, or SPF for the sender's domain. A pass for another
  domain says nothing about the sender. A header that cannot be read safely counts as `unknown`.
- An email is leased for 5 minutes inside the container; after a restart it is handed out again.
- `https` only, except on loopback.

**Expected tests**

- `tests/test_s3_inbox.py` (`S3InboxContractTest`, `S3InboxBehaviourTest`, `S3InboxSetupTest`): the contract holds; a sender is trusted only for their own domain; nothing the sender wrote makes mail trusted; mail moves to the right folder; a missing bucket, refused credentials and an outage are told apart
- `tests/test_mail_source.py` (`BuildMailInTest`): the settings choose the right source

### `mail-in-memory` 1.0.1

*Since 0.1.0.* Adapters that keep everything in memory, for tests and trials.

- Holds mail, documents, bundles, a journal and sent mail. Nothing is written to disk.
- It follows the same contracts as the real adapters, so a test that uses it tests the same behaviour.

**Expected tests**

- `tests/test_adapters.py` (`MemoryMailInTest`, `MemoryBlobTest`, `MemoryBundleStoreTest`): each passes the shared contract of the adapter it stands in for
- `tests/test_journal.py` (`MemoryJournalContract`): so does the journal
- `tests/test_mail_out.py` (`MemoryMailOutTest`): it records what was sent and can be told to fail
