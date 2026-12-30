"""Error codes: one stable code for every warning and error a log line can carry (docs/ERRORS.md).

A code names a kind of problem, never one occurrence. It is never reused for something else: a code
that is no longer raised stays listed in docs/ERRORS.md as retired. Areas: MAIL (collecting mail),
RUN (the collection cycle), READ (reading documents), STORE (bundles and saved results), RULE (routing
rules), SEND (forwarding), PLUG (plugins), UI (the portal), UPG (after an upgrade). Each entry is (level, what happened, what to do).
"""

CODES = {
    "SD-MAIL-101": ("warn", "Collecting mail failed: the relay or the inbox bucket could not be reached, or answered with an error.",
                    "Nothing is lost: mail waits at its source and the container tries again more slowly. If it repeats, check "
                    "outbound HTTPS and SMPLDOC_RELAY_URL (or the bucket settings), then run status."),
    "SD-MAIL-102": ("error", "The relay refused this container's key.",
                    "The link was replaced or removed. Run link again and type the new code on the relay's page."),
    "SD-RUN-101": ("error", "A collection cycle stopped on an unexpected error.",
                   "The container carries on, more slowly. Run journal-verify and status. If it repeats, report it with the "
                   "error name and the version."),
    "SD-RUN-102": ("warn", "One job, forward, webhook call or message stopped on an unexpected error. The others carried on; it "
                           "is tried again next cycle.",
                   "Nothing to do unless SD-RUN-103 follows for the same trace. If it repeats across jobs, report it with "
                   "the error name and the version."),
    "SD-RUN-103": ("error", "A piece of work broke the engine three times (an error, a crash or a hang) and was set aside: "
                            "the job is marked failed (Quarantined), a forward or webhook call is taken off the queue.",
                   "Open the job. Reprocess it, or forward or send it again, once the cause is fixed. Report it with the "
                   "error name of the SD-RUN-102 lines before it and the version."),
    "SD-RUN-104": ("error", "The engine was busy but made no progress for SMPLDOC_HANG_SECONDS. The container ends itself so it "
                            "is started again; the journal resumes the work.",
                   "Nothing to do if it happens once. Make sure the container has a restart policy (compose: restart: "
                   "unless-stopped, as in the example files). If it repeats, report it with the version."),
    "SD-RUN-105": ("warn", "Work is queued but not moving: a forward or webhook call waiting longer than SMPLDOC_STALL_MINUTES, "
                           "or a job left unfinished. Said again each hour while it lasts.",
                   "Look for SD-SEND-104 (forwarding paused) or SD-HOOK lines, fix the mail server or webhook, and the "
                   "queue moves by itself. Jobs left unfinished are retried, and set aside after three tries."),
    "SD-MAIL-103": ("warn", "A message was larger than SMPLDOC_MAX_MESSAGE_BYTES. It was not fetched, and shows as a failed job "
                            "(TooLarge) with no files.",
                    "Ask the sender for smaller files, or raise SMPLDOC_MAX_MESSAGE_BYTES (up to 100 MB) if the machine "
                    "has the memory."),
    "SD-MAIL-104": ("warn", "Retired: containers up to 0.2.2 wrote it when the relay did not take their health report.",
                    "Health is no longer sent to the relay. Remove SMPLDOC_RELAY_HEALTH from the settings."),
    "SD-MAIL-106": ("warn", "Collecting mail failed at least 3 separate times in the last 20 tries, and worked in between.",
                    "Nothing is lost: mail waits at its source. Look at when the SD-MAIL-101 lines came: a network, a proxy or "
                    "a firewall that drops connections now and then is the usual cause. It clears as collections go well."),
    "SD-MAIL-105": ("error", "The inbox bucket refused this container's credentials, or the container has none.",
                    "Mail waits in the bucket. Check that the machine has its role (or the AWS_* settings), that the role may "
                    "read this bucket, and that the bucket and region settings are right. docs/DEPLOY_AWS.md, Troubleshooting."),
    "SD-READ-101": ("warn", "Reading a document failed. It will be tried again.",
                    "Nothing to do unless SD-READ-102 follows for the same trace."),
    "SD-READ-102": ("error", "Reading a document failed on every attempt. The job is marked failed.",
                    "Open the job. A damaged or password-protected file cannot be read. Otherwise reprocess it "
                    "(job-action COMPANY JOB reprocess)."),
    "SD-READ-103": ("warn", "One document could not be read. The job carries on with what the rest of it says.",
                    "The reason is on the line: encrypted, too-large, too-many-pages, unreadable, timeout or no-reader. "
                    "Open the job and read the document yourself."),
    "SD-READ-104": ("warn", "At least 5 of the last 20 documents could not be read.",
                    "Open a few of those jobs. The same scanner or sender behind all of them points there: scan straight, in "
                    "black and white, at 300 dpi. With the reason timeout, give the container more CPU; with no-reader, run "
                    "the published image."),
    "SD-READ-105": ("error", "The container could not read its own sample document, so it cannot read yours.",
                    "Run the published image, which has the programs that read documents. If it does, give the container more "
                    "memory and CPU, and restart it. If it repeats, report it with the error name and the version."),
    "SD-STORE-101": ("warn", "Writing a document's bundle failed. It will be tried again.",
                     "Nothing to do unless SD-STORE-102 follows for the same trace."),
    "SD-STORE-102": ("error", "Writing a document's bundle failed on every attempt. The job is marked failed.",
                     "Check the storage: free disk space, or the bucket's permissions. Then reprocess the job."),
    "SD-STORE-103": ("warn", "Saving a job's result failed. It will be tried again.",
                     "Nothing to do unless SD-STORE-104 follows for the same trace."),
    "SD-STORE-104": ("error", "Saving a job's result failed on every attempt. The job is marked failed.",
                     "Check free disk space and the storage, run journal-verify, then reprocess the job."),
    "SD-STORE-105": ("error", "The journal holds an event or a feature level that a newer version wrote. "
                              "This version does not start, so it never misreads that data.",
                     "Start the newer version again, or restore the backup taken before the feature level was raised "
                     "(UPGRADES.md)."),
    "SD-STORE-107": ("warn", "The search index could not be used. No job is affected.",
                     "Search and the AI tools may miss documents. Run reindex once the disk has room. If it repeats, report it "
                     "with the error name and the version."),
    "SD-STORE-106": ("error", "The storage could not be used: a full disk, or a bucket that refuses or does not answer. "
                              "Mail stays at its source and jobs wait; nothing is set aside for it.",
                     "Free disk space, or check the bucket, its permissions and the network. Work carries on by itself "
                     "once the storage takes writes again."),
    "SD-RULE-101": ("warn", "Applying the routing rules to a job failed. It will be tried again.",
                    "Nothing to do unless SD-RULE-102 follows for the same trace."),
    "SD-RULE-102": ("error", "The routing rules could not be applied. The job waits for a person instead.",
                    "Look at the company's rules (rules COMPANY): a pattern that takes too long is stopped after 2 seconds."),
    "SD-RULE-103": ("error", "The container read its own sample document, but the rule for it did not run.",
                    "Your own jobs wait for a person when their rules cannot run. Restart the container and give it more CPU. "
                    "If it repeats, report it with the error name and the version."),
    "SD-SEND-101": ("warn", "Forwarding a job failed. It will be tried again.",
                    "Nothing to do unless SD-SEND-102 follows for the same trace."),
    "SD-SEND-102": ("error", "Forwarding a job failed on every attempt, or the mail server refused it for good.",
                    "Check the SMTP settings and password (check-config), then forward the job again from the portal."),
    "SD-SEND-103": ("error", "A job could not be forwarded: no mail server is set up, the forward target is gone, or "
                             "the job is too big to email.",
                    "Set up SMTP (CONFIG.md) or pick another target, then forward the job again from the portal."),
    "SD-SEND-104": ("warn", "Forwarding is paused after repeated failures. Forwards wait in the queue and are tried "
                            "again every 5 minutes.",
                    "Fix the mail server or its settings (check-config). Nothing is lost: queued forwards are sent when "
                    "a try works, and the pause ends by itself."),
    "SD-HOOK-101": ("warn", "Sending a job to its webhook failed. It will be tried again.",
                    "Nothing to do unless SD-HOOK-102 follows for the same trace."),
    "SD-HOOK-102": ("error", "Sending a job to its webhook failed on every attempt, or the webhook refused it.",
                    "Check that the webhook's service is up and its address is right (hooks), then send the job "
                    "again from the portal (INTEGRATIONS.md)."),
    "SD-HOOK-103": ("warn", "A webhook is paused after its service could not be reached for 3 jobs in a row. Jobs for it wait in "
                            "the queue; other webhooks carry on.",
                    "Nothing to do if the service comes back: one job tries it every 5 minutes, and the rest follow by themselves. "
                    "Otherwise check that the service is up and its address is right (hooks)."),
    "SD-PLUG-101": ("warn", "A plugin call failed: its service could not be reached, refused the keys, or the call's "
                            "process crashed or ran out of time. The rest of the container is not affected.",
                    "Nothing to do unless SD-PLUG-102 follows for the same plugin action. Its files wait where they are."),
    "SD-PLUG-102": ("error", "A plugin action failed three times in a row and is paused for 15 minutes, then tried again. "
                             "Mail, jobs, the plugin's other actions and other plugins carry on.",
                    "Run plugin-test COMPANY NAME to see why (a bucket, its keys or its address), fix the setup, and it "
                    "resumes by itself. If it keeps happening, run report and attach the file to a bug report."),
    "SD-PLUG-103": ("error", "A plugin's saved settings are refused by this version's checks, so it does not run.",
                    "Run plugins COMPANY to see the reason, then plugin-delete and plugin-add it with settings this "
                    "version accepts (PLUGINS.md)."),
    "SD-PLUG-104": ("warn", "An AI plugin used up its daily limit of calls, so it is not asked again today (UTC). Jobs that would "
                    "have gone to it wait for a person.",
                    "Look at the held jobs, or raise the plugin's daily-limit: delete it and add it again (modules/openrouter.md)."),
    "SD-UI-101": ("warn", "A portal sign-in failed.",
                  "Expected now and then. Many in a row mean someone is guessing: the account locks itself. Check who "
                  "can reach the portal."),
    "SD-UI-201": ("error", "A portal page failed. The person saw a short error page.",
                  "Report it with the error name, the version and what was clicked. The engine is not affected."),
    "SD-UI-202": ("error", "The portal's web server stopped on an error and was started again.",
                  "Nothing to do if it happens once: the engine kept working. If it repeats, report it with the error "
                  "name and the version."),
    "SD-UPG-101": ("warn", "Since the last upgrade, jobs fail or stall clearly more often than before it.",
                   "Roll back to the previous image (UPGRADES.md, Roll back). Then run report and attach the file to a "
                   "bug report. Repeated each hour for a week after the switch."),
}
