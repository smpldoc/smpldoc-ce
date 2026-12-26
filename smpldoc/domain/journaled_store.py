"""The Store, journaled (docs/ARCHITECTURE.md). The only way state changes.

Every write, under the journal's single-writer lock:
  1. catch up: apply any events the view has not seen (another process, or a crash before commit)
  2. try the change in a view transaction, with new ids and one time recorded
  3. nothing changed (a refused move, a repeated job): roll back, write no event
  4. append the event, with the method, its arguments, the ids and the time, durably
  5. commit the view with "applied up to this event"

A crash after 4 and before 5 is repaired by step 1 next time. Replaying the journal into an empty view
gives exactly the same database, because every id and time comes from the event.
"""
import threading
from dataclasses import asdict

from . import entries, levels
from .models import PENDING, Condition, NewDocument, NewValue
from .plugins import from_legacy, vet_plugin

# Store method -> event type. Anything not listed here is a read and goes straight to the view.
WRITES = {
    "add_company": "company.added",
    "create_job": "job.created",
    "set_status": "job.status_set",
    "complete_job": "job.completed",
    "move_job": "job.moved",
    "settle_delivery": "job.delivery_settled",
    "restore_job": "job.restored",
    "add_event": "job.step",
    "add_rule": "rule.added",
    "set_rule_enabled": "rule.enabled_set",
    "delete_rule": "rule.deleted",
    "add_target": "target.added",
    "delete_target": "target.deleted",
    "settle_send": "job.send_settled",
    "wait_send": "job.send_waiting",
    "add_hook": "hook.added",
    "delete_hook": "hook.deleted",
    "set_feature_level": "system.feature_level_set",
    "add_plugin": "plugin.added",
    "delete_plugin": "plugin.deleted",
    "put_entry": "entry.put",
    "delete_entry": "entry.deleted",
}


class NotJournaled(RuntimeError):
    """The database has data the journal knows nothing about."""


def _decode(method, args):
    args = dict(args)
    if method == "create_job":
        args["documents"] = [NewDocument(**d) for d in args["documents"]]
    elif method == "complete_job":
        args["values"] = [NewValue(**v) for v in args["values"]]
        args["conflict"] = tuple(args["conflict"])
    elif method == "restore_job":
        args["values"] = [NewValue(**v) for v in args["values"]]
        args["rule_conflict"] = tuple(args["rule_conflict"])
    elif method == "settle_send":
        args["values"] = [NewValue(**v) for v in args["values"]]
        if "conflict" in args:
            args["conflict"] = tuple(args["conflict"])
    elif method == "add_rule":
        args["conditions"] = [Condition(**c) for c in args["conditions"]]
    return args


def replay_into(view, events, to=None):
    """Apply events to a view in order, with their own ids and times, up to and including seq `to`.
    Used to catch up, to rebuild (restore), and to look at an earlier state (replay --to). Stops with
    JournalTooNew (SD-STORE-105) at an event this version cannot read; the events before it stay applied."""
    for e in events:
        if to is not None and e["seq"] > to:
            break
        d = e["data"]
        args = levels.for_read(e["seq"], d.get("method"), d.get("v", 1), d.get("args", {}), e["type"])
        with view.applying(d["ids"], d["at"]):
            getattr(view, d["method"])(**_decode(d["method"], args))
            view.commit(e["seq"])


def _not_ours(name):
    """A webhook's answers are values named after it: one called `smpldoc` could write over the type and the folder."""
    if name == entries.PREFIX.rstrip("."):
        raise ValueError(f"{name!r} is a name smpldoc uses itself: pick another")


def _changed(result):
    if isinstance(result, tuple) and len(result) == 2 and isinstance(result[1], bool):
        return result[1]  # create_job: (job, created)
    if isinstance(result, bool):
        return result  # a compare-and-set that did not match changed nothing
    return True


