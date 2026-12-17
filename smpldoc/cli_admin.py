"""Operator commands for rules, forward targets, webhooks and job moves, from the command line. Everything printed
that came from mail or from a rule is cleaned of terminal control characters."""
import re

from smpldoc.domain.errors import RuleError
from smpldoc.domain.rules import ACTIONS, validate_rule
from smpldoc.domain.workflow import TransitionError, allowed_actions, next_status

CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
COMMANDS = {"rules", "rule-add", "rule-enable", "rule-disable", "rule-delete", "targets", "target-add", "target-delete",
            "hooks", "hook-add", "hook-delete", "job-action", "resolve", "job-rewind"}
HOOK_SETTINGS = {"fields": "fields", "keep": "keep", "wait": "wait", "on-fail": "on_fail"}


def clean(text, limit=200):
    """Mail text is untrusted: no terminal control characters reach an operator's screen."""
    return CONTROL.sub("?", str(text))[:limit]


def send_target(store, company_id, name):
    """What a send names: a webhook, or an upload plugin (docs/PLUGINS.md). None if neither."""
    from smpldoc.domain.plugins import KINDS
    hook = store.get_hook(company_id, name)
    if hook is not None:
        return hook
    get_plugin = getattr(store, "get_plugin", None)
    p = get_plugin(company_id, name) if get_plugin else None
    return p if p is not None and p.kind in KINDS and KINDS[p.kind].direction == "out" else None


