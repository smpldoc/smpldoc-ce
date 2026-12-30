# As built: jobs

What happens to an email or a file once it is in, and who may move it ([ROUTING.md](../ROUTING.md)).

### `runner` 1.10.0

*Since 0.1.0.* Takes each email through ingest, extract, bundle, rules and finish, then sends it on.

- Each step is tried 3 times with a growing wait, and writes an event to the job's history.
- Mail whose sender verdict is not `pass` is held and never read. Mail for an unknown company is refused. The same email
  twice is one job.
- The source is told an email arrived only after the job is saved. Unfinished work carries on after a restart.
- While it reads, it gives each document its type and tags, and files the job in a folder.
- When a job is held, one short email can say so. It names the mailbox and the job only.
- A TIFF is forwarded as a searchable PDF, or as it came when no PDF can be made.
- 3 failed forwards in a row pause forwarding for 5 minutes. The forwards wait.
- Answers from webhooks may send one job on at most 10 times.
- When storage takes no writes, mail goes back to its source and jobs wait without a strike.

**Expected tests**

- `tests/test_runner.py` (`HappyPath`, `Gates`, `Retries`, `CrashRecovery`, `Rules`, `Forwarding`, `Sending`, `PausedWebhook`, `Polling`, `AnswerRules`, `Bundles`, `ReadDocuments`): one email becomes one job with its exact steps; untrusted mail is never read; a crash at any point loses nothing and duplicates nothing; companies stay apart
- `tests/test_reading_types.py` (`FoldersTest`, `HandOnTest`, `IndexTest`): each job is filed, a held one is said without naming what is in it, and trouble with the search index never stops a job
- `tests/test_storage_outage.py` (`Outage`, `BucketErrors`, `ReadAgain`): mail waits out a long outage and then becomes a normal job
- `tests/test_main.py` (`LoopTest`, `EndToEndTest`, `BundleEndToEndTest`, `ReadEndToEndTest`, `ForwardEndToEndTest`): the running program collects, reads, bundles and forwards real mail

### `rules` 1.0.2

*Since 0.1.0.* Moves a job by patterns on its sender, recipient, subject, body, files and values.

- A rule has 1 to 10 conditions, which must all match, and one move: `review`, `hold`, `close`, `forward` or `send`.
- A pattern has at most 200 characters and ignores case. Patterns that can take forever are refused when saved.
- Matching runs in its own process with a 2 second limit. A rule that runs out of time leaves the job `ready`.
- Rules that disagree move nothing and mark the job for a person. A company has at most 50 rules.
- The first 20,000 characters of the body and 500 values are looked at.

**Expected tests**

- `tests/test_rules.py` (`ValidateTest`, `EvaluateTest`): every field matches as described; disagreeing rules are a conflict; bad patterns are refused with the reason
- `tests/test_rules_guard.py` (`GuardTest`): a pattern that never ends is cut off, and the next one works

### `job-moves` 1.0.1

*Since 0.1.0.* One table of which move is allowed from which status.

- Moves: `review`, `hold`, `close`, `reopen`, `reprocess`, `forward`, `send`.
- A move that is not allowed changes nothing and says what is.
- `forward` and `send` keep the job `ready` until the mail or the call went out.

**Expected tests**

- `tests/test_workflow.py` (`WorkflowTest`): every allowed move gives its status, and every other pair is refused

### `cli-admin` 1.1.3

*Since 0.1.0.* Commands for rules, forward targets, webhooks and job moves ([CONFIG.md](../CONFIG.md#commands)).

- The same checks and the same journal as the portal.
- Text that came from mail is cleaned of terminal control characters before it is printed.
- A forward or a send is queued for the running container, which does it at its next turn.

**Expected tests**

- `tests/test_cli_admin.py` (`AdminCliTest`): each thing can be added, listed and deleted; a mistake is refused with a reason; names from mail cannot send control codes to the terminal

### `workflows` 0.1.0

*Since 0.3.0.* Takes a job through up to 5 steps written in a file ([WORKFLOWS.md](../WORKFLOWS.md)).

- The file is YAML, split into its parts by one pinned package. Every value stays text; links, types and a second document are refused.
- Saving checks the file and names the step and line of each mistake. A saved workflow is off. Switching on checks that everything it names is there.
- It uses the moves, retries and pauses every job has. Where a job is comes from its history, so a restart carries on.
- Two that would start leave the job held. So does a workflow changed while the job is on its way.
- A dry run is the same engine in a scratch folder with everything outside replaced. It writes nothing to the mailbox.
- At most 20 a mailbox. Needs feature level 5.

**Expected tests**

- `tests/test_flows.py` (`FileTest`, `PlaceTest`, `EngineTest`, `TryTest`, `CommandsTest`, `PageTest`, `DocsTest`): each mistake is named; each step runs once, also after a restart; a dry run gives each of its answers and changes nothing; only admins open the page
