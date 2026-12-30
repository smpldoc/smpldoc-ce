# Every log event

What each `event` in the container's log means. A test keeps this list and the code the same. How a line is built and
what it never holds: [OPERATIONS.md](OPERATIONS.md#logs). What a `code` means and what to do about it: [ERRORS.md](ERRORS.md).

To follow one job, take every line with its `trace`, in time order. To find what is wrong now, take the last hour's lines
with `"level": "error"`, then `"warn"`, and look up each `code`.

## Collecting mail and running (`engine`)

| Event | Level | What happened | Fields |
|---|---|---|---|
| `cycle` | info | One collection and the work it brought are done | `completed`, `failed`, `held`, `skipped`, `rejected`, `deferred`, `delivered`, `delivery_failed` and more: jobs, by outcome |
| `size` | info | How much runs at once changed: documents read together, and emails fetched ahead | `readers`, `ahead` |
| `cycle_error` | error | A collection stopped on an unexpected error. The next one starts as usual | `error` |
| `relay_waiting` | info | The relay said when to collect next | `seconds` |
| `relay_error` | warn, error | The relay could not be reached, answered with an error, or refused the key | `error` |
| `inbox_error` | warn, error | The same for the inbox bucket | `error` |
| `collect_now_used_up` | info | Collect now was pressed more often than the relay allows | `seconds` |
| `message.too_large` | warn | An email over the size limit was not fetched | `trace`, `bytes`, `limit` |
| `collect.handed_back` | info | A collection held more emails than could be begun within the lease. The rest went back to the mail source and comes first next time | `count` |
| `message.waits` | info | The mail source did not answer in the middle of an email. The email is not lost and gets no strike: it is handed out again | `call`: `fetch`, `ack` or `nack`, `error` |
| `engine.hung` | error | Work stopped moving, so the container ends itself and is started again | `seconds`, `limit` |

## One job (`engine`)

| Event | Level | What happened | Fields |
|---|---|---|---|
| `step.ok` | debug | A step of a job worked | `trace`, `step`, `attempt`, `ms`, `outcome` |
| `step.retry` | warn | A step failed and is tried again | `trace`, `step`, `attempt`, `ms`, `error` |
| `step.failed` | error | A step failed on every attempt | `trace`, `step`, `attempt`, `ms`, `error` |
| `document.read` | debug | A PDF or an image was read | `trace`, `kind`, `source` (`pdf-text` or `ocr`), `pages`, `ms` |
| `document.unread` | warn | A PDF or an image could not be read. The job carries on | `trace`, `kind`, `reason`, `ms` |
| `index.failed` | warn | A document could not be added to the search index. The job carries on | `trace`, `error` |
| `work.error` | warn | A piece of work stopped on an unexpected error. The others carried on | `trace`, `work`, `try`, `error` |
| `work.set_aside` | error | A piece of work broke three times and waits for a person | `trace`, `work`, `tries` |

## Parts that pause and come back (`engine`)

| Event | Level | What happened | Fields |
|---|---|---|---|
| `breaker.open` | warn | Forwarding pauses after failing in a row | `failures`, `seconds` |
| `breaker.closed` | info | Forwarding works again | `failures` |
| `hook.paused` | warn | A webhook pauses after its service could not be reached for 3 jobs in a row, or for the one try after a pause | `hook`, `failures`, `seconds` |
| `hook.back` | info | Its service answers again, and the waiting jobs follow | `hook`, `failures` |
| `jobs.stalled` | warn | Queued work is not moving | `minutes`, `unfinished`, `forward`, `webhook`: how many of each |
| `jobs.moving` | info | It moves again | |
| `storage.down` | error | Nothing can be saved. Mail and jobs wait | `work`, `error` |
| `storage.back` | info | Saving works again | |
| `sample.ok` | debug | The container's own sample document came through this part | `ms` |
| `sample.failed` | error | It did not. `component` is the part at fault, and the parts after it were not tried | `error`, `ms` |
| `plugin.failed` | warn | One call of a plugin's action failed | `plugin`, `kind`, `action`, `call`, `try`, `error` |
| `plugin.broken` | error | An action failed three times in a row and is paused | `plugin`, `action`, `call`, `pause_seconds`, `error` |
| `plugin.recovered` | info | The action works again | `plugin`, `action`, `call` |
| `plugin.refused` | error | A saved plugin does not pass this version's checks and is not run | `plugin`, `kind` |

## The AI model you set up (`engine`)

Only with an [`openrouter`](modules/openrouter.md) plugin.

| Event | Level | What happened | Fields |
|---|---|---|---|
| `ai.read` | info | A job's documents went to the model | `trace`, `plugin`, `outcome` (`answered`, `unclear` or `no-answer`), `documents`, `kept`: values added, `held`, `ms` |
| `ai.compared` | info | A document that was read well was read by the model too | `trace`, `plugin`, `outcome` (`same`, `different` or `no-answer`), `same`, `different`, `only_ai`, `only_built_in`: how many values |
| `ai.limit` | warn | The plugin's daily limit is used up | `plugin`, `calls` |
| `ai.error` | warn | Asking the model stopped on an unexpected error. The job waits for a person | `trace`, `error` |

## The portal (`ui`)

| Event | Level | What happened | Fields |
|---|---|---|---|
| `portal.sign_in` | info, warn | Someone signed in, or tried to | `ok`, `user` |
| `portal.setup` | info | The first admin was made | `user` |
| `portal.collect_now` | info | Collect now was pressed | `user` |
| `portal.job_action` | info | A person moved a job | `trace`, `action`, `user` |
| `portal.upload` | info | Someone uploaded documents | `user`, `count` |
| `search.failed` | warn | The search index could not be used. Search still finds jobs by sender, subject, file name and value | `company`, `error` |
| `portal.desk` | info | An admin changed a folder, a tag, an automation or a webhook | `by`, `page`, `change` |
| `portal.invite`, `portal.people` | info | An admin invited or changed a person | `by`, `change` |
| `portal.plugin_added`, `portal.plugin_deleted`, `portal.plugins_imported` | info | An admin changed the plugins | `by`, `plugin`, `kind`, `count` |
| `portal.error` | error | A page failed. The person saw a short error page | `error` |
| `server.restarted` | error | The portal's web server stopped on an error and was started again | `error` |

## Starting, stopping, upgrading (`lifecycle`)

| Event | Level | What happened | Fields |
|---|---|---|---|
| `started` | info | The container runs | `bind`, `port`, `portal`, `reader`, `feature_level` |
| `setting.retired` | info | A setting that does nothing any more is still set | `name` |
| `stopped` | info | It was told to stop, and did | |
| `refused` | error | It does not start: a newer version wrote this data | `event_seq`, `image_reads_up_to` |
| `portal.setup_needed` | info | The portal has no admin yet | `how` |
| `switched` | info | This is the first start of another version | `from_version`, `to_version` |
| `canary_passed` | info | The first jobs after the switch went as well as before | |
| `canary_rollback` | warn | They went clearly worse: roll back | |
