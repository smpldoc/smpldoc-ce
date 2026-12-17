# Feature register

One row per feature, so features are outlined first and built over time. A feature is **built**
only when its tests exist and pass. Statuses: `planned`, `building`, `built`.
New features start as a row here, then an issue, then a failing test. Each built or building feature
with code has its own version and files in `smpldoc/features.json`
([decision 0004](decisions/0004-features-versioned-on-their-own.md)).

| Id | Feature | Status | Tests | Notes |
|---|---|---|---|---|
| mail-in-relay | Pull mail from a relay | built | `tests/test_relay_pull.py` | Protocol: `RELAY_PROTOCOL.md` |
| mail-in-memory | In-memory mail source for tests and trials | built | `tests/test_adapters.py` | |
| store-sqlite | Jobs, documents, values, events on SQLite, scoped by company | built | `tests/test_adapters.py` | |
| blob-fs | Original documents on a local volume | built | `tests/test_adapters.py` | |
| extract-plain-text | Read `Name: value` lines from text | built | `tests/test_adapters.py` | PDFs and images: `extract-pdf-image` |
| runner | ingest, extract, close with retries, step events, crash resume | built | `tests/test_runner.py` | |
| trust-gate | Hold anything whose sender verdict is not `pass` | built | `tests/test_runner.py` | |
| config | Settings from environment variables, secrets from files, typos are errors | built | `tests/test_config.py` | `CONFIG.md` |
| entrypoint | `python -m smpldoc` with run, check-config and add-company | built | `tests/test_main.py` | |
| health | `/healthz` and `/readyz` on a closed HTTP surface | built | `tests/test_http_exposure.py` | Public routes only |
| exposure-check | Refuse an open bind with unprotected routes; probe protected routes at start | built | `tests/test_http_exposure.py`, `tests/test_main.py`, `tests/test_portal_run.py` | The portal's pages are probed too: signed out, they must refuse |
| container | Hardened image and example compose file | building | `tests/test_container.py`, `tests/test_release_gates.py`, CI image job | CI scans it, runs it hardened, restarts it on the same volume and keeps an SBOM. Not yet signed or published |
| mail-in-s3 | Read mail SES wrote to a bucket | built | `tests/test_s3_inbox.py` | `DEPLOY_AWS.md`. Trusts only SES's own verdict header |
| aws-signing | SigV4 on the standard library | built | `tests/test_sigv4.py` | AWS's examples, plus a botocore cross-check |
| aws-credentials | ECS task role, EC2 role (IMDSv2), a key file (`AWS_SHARED_CREDENTIALS_FILE`) or env keys | built | `tests/test_aws_creds.py` | Roles preferred |
| load | `load` command and busy-time metrics: jobs a day, busiest hour, time per step, capacity, and an answer (as it is, batch more, plan workers) | built | `tests/test_load.py`, `tests/test_cli_admin.py`, `tests/test_metrics.py` | `SCALING.md`. Counts and times only |
| workers | Read documents in worker processes, containers or AWS Lambda, with one controller writing the journal | planned | | `SCALING.md`: only when `load` says so |
| cli-admin | Commands for rules, forward targets, webhooks and job moves | built | `tests/test_cli_admin.py` | `ROUTING.md`, `INTEGRATIONS.md` |
| feature-versions | Each feature has its own version; a pull request that changes a feature's files must raise it | built | `scripts/test_check_features.py`, `tests/test_features.py` | `smpldoc/features.json`. Shown by `status` and `/metrics`. Decision 0004 |
| cli-jobs | `jobs` and `job` commands to see results | built | `tests/test_main.py` | The same views as the portal, for scripts |
| mail-in-imap | Read a mailbox | planned | | |
| mail-out | Send a forward over SMTP (SES, Microsoft 365, Gmail, any) | built | `tests/test_mail_out.py` | TLS required. `ROUTING.md` |
| forward-targets | Forward only to named addresses an operator created | built | `tests/test_cli_admin.py`, `tests/test_runner.py` | No arbitrary destinations |
| job-moves | review, hold, close, reopen, reprocess, forward, with the old product's rules | built | `tests/test_workflow.py`, `tests/test_cli_admin.py` | Commands and the portal |
| rules | Route a job by regex on from, to, subject, body, file name and format | built | `tests/test_rules.py`, `tests/test_rules_guard.py` | Time-limited subprocess; conflicts go to a person |
| webhook | Send a job to a named webhook (n8n, Zapier, Make, your own API), wait for the answer, keep chosen keys as values | building | `tests/test_hooks.py`, `tests/test_webhook_out.py`, `tests/test_runner.py`, `tests/test_cli_admin.py`, `tests/test_adapters.py` | `INTEGRATIONS.md`. Built: named webhooks, `send:` rule move and person action, signed calls, retries, hold on failure, `202` with checks back on the same host for up to 24 hours, rules on values and answers (`value.NAME`) with loop guards. Next: files when turned on, a portal screen |
| plugins | A plugin manager: typed setups of kinds in the image, checked, tested and run each call in its own process; a broken plugin is paused, never the container | building | `tests/test_plugins.py`, `tests/test_plugin_cli.py`, `tests/test_portal_plugins.py`, `tests/test_plugin_upload.py` | `PLUGINS.md`. Commands and the portal's Admin → Plugins page. Upload kinds are `send` targets. Feature level 2 |
| plugin-s3-watch | Watch a folder of an S3-compatible bucket and make a job of each new file that matches | building | `tests/test_plugins.py`, `tests/test_plugin_cli.py` | `PLUGINS.md`. Read only. Azure Blob comes later |
| plugin-s3-put | Write a job's files, and its values if chosen, to an S3-compatible bucket at a path built from placeholders, as a `send` step | building | `tests/test_plugin_upload.py`, `tests/test_portal_plugins.py` | `PLUGINS.md`. Writes only under the template's fixed start; a failure holds the job |
| chat-message | Post a short message to Slack or Microsoft Teams when a job is ready or held | planned | | Through an incoming webhook the operator made. A message only |
| lambda | Call an AWS Lambda function in the operator's account and use its answer | planned | | The platform's role, never a saved key |
| bundle-format | Bundle format v1.0: schemas, example bundle, validator, `bundle-validate` | built | `tests/test_bundle.py`, `tests/test_schema_check.py` | `BUNDLE_FORMAT.md` |
| bundle-store | A `BundleStore` port: a bundle is written whole or not at all, per company | built | `tests/test_adapters.py` (shared contract: folder and memory) | Folder under the data dir. Bucket comes with `blob-s3` |
| bundle-write | Write a bundle per document the runner can read | built | `tests/test_bundle_writer.py`, `tests/test_runner.py`, `tests/test_main.py` | Plain text, PDFs and images. Every bundle passes the validator |
| journal | Append-only, hash-chained event journal with `journal-verify` | built | `tests/test_journal.py` | `DURABILITY.md`. Folder adapter. The container and commands run beside it share one journal |
| journaled-store | Every state change is a journal event first; the store is a rebuildable view | built | `tests/test_journaled_store.py` | The view refuses writes outside the journal; tests fail on any new unjournaled write |
| restore-replay | `restore`, `replay --to SEQ`, `job-rewind`, reprocess as events | built | `tests/test_restore.py` | Going back is always a new event. `restore` refuses while the container runs |
| storage-copy | `storage-copy --to s3` or `--to folder`: move the journal, documents and bundles between the data folder and a bucket | built | `tests/test_storage_copy.py` | `RECOVERY.md`. Refuses a running container, a non-empty target or a broken journal; never changes the source |
| relay-link | Pair a container with the relay by a short code; collect at the relay's pace | built | `tests/test_link.py` | `python -m smpldoc link`. Token goes straight to the container, never through a browser. `429 Retry-After` is waited out |
| portal-search | A search box on the Jobs page: every word must appear in the sender, subject, recipient, a file name or a value read from the job | built | `tests/test_adapters.py`, `tests/test_portal_web.py` | A light search over the local database. Searching the cards of every bundle is roadmap step 10 |
| metrics | `/metrics` in the Prometheus text format: last collection, errors, jobs handled, the relay's queue | built | `tests/test_metrics.py` | Off unless `SMPLDOC_METRICS=on`. Numbers only. `MONITORING.md` |
| cli-status | `status`: one JSON answer with what is set up and the next step, for a person or an AI assistant | built | `tests/test_status.py` | Never prints a secret. `AI_SETUP.md` |
| relay-health-report | Tells the relay which parts work, every 10 minutes, so the account page there can name a broken part and link its fix | built | `tests/test_relay_health.py` | Off unless `SMPLDOC_RELAY_HEALTH=on`, relay only. Part names, states and codes only. `RELAY_PROTOCOL.md` |
| collect-now | A **Collect now** button on the portal's Jobs page asks the relay to collect sooner than its pace | built | `tests/test_collect_now.py` | Relay only. The relay keeps the allowance (hosted free plan: 5 to start, then one a minute) and the page says what is left |
| extract-pdf-image | Read PDF, TIFF, JPEG and PNG: a PDF's own text, OCR for scans and images, with positions and confidence | built | `tests/test_reading.py`, `tests/test_local_reader.py` (CI runs it in the image), `tests/test_runner.py`, `tests/test_main.py` | Poppler and Tesseract in the image, offline, each call time- and memory-limited (issue #9). `Name: value` labels become fields. `SMPLDOC_READER*` in `CONFIG.md` |
| card | Classify each document and write its quick-read card: kind, category, parties, dates, totals, language, summary | built | `tests/test_card.py`, `tests/test_bundle_writer.py` | Offline rules in `domain/card.py`; unclear parts are left out, never guessed. `BUNDLE_FORMAT.md` |
| index | Search cards; `reindex` rebuilds the index from storage | planned | | |
| upgrade-guide | Upgrade and roll back with the commands that exist today; 60-second stop in the example compose files | built | `tests/test_upgrades_doc.py`, `tests/test_container.py` | `UPGRADES.md`, decision 0006 |
| log-lanes | Log lines name their lane (engine, ui, lifecycle), part and, on a warning or error, a listed code; the job id is the trace; `SMPLDOC_LOG=debug` adds step timings | built | `tests/test_logs.py`, `tests/test_error_codes.py`, `tests/test_runner.py`, `tests/test_main.py` | `LOGGING.md`, `ERRORS.md`. A test reads every log call in the source |
| component-health | `/health` per part, `smpldoc_component_up`, a pause on forwarding after 3 failures in a row, the portal started again if it stops, a line for admins in the portal | built | `tests/test_health.py`, `tests/test_supervise.py`, `tests/test_runner.py`, `tests/test_portal_web.py`, `tests/test_main.py` | `MONITORING.md`. Fed by the log lines; codes and states only |
| feature-level | Versioned journal events and an operator-raised feature level, so rollback stays safe; a version stops at start (`SD-STORE-105`) on data a newer one wrote | built | `tests/test_feature_level.py`, `tests/test_journaled_store.py`, `tests/test_upgrades_doc.py` | `UPGRADES.md`. `feature-level [raise]`; level 2 adds plugins |
| preflight | Read-only upgrade check on the operator's data with the new image: settings, journal, feature level, a rebuild compared with the live database, the newest 200 bundles, reader programs, rules; JSON, exit 1 on a failure | built | `tests/test_preflight.py`, `tests/test_upgrades_doc.py` | `UPGRADES.md` step 4. Takes no lock and writes nothing, so it runs beside the old container |
| canary | After a version switch, compare the first 20 jobs (or 24 hours) with the 100 before it and recommend a rollback when they fail or stall clearly more often | built | `tests/test_canary.py` | `UPGRADES.md`, After the switch. A local record (`upgrade.json`), not a journal event, so rollback stays safe. `status`, `/health` (`lifecycle.upgrade`), `SD-UPG-101` |
| self-healing | One broken job never stops the others and is set aside after 3 tries, counted across crashes and restarts; mail over the size limit is refused once and shown; a watchdog ends a hung engine so the platform restarts it; queued work that stops moving is reported | built | `tests/test_self_healing.py` | `RESILIENCE.md`. `strikes.json` on the data volume. `SD-MAIL-103`, `SD-RUN-102` to `SD-RUN-105`, `/health` part `engine.flow` |
| support-report | `report`: one redacted support file for a bug report, built from an allowlist; reads `docker compose logs` too | built | `tests/test_report.py` | `UPGRADES.md`, Report a problem. Reads only |
| upgrade-test | Upgrade and roll back data from the last three releases on every pull request | planned | | `UPGRADES.md` |
| bundle-upgrade | Upgrade bundles between format versions with nothing lost | planned | | `docs/bundle-upgrades/` |
| blob-s3 | Journal, originals and bundles in an S3-compatible bucket | built | `tests/test_s3_storage.py`, `tests/test_config.py` | `SMPLDOC_STORAGE=s3`. Reuses the SigV4 signer. Create-only journal writes. Tested against a local fake S3, not yet a real bucket |
| extract-bedrock | Read PDFs and images with an AI service | planned | | Optional, operator configured |
| portal | Web UI: jobs and job moves for members; people, forward targets, plugins and the relay link state for admins | built | `tests/test_portal_web.py`, `tests/test_portal_run.py`, `tests/test_portal_plugins.py` | One sign-in, two roles. `local` mode by default. Look: `DESIGN.md`. Linking from the browser is not built: linking stays a command |
| portal-accounts | First admin from a one-time code made on the machine; invites; scrypt passwords; lockout; sessions | built | `tests/test_portal_accounts.py`, `tests/test_portal_run.py` | [Decision 0003](decisions/0003-portal-access.md). The machine's commands always win |
| oidc | Sign-in through any OIDC provider | planned | | Recipes: Entra, Cognito, Okta, Clerk |
| mcp | MCP server: search cards, read bundles | planned | | Read only by default, same OIDC tokens |
| container-release | Sign, SBOM and publish the image on a version tag | building | `tests/test_release_workflow.py` | `_manual:release`, `RELEASES.md`. Runs for the first time at the first release |
| deploy-self-host | Guide and compose file for one machine with Docker and a relay | built | `tests/test_self_host_doc.py`, `tests/test_container.py` | `SELF_HOST.md`. Runs the signed 0.1.0 image by digest |
| deploy-kubernetes | Kubernetes example (kustomize) and guide | built | `tests/test_kubernetes.py`, CI `kubernetes` job | `DEPLOY_KUBERNETES.md`. Applied to a throwaway cluster under the `restricted` Pod Security Standard on every pull request |
| deploy-aws | CloudFormation stacks (mail intake, bucket storage) and guide | building | `tests/test_cloudformation.py`, `tests/test_storage_template.py`, `cfn-lint` | Linted and statically checked, not yet deployed into a real account |
| deploy-cloudflare | Guide: mail through the relay, storage in R2, the portal on your own domain through Cloudflare Tunnel and Access | built | `tests/test_cloudflare_doc.py` | `DEPLOY_CLOUDFLARE.md`. The engine itself does not run on Cloudflare Workers or Containers: the guide says why |
| deploy-azure | Deploy guide | planned | | Azure has no native inbound mail like SES: use the relay |
