# As built: operations

How the container says what it is doing and recovers by itself ([OPERATIONS.md](../OPERATIONS.md)).

### `log-lanes` 1.10.0

*Since 0.1.2.* One JSON object a line, in one of three lanes: `engine`, `ui` or `lifecycle`.

- A warning or error has a code from [ERRORS.md](../ERRORS.md). A line about a job has the job's id.
- Nothing from mail is logged: no sender, subject, file name, value or error message. A field with such a name is dropped.
- Every event is explained in [EVENTS.md](../EVENTS.md).

**Expected tests**

- `tests/test_logs.py` (`LogLineTest`): each line has its parts; a line that breaks the rules is refused in tests and written without the risky parts in a container
- `tests/test_error_codes.py` (`CatalogTest`, `LogCallsTest`): every log call in the source follows the standard, and the docs list exactly the codes in the code

### `component-health` 1.8.0

*Since 0.1.2.* `/health` says which part works and which does not.

- `answer` is one word on top: `working`, `needs repair` (with each part, what happened and what to do) or `checking`.
- 3 separate failures among the last 20 collections are one warning (`SD-MAIL-106`), also when one in between worked.
- Each part is `ok`, `degraded`, `down`, `unknown` or `off`. Only storage and the engine loop make the page answer `503`.
- A problem clears when the part works again, or after an hour with nothing new.
- 5 unreadable documents among the last 20 are one warning (`SD-READ-104`). Locked and oversized files do not count.
- The portal's web server is started again if it stops. Example alert rules are in `deploy/monitoring/`.

**Expected tests**

- `tests/test_health.py` (`HealthTest`, `HealthPageTest`, `ComponentMetricTest`): one broken part never marks another; the page holds only names, states, codes and times
- `tests/test_trend.py` (`ReadingTrendTest`, `CountsTest`, `DocsTest`): the warning comes and goes at the numbers above, and the alert rules use only numbers the container gives
- `tests/test_sample_check.py` (`AnswerTest`, `RelayTest`): the answer names the part and what to do; repeated failures are said, one long outage is not
- `tests/test_supervise.py` (`SuperviseTest`): the web server is started again, more slowly each time, up to 30 seconds

### `sample-check` 0.1.0

*Since 0.3.0.* The container's own sample document goes from an email to a result, so `/health` can say `working`.

- It runs in its own thread every 30 minutes, and 5 minutes after a failure, so it holds up no mail.
- It uses the same reader, rules and disk as real jobs, with a scratch folder and a journal of its own. It is never a job and never counted.
- With bucket storage it writes over one object, `check/sample`, and reads it back.
- `ask` runs it at once, for the portal's **Check now**.
- It does not try forwarding, webhooks or plugins: that would send something out.

**Expected tests**

- `tests/test_sample_check.py` (`SampleTest`, `LoopTest`, `AskTest`, `RunningContainerTest`): a stopped reader, a full disk, a refusing bucket and rules that cannot run each name the right part; nothing is left behind

### `metrics` 1.4.0

*Since 0.1.2.* `/metrics` in the Prometheus text format, when `SMPLDOC_METRICS=on`.

- Numbers and times only, never anything from mail.
- Counts collections, jobs, documents by result, every error code from `0`, and the state of each part.
- Counters start at zero after a restart.

**Expected tests**

- `tests/test_metrics.py` (`MetricsTest`, `RunLoopRecordsTest`, `ServedTest`, `ConfigTest`, `EndToEndTest`): each number says what happened; the page is off unless asked for; no line holds text from mail

### `load` 1.1.2

*Since 0.1.2.* `load` says how busy the container is and what to change.

- Works from the history already kept: jobs a day, the busiest hour, and the time of each step.
- Gives one of three answers: one container is enough, take more per pull, or plan for parallel work.
- Reads and prints counts and times only.

**Expected tests**

