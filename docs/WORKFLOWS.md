# Workflows

A workflow takes a document through up to 5 steps: write it to a bucket, ask another app, then forward it, for example. It is a
file you can read, keep in Git and move to another container. You try it on a sample before it meets real mail.

For one move only, a [rule](ROUTING.md) is enough. For longer work, let a step hand the job to a tool such as n8n
([INTEGRATIONS.md](INTEGRATIONS.md)).

## The file

```yaml
name: bills
when:                       # every line must match
  type: bill
steps:
  - uses: s3/put            # write the files to the bucket of this plugin
    with:
      plugin: archive
  - id: approval            # a name later steps can use
    uses: webhook/send
    with:
      webhook: books
  - uses: email/forward     # only when the answer says so
    if:
      approval.status: ^approved$
    with:
      to: accounts
  - uses: job/hold          # everything else waits for a person
```

A step names an action, and what it works with: a plugin, a webhook or a forward target you set up in the portal or with a command.
The bucket, the address and the keys stay there. **A key is never in the file**, so the file is safe to share.

| Action | Needs `with:` | What it does | What later steps can use |
|---|---|---|---|
| `s3/put` | `plugin` | Writes the files, and the values if the plugin says so ([modules/s3.md](modules/s3.md)) | `ID.files`: how many |
| `webhook/send` | `webhook` | Sends the values and keeps the answer ([INTEGRATIONS.md](INTEGRATIONS.md)) | `ID.KEY`: each key the webhook keeps |
| `email/forward` | `to` | Forwards the document by email. The job is `done` | |
| `job/hold` | | Holds it for a person | |
| `job/close` | | Puts it away | |
| `job/ready` | | Leaves it ready for a person. So does the end of the file | |

The last four end the workflow for that job. `ID` is the step's `id`, or the name of what it sends to.

**`when` and `if`**

| Name | Matches |
|---|---|
| `type`, `tag`, `folder` | That exact word ([TYPES.md](TYPES.md), [FOLDERS.md](FOLDERS.md)) |
| `watch` | A file that came in through this plugin's **Watch** |
| `from`, `to`, `subject`, `body`, `filename`, `format`, `value.NAME` | A pattern, as in a [rule](ROUTING.md#rules) |
| `ID.KEY`, in `if` only | A pattern on what an earlier step gave |

A file from a bucket, sent on to an app:

```yaml
name: scans
when:
  watch: scans
steps:
  - uses: webhook/send
    with:
      webhook: books
```

## Save, try, switch on

In the portal: Admin, **Workflows**. Or with commands:

```bash
docker compose exec -T smpldoc python -m smpldoc workflow-add acme - < bills.yaml
docker compose exec smpldoc python -m smpldoc workflow-try acme bills approval.status=approved
docker compose exec smpldoc python -m smpldoc workflow-on acme bills
```

**Saving checks the file.** An unknown action, a missing input, a pattern that is not one, or a name no earlier step gives is refused,
with the step and the line. A saved workflow is switched off, also when it replaces one that was on.

**Switching on checks the mailbox.** Each plugin, webhook, forward target and key file it needs must be there.

**Try it** sends one document through the same engine real mail goes through, with everything outside replaced: no job changes and
nothing is sent. Take a sample (`sample=invoice`, `resume` or `bad-scan`) or an email you have (`job=JOB_ID`), and say what a webhook
would answer (`approval.status=approved`). The answer is one of:

| Answer | Meaning |
|---|---|
| **Works** | Every step this document took can be taken. The report says what each would do |
| **Will not work: fix your setup** | The step and the reason are named |
| **smpldoc cannot do this yet** | The file asks for an action smpldoc does not have |
| **This document does not start it** | It is not one the workflow is for |

A dry run cannot know that a real bucket or web address answers. `plugin-test` tries a plugin for real ([PLUGINS.md](PLUGINS.md)).

| Command | What it does |
|---|---|
| `workflows COMPANY` | Lists them, on or off, and what one still needs |
| `workflow-add COMPANY FILE` | Saves a file (`-` is standard input), switched off |
| `workflow-try COMPANY NAME ...` | A dry run |
| `workflow-on`, `workflow-off COMPANY NAME` | Switches it. Jobs on their way finish |
| `workflow-export COMPANY NAME` | Prints the file, for another container |
| `workflow-delete COMPANY NAME` | Deletes it |

## While it runs

- A document that starts a workflow is not given to the rules. If two workflows would start, neither does: the job is **held** and its
  history names both.
- Each step has the retries and pauses it has everywhere else ([OPERATIONS.md](OPERATIONS.md#self-healing)). When a step fails for good, the job
  is held, or left ready, as that webhook or plugin says. Send it there again from the job's page, and the workflow carries on from that step.
- A restart in the middle loses nothing: the job carries on at its step.
- If you change or delete a workflow while a job is on its way and its step is gone, the job is held.
- The job's history shows when a workflow started, which steps were skipped, and when it was over.

Up to 20 workflows a mailbox and 20,000 characters a file. Workflows need the data folder at feature level 5
([UPGRADES.md](UPGRADES.md#feature-level)). A new data folder starts there.