def run_admin(command, args, store, out, err) -> int:
    def say(msg):
        print(msg, file=out)

    def fail(msg):
        print(msg, file=err)
        return 1

    if not args:
        return fail(f"usage: {command} COMPANY ...")
    company = store.find_company_by_slug(args[0])
    if company is None:
        return fail(f"no company {clean(args[0], 63)!r}")
    rest, cid = args[1:], company.id

    # ---- put a job back as it was at an earlier event (docs/ARCHITECTURE.md)
    if command == "job-rewind":
        if len(rest) != 2 or not rest[1].isdigit():
            return fail("usage: job-rewind COMPANY JOB_ID SEQ   (SEQ: an event number from journal-verify or the journal folder)")
        try:
            ok = store.rewind_job(cid, rest[0], int(rest[1]))
        except ValueError as e:
            return fail(str(e))
        if not ok:
            return fail("no such job")
        job = store.get_job(cid, rest[0])
        say(f"job {clean(job.id, 40)} is back as it was at event {rest[1]}: {job.status}"
            + (f", forward to {clean(job.forward_target, 41)} queued again" if job.forward_target else ""))
        return 0

    # ---- targets
    if command == "targets":
        for t in store.list_targets(cid):
            say(f"{clean(t.name, 41)}  {clean(t.address, 254)}")
        return 0
    if command == "target-add":
        if len(rest) != 2:
            return fail("usage: target-add COMPANY NAME EMAIL")
        try:
            store.add_target(cid, rest[0], rest[1])
        except ValueError as e:
            return fail(str(e))
        say(f"target {rest[0]} added")
        return 0
    if command == "target-delete":
        if len(rest) != 1:
            return fail("usage: target-delete COMPANY NAME")
        if not store.delete_target(cid, rest[0]):
            return fail("no such target")
        say(f"target {clean(rest[0], 41)} deleted (rules that forward to it will fail until you add it back)")
        return 0

    # ---- webhooks (docs/INTEGRATIONS.md)
    if command == "hooks":
        for h in store.list_hooks(cid):
            say(f"{clean(h.name, 41)}  {clean(h.url, 2000)}  wait {h.wait}  on fail {h.on_fail}"
                + (f"  send {','.join(clean(f, 60) for f in h.fields)}" if h.fields else "  send all values")
                + (f"  keep {','.join(h.keep)}" if h.keep else ""))
        return 0
    if command == "hook-add":
        if len(rest) < 2:
            return fail("usage: hook-add COMPANY NAME URL [fields=A,B] [keep=KEY,KEY] [wait=none|10s|1m] [on-fail=hold|carry-on]")
        settings = {}
        for item in rest[2:]:
            key, eq, value = item.partition("=")
            if not eq or key not in HOOK_SETTINGS:
                return fail(f"a setting is one of {', '.join(k + '=' for k in HOOK_SETTINGS)}, not {clean(item, 40)!r}")
            settings[HOOK_SETTINGS[key]] = [v for v in value.split(",") if v] if key in ("fields", "keep") else value
        try:
            store.add_hook(cid, rest[0], rest[1], **settings)
        except ValueError as e:
            return fail(str(e))
        say(f"webhook {rest[0]} added")
        return 0
    if command == "hook-delete":
        if len(rest) != 1:
            return fail("usage: hook-delete COMPANY NAME")
        if not store.delete_hook(cid, rest[0]):
            return fail("no such webhook")
        say(f"webhook {clean(rest[0], 41)} deleted (rules that send to it will fail until you add it back)")
        return 0

    # ---- rules
    if command == "rules":
        for r in store.list_rules(cid):
            move = f"{r.action}:{r.target}" if r.target else r.action
            conds = "; ".join(f"{c.field}~{clean(c.pattern, 60)}" for c in r.conditions)
            say(f"{r.id}  {'on ' if r.enabled else 'off'}  {clean(r.name, 60)}  ->  {clean(move, 60)}  if {conds}")
        return 0
    if command == "rule-add":
        if len(rest) < 3:
            return fail(f"usage: rule-add COMPANY NAME ACTION FIELD=REGEX ...   (ACTION: {', '.join(a for a in ACTIONS if a not in ('forward', 'send'))}, "
                        "forward:TARGET or send:WEBHOOK_OR_UPLOAD_PLUGIN)")
        name, action_arg, raw = rest[0], rest[1], rest[2:]
        action, _, target = action_arg.partition(":")
        conditions = []
        for item in raw:
            field, eq, pattern = item.partition("=")
            if not eq:
                return fail(f"a condition looks like FIELD=REGEX, not {clean(item, 40)!r}")
            conditions.append((field, pattern))
        try:
            name, action, target, conds = validate_rule(name, action, conditions, target)
            if action == "forward" and store.get_target(cid, target) is None:
                return fail(f"no forward target named {target!r}: add it with target-add first")
            if action == "send" and send_target(store, cid, target) is None:
                return fail(f"no webhook or upload plugin named {target!r}: add it with hook-add or plugin-add first")
            rule = store.add_rule(cid, name, action, target, conds)
        except (RuleError, ValueError) as e:
            return fail(str(e))
        say(f"rule {rule.id} added")
        return 0
    if command in ("rule-enable", "rule-disable", "rule-delete"):
        if len(rest) != 1:
            return fail(f"usage: {command} COMPANY RULE_ID")
        done = store.delete_rule(cid, rest[0]) if command == "rule-delete" else store.set_rule_enabled(cid, rest[0], command == "rule-enable")
        if not done:
            return fail("no such rule")
        say("ok")
        return 0

    # ---- job moves
    if len(rest) < 1:
        return fail(f"usage: {command} COMPANY JOB_ID ...")
    job = store.get_job(cid, rest[0])
    if job is None:
        return fail("no such job")

    def apply(action, target=""):
        try:
            to = next_status(job.status, action)
        except TransitionError as e:
            return fail(f"{e}; allowed now: {', '.join(allowed_actions(job.status)) or 'nothing'}")
        if action == "forward":
            if store.get_target(cid, target) is None:
                return fail(f"no forward target named {clean(target, 41)!r}")
            ok = store.move_job(cid, job.id, [job.status], to, forward_target=target)
            say("queued for delivery: the running service sends it within its poll interval" if ok else "the job changed; look again")
            return 0 if ok else 1
        if action == "send":
            if send_target(store, cid, target) is None:
                return fail(f"no webhook or upload plugin named {clean(target, 41)!r}")
            if job.send_hook or job.forward_target:
                return fail("this job already has a forward or a send queued: wait for it to finish")
            ok = store.move_job(cid, job.id, [job.status], to, send_hook=target)
            say("queued: the running service sends it within its poll interval" if ok else "the job changed; look again")
            return 0 if ok else 1
        ok = store.move_job(cid, job.id, [job.status], to)
        say(f"job is now {to}" if ok else "the job changed; look again")
        return 0 if ok else 1

    if command == "job-action":
        if len(rest) < 2:
            return fail("usage: job-action COMPANY JOB_ID ACTION [TARGET]")
        action = rest[1]
        if action in ("forward", "send") and len(rest) != 3:
            return fail(f"usage: job-action COMPANY JOB_ID {action} {'TARGET' if action == 'forward' else 'WEBHOOK'}")
        return apply(action, rest[2] if len(rest) > 2 else "")
    if command == "resolve":
        if len(rest) != 2 or not job.rule_conflict:
            return fail("usage: resolve COMPANY JOB_ID RULE_ID|none   (only for a job that needs review)")
        if rest[1] == "none":
            ok = store.move_job(cid, job.id, [job.status], job.status)
            say("flag cleared; the job stays as it is" if ok else "the job changed; look again")
            return 0 if ok else 1
        if rest[1] not in job.rule_conflict:
            return fail("that rule is not one of the rules that matched this job")
        rule = store.get_rule(cid, rest[1])
        if rule is None:
            return fail("that rule no longer exists")
        if rule.action == "review":  # already ready: just clear the flag
            ok = store.move_job(cid, job.id, [job.status], job.status)
            say("flag cleared" if ok else "the job changed; look again")
            return 0 if ok else 1
        return apply(rule.action, rule.target)
    return fail("unknown command")