- `tests/test_load.py` (`MeasureTest`, `AdviceTest`, `ReportTextTest`): the numbers are right for known histories, and the advice fits inside the relay's lease
- `tests/test_cli_admin.py` (`AdminCliTest`): the command reads every company and refuses bad input

### `work-ahead` 1.0.0

*Since 0.3.0.* Fetches the next emails from the relay and reads their documents while the engine works on one
([OPERATIONS.md](../OPERATIONS.md#several-emails-at-once)).

- The engine takes every email in order and is the only one that writes. The jobs and their steps are the same as one at a time.
- How many documents are read at once comes from the container's processors and free memory, at most 8, worked out before each
  collection. `SMPLDOC_PARALLEL` sets it, and `1` turns it off.
- At most 32 MB of email is held ahead of the engine.
- A document that could not be read beside others is read again alone.
- Mail that is held, too large or for nobody is not read ahead. Files from a watched folder and mail from a bucket come one at a time.
- An email is acknowledged after its job is saved, and before the cycle ends.
- After a crash the container works on one email with nothing beside it for 15 minutes.

**Expected tests**

- `tests/test_ahead.py` (`SameWork`, `Trouble`, `Crashes`, `Helper`, `Sizing`): the same jobs in the same order as one at a time; three emails and three documents really overlap; a crash sets aside only the guilty email; the size follows the container's limits

### `self-healing` 1.2.0

*Since 0.1.4.* Keeps one bad job, a hang or a stuck queue from stopping the rest.

- A job, forward, call or email that breaks 3 times is set aside for a person. The count survives a restart.
- An email over the size limit is never fetched and shows as a failed job, `TooLarge`.
- When the busy engine makes no progress for `SMPLDOC_HANG_SECONDS` (30 minutes), the watchdog ends the process and the
  platform starts it again.
- Forwards and calls that wait over `SMPLDOC_STALL_MINUTES` (60) are reported once an hour.

**Expected tests**

- `tests/test_self_healing.py` (`TooLarge`, `PoisonJobs`, `SourceDrops`, `FileStrikesTest`, `Watchdog`, `Stalls`, `Settings`): one broken job never stops the others; a lost connection is never held against an email; a resting engine is never called hung

### `preflight` 1.0.1

*Since 0.1.2.* Checks an operator's data with a new image before they switch to it ([UPGRADES.md](../UPGRADES.md)).

- Checks the settings, the journal, the feature level, a rebuild of the database, the bundles, the reader and the rules.
- Reads only and takes no lock, so it runs beside the old container.
- Each check passes, warns, fails or is skipped. Any failure means: do not switch yet.

**Expected tests**

- `tests/test_preflight.py` (`PreflightTest`, `OlderDatabases`): each kind of damage fails its own check; nothing is changed; nothing in the report comes from mail
- `tests/test_upgrades_doc.py` (`UpgradeGuideTest`): the guide runs it before the switch and shows only commands that exist

### `canary` 1.0.0

*Since 0.1.3.* Watches the first jobs after an upgrade and says when to go back.

- Compares the first 20 jobs, or 24 hours, with the 100 jobs before the switch.
- A job is bad when it failed or waited 30 minutes unread. At least 3 bad jobs, double the earlier share and 10 points above
  it, recommend a rollback (`SD-UPG-101`).
- It only recommends. A person rolls back.

**Expected tests**

- `tests/test_canary.py` (`JudgeTest`, `RecordTest`, `WatchTest`, `InContainerTest`): the verdict changes at exactly those numbers, and `status` shows it

### `support-report` 1.0.0

*Since 0.1.3.* `report` writes one file to attach to a bug report.

- Holds only what is on a list: versions, names of the settings in use, counts, preflight results and up to 500 log lines cut to safe
  fields.
- No mail, names, addresses, hosts, tokens or passwords.

**Expected tests**

- `tests/test_report.py` (`ReportTest`): private text planted in the settings, data and log is nowhere in the file, and the data folder is unchanged