class JournaledStore:
    def __init__(self, view, journal, actor="runner", scratch=None):
        """scratch: makes an empty view to rebuild an earlier state in (needed for rewind_job)."""
        self.view, self.journal, self.actor, self._scratch = view, journal, actor, scratch
        self._lock = threading.RLock()
        with self._lock, journal.writing():
            if view.applied() == 0 and journal.last() is None and view.has_data():
                raise NotJournaled("this database was written before the journal existed, by a build older than "
                                   "0.1.0: start from an empty data folder")
            levels.check_view(view.feature_level())  # a newer version already applied a raise here
            self._catch_up()

    def __getattr__(self, name):
        return getattr(self.view, name)  # reads

    def close(self):
        self.view.close()
        close = getattr(self.journal, "close", None)
        if close:
            close()

    def catch_up(self):
        with self._lock, self.journal.writing():
            self._catch_up()

    def _catch_up(self):
        replay_into(self.view, self.journal.read(after=self.view.applied()))

    def rewind_job(self, company_id, job_id, seq):
        """Put a job back as it was right after event `seq`, by appending a job.restored event. Nothing
        in the journal is removed, so the history shows the rewind and a replay still ends here."""
        last = self.journal.last()
        if not isinstance(seq, int) or seq < 1 or last is None or seq > last["seq"]:
            raise ValueError(f"event {seq} is not in the journal (1 to {last['seq'] if last else 0})")
        then = self._scratch()
        try:
            replay_into(then, self.journal.read(), to=seq)
            job = then.get_job(company_id, job_id)
            if job is None:
                raise ValueError(f"that job did not exist yet at event {seq}")
            values = then.list_field_values(company_id, job_id)
        finally:
            then.close()
        return self.restore_job(company_id, job_id, job.status, job.error, job.rule_conflict, job.forward_target,
                                [NewValue(v.document_id, v.name, v.value) for v in values], to_seq=seq, send_hook=job.send_hook,
                                send_poll=job.send_poll, send_deadline=job.send_deadline)

    def _write(self, method, company, args):
        with self._lock, self.journal.writing():
            self._catch_up()
            # The newest shape the data folder's feature level allows, applied exactly as a replay would.
            version, args = levels.for_write(method, self.view.feature_level(), args)
            with self.view.applying() as tx:
                result = getattr(self.view, method)(**_decode(method, levels.for_read(None, method, version, args)))
                if not _changed(result):
                    return result  # leaving without commit rolls the transaction back
                if company is None:
                    company = result.id  # add_company: the event belongs to the company it creates
                event = self.journal.append(WRITES[method], company, self.actor,
                                            {"method": method, "v": version, "args": args, "ids": tx.ids, "at": tx.at})
                self.view.commit(event["seq"])
            return result

    def raise_feature_level(self, level):
        """Let this data folder hold what versions up to `level` write (docs/UPGRADES.md). Versions that
        read only a lower level stop at start from then on. Never lowered: going back means restoring
        the backup taken before. False if it is already at `level`."""
        if not isinstance(level, int) or level > levels.MAX_LEVEL:
            raise ValueError(f"this version reads up to feature level {levels.MAX_LEVEL}")
        if level < self.view.feature_level():
            raise ValueError("the feature level is never lowered: restore the backup taken before it was raised")
        return self._write("set_feature_level", "", {"level": level})

    set_feature_level = raise_feature_level  # the Store write behind it, checked

    # ---- writes: same signatures as the Store port --------------------------------------------
    def add_company(self, slug, name):
        return self._write("add_company", None, {"slug": slug, "name": name})

    def create_job(self, company_id, source_id, sender, subject, raw_key, status, documents, recipient=""):
        return self._write("create_job", company_id, {
            "company_id": company_id, "source_id": source_id, "sender": sender, "subject": subject, "raw_key": raw_key,
            "status": status, "documents": [asdict(d) for d in documents], "recipient": recipient})

    def set_status(self, company_id, job_id, status, error=""):
        return self._write("set_status", company_id, {"company_id": company_id, "job_id": job_id, "status": status, "error": error})

    # A new argument is written only when it is set, so the events of an older version keep their exact
    # shape and replay the same (send_hook below).
    def complete_job(self, company_id, job_id, values, status="ready", conflict=(), forward_target="", send_hook=""):
        args = {"company_id": company_id, "job_id": job_id, "values": [asdict(v) for v in values], "status": status,
                "conflict": list(conflict), "forward_target": forward_target}
        if send_hook:
            args["send_hook"] = send_hook
        return self._write("complete_job", company_id, args)

    def move_job(self, company_id, job_id, from_statuses, to_status, forward_target=None, clear_conflict=True, send_hook=None):
        args = {"company_id": company_id, "job_id": job_id, "from_statuses": list(from_statuses), "to_status": to_status,
                "forward_target": forward_target, "clear_conflict": clear_conflict}
        if send_hook is not None:
            args["send_hook"] = send_hook
        return self._write("move_job", company_id, args)

    def restore_job(self, company_id, job_id, status, error, rule_conflict, forward_target, values, to_seq=0, send_hook="",
                    send_poll="", send_deadline=0):
        args = {"company_id": company_id, "job_id": job_id, "status": status, "error": error,
                "rule_conflict": list(rule_conflict), "forward_target": forward_target,
                "values": [asdict(v) for v in values], "to_seq": to_seq}
        for key, value in (("send_hook", send_hook), ("send_poll", send_poll), ("send_deadline", send_deadline)):
            if value:
                args[key] = value
        return self._write("restore_job", company_id, args)

    def wait_send(self, company_id, job_id, poll_url, deadline):
        return self._write("wait_send", company_id, {"company_id": company_id, "job_id": job_id, "poll_url": poll_url,
                                                     "deadline": int(deadline)})

    def settle_send(self, company_id, job_id, ok, values=(), status="ready", error="", conflict=(), forward_target="", send_hook=""):
        args = {"company_id": company_id, "job_id": job_id, "ok": ok, "values": [asdict(v) for v in values],
                "status": status, "error": error}
        for key, value in (("conflict", list(conflict)), ("forward_target", forward_target), ("send_hook", send_hook)):
            if value:
                args[key] = value
        return self._write("settle_send", company_id, args)

    def correct_values(self, company_id, job_id, changes, document_id=None):
        """A person puts values right: {name: new value, or "" to remove it}, in one document, or without one in the first that
        has the name. The other documents of the job keep theirs. Written as the job put back with its values
        changed, a kind of event every version reads, then a step that names what was changed and never the values. False
        while the job is being read, or has a forward or a send waiting: those use the values as they were."""
        with self._lock, self.journal.writing():
            self._catch_up()
            job = self.view.get_job(company_id, job_id)
            if job is None or job.status in PENDING or job.forward_target or job.send_hook:
                return False
            old = self.view.list_field_values(company_id, job_id)
            values, left, where = [], dict(changes), {}
            for v in old:
                if v.name not in changes or v.document_id != where.setdefault(v.name, v.document_id if document_id is None else document_id):
                    values.append(NewValue(v.document_id, v.name, v.value))
                elif v.name in left and (new := left.pop(v.name)):  # the first of a name takes the new value, the rest go
                    values.append(NewValue(v.document_id, v.name, new))
            values += [NewValue(document_id or "", name, new) for name, new in left.items() if new]
            if [(v.name, v.value) for v in values] == [(v.name, v.value) for v in old]:
                return True
            self.restore_job(company_id, job_id, job.status, job.error, job.rule_conflict, "", values)
            self.add_event(company_id, job_id, "correct", "ok", 1, ", ".join(sorted(changes))[:200])
            return True

    # Tags, folders and notices (domain/entries.py): new kinds of event, so they need feature level 4.
    def put_entry(self, company_id, kind, name, settings):
        """Add one, or replace the one with this name."""
        settings = entries.validate(kind, name, settings)
        return self._write("put_entry", company_id, {"company_id": company_id, "kind": kind, "name": name, "settings": settings})

    def delete_entry(self, company_id, kind, name):
        return self._write("delete_entry", company_id, {"company_id": company_id, "kind": kind, "name": name})

    def add_hook(self, company_id, name, url, fields=(), keep=(), wait="10s", on_fail="hold"):
        _not_ours(name)
        return self._write("add_hook", company_id, {"company_id": company_id, "name": name, "url": url, "fields": list(fields),
                                                     "keep": list(keep), "wait": wait, "on_fail": on_fail})

    def delete_hook(self, company_id, name):
        return self._write("delete_hook", company_id, {"company_id": company_id, "name": name})

    def settle_delivery(self, company_id, job_id, ok, error=""):
        return self._write("settle_delivery", company_id, {"company_id": company_id, "job_id": job_id, "ok": ok, "error": error})

    def add_event(self, company_id, job_id, step, outcome, attempt=1, detail=""):
        return self._write("add_event", company_id, {
            "company_id": company_id, "job_id": job_id, "step": step, "outcome": outcome, "attempt": attempt, "detail": detail})

    def add_rule(self, company_id, name, action, target, conditions, enabled=True):
        return self._write("add_rule", company_id, {
            "company_id": company_id, "name": name, "action": action, "target": target,
            "conditions": [{"field": c.field, "pattern": c.pattern} for c in conditions], "enabled": enabled})

    def set_rule_enabled(self, company_id, rule_id, enabled):
        return self._write("set_rule_enabled", company_id, {"company_id": company_id, "rule_id": rule_id, "enabled": enabled})

    def delete_rule(self, company_id, rule_id):
        return self._write("delete_rule", company_id, {"company_id": company_id, "rule_id": rule_id})

    def add_target(self, company_id, name, address):
        return self._write("add_target", company_id, {"company_id": company_id, "name": name, "address": address})

    def delete_target(self, company_id, name):
        return self._write("delete_target", company_id, {"company_id": company_id, "name": name})

    # Plugins (docs/PLUGINS.md): new kinds of event, written only once the data folder is at feature level 2. A
    # module with more than one action on needs level 3 (domain/levels.py).
    def add_plugin(self, company_id, name, kind, settings):
        _not_ours(name)
        vet_plugin(name, kind, settings)  # the reason for a mistake comes before any question of level
        kind, settings = from_legacy(kind, dict(settings))
        return self._write("add_plugin", company_id, {"company_id": company_id, "name": name, "kind": kind,
                                                      "settings": settings})

    def delete_plugin(self, company_id, name):
        return self._write("delete_plugin", company_id, {"company_id": company_id, "name": name})
