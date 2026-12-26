"""Store adapter on a single SQLite file. Every query carries the company id.

This is a view (docs/ARCHITECTURE.md): it changes only while the journal applies an event
(applying()), with the event's ids and time, and it remembers the last event applied. A write at any
other time raises WriteOutsideJournal, so nothing can change state without a journal event."""
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from smpldoc.domain import entries
from smpldoc.domain.deliver import valid_address, valid_name
from smpldoc.domain.errors import HookError
from smpldoc.domain.hooks import validate_hook
from smpldoc.domain.plugins import MAX_PLUGINS, Plugin, from_legacy, out_action, to_legacy, validate_plugin
from smpldoc.domain.ids import new_id
from smpldoc.domain.models import Company, Condition, Document, Entry, Event, FieldValue, Hook, Job, PENDING, Rule, Target

MAX_RULES = 50
SCHEMA = """
CREATE TABLE IF NOT EXISTS company (id TEXT PRIMARY KEY, slug TEXT NOT NULL UNIQUE, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS job (
  id TEXT PRIMARY KEY, company_id TEXT NOT NULL REFERENCES company(id), source_id TEXT NOT NULL,
  status TEXT NOT NULL, sender TEXT NOT NULL, subject TEXT NOT NULL, raw_key TEXT NOT NULL,
  error TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
  recipient TEXT NOT NULL DEFAULT '', rule_conflict TEXT NOT NULL DEFAULT '', forward_target TEXT NOT NULL DEFAULT '',
  send_hook TEXT NOT NULL DEFAULT '', send_poll TEXT NOT NULL DEFAULT '', send_deadline INTEGER NOT NULL DEFAULT 0,
  UNIQUE (company_id, source_id));
CREATE TABLE IF NOT EXISTS document (
  id TEXT PRIMARY KEY, company_id TEXT NOT NULL, job_id TEXT NOT NULL REFERENCES job(id),
  filename TEXT NOT NULL, content_type TEXT NOT NULL, blob_key TEXT NOT NULL, size INTEGER NOT NULL,
  kind TEXT NOT NULL DEFAULT 'attachment');
CREATE TABLE IF NOT EXISTS field_value (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, company_id TEXT NOT NULL, job_id TEXT NOT NULL,
  document_id TEXT NOT NULL, name TEXT NOT NULL, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS event (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, company_id TEXT NOT NULL, job_id TEXT NOT NULL,
  step TEXT NOT NULL, outcome TEXT NOT NULL, attempt INTEGER NOT NULL, detail TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS rule (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE, company_id TEXT NOT NULL, name TEXT NOT NULL,
  action TEXT NOT NULL, target TEXT NOT NULL DEFAULT '', enabled INTEGER NOT NULL DEFAULT 1,
  conditions TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS forward_target (
  company_id TEXT NOT NULL, name TEXT NOT NULL, address TEXT NOT NULL, PRIMARY KEY (company_id, name));
CREATE TABLE IF NOT EXISTS webhook (
  company_id TEXT NOT NULL, name TEXT NOT NULL, url TEXT NOT NULL, settings TEXT NOT NULL, PRIMARY KEY (company_id, name));
CREATE TABLE IF NOT EXISTS plugin (
  company_id TEXT NOT NULL, name TEXT NOT NULL, kind TEXT NOT NULL, settings TEXT NOT NULL, PRIMARY KEY (company_id, name));
CREATE TABLE IF NOT EXISTS entry (
  company_id TEXT NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL, settings TEXT NOT NULL, PRIMARY KEY (company_id, kind, name));
CREATE TABLE IF NOT EXISTS journal_state (id INTEGER PRIMARY KEY CHECK (id = 1), applied INTEGER NOT NULL);
INSERT OR IGNORE INTO journal_state VALUES (1, 0);
-- Its own table, not a column of journal_state: 0.1.1 inserts exactly two values there (docs/UPGRADES.md).
CREATE TABLE IF NOT EXISTS feature_state (id INTEGER PRIMARY KEY CHECK (id = 1), level INTEGER NOT NULL);
INSERT OR IGNORE INTO feature_state VALUES (1, 1);
"""
# Where a light search looks (list_jobs text=...).
MATCH = "LIKE ? ESCAPE '\\'"
SEARCHED = (f"lower(sender) {MATCH}", f"lower(subject) {MATCH}", f"lower(recipient) {MATCH}",
            f"EXISTS (SELECT 1 FROM document d WHERE d.job_id = job.id AND lower(d.filename) {MATCH})",
            f"EXISTS (SELECT 1 FROM field_value v WHERE v.job_id = job.id AND lower(v.value) {MATCH})")
# Columns added after the first release of the schema: an older database file gains them on open.
ADDED = {"job": [("recipient", "TEXT NOT NULL DEFAULT ''"), ("rule_conflict", "TEXT NOT NULL DEFAULT ''"),
                 ("forward_target", "TEXT NOT NULL DEFAULT ''"), ("send_hook", "TEXT NOT NULL DEFAULT ''"),
                 ("send_poll", "TEXT NOT NULL DEFAULT ''"), ("send_deadline", "INTEGER NOT NULL DEFAULT 0")],
         "document": [("kind", "TEXT NOT NULL DEFAULT 'attachment'")]}
JOB = "id, company_id, source_id, status, sender, subject, raw_key, error, created_at, recipient, rule_conflict, forward_target, send_hook, send_poll, send_deadline"
RULE = "id, company_id, name, action, target, enabled, conditions, created_at"
FINAL = ("ready", "held", "closed")


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


# What the journal builds: compared by `preflight` with a fresh rebuild (docs/UPGRADES.md).
VIEW_TABLES = ("company", "job", "document", "field_value", "event", "rule", "forward_target", "entry", "feature_state")


def _snapshot(db):
    """{table: (columns, rows in rowid order)} for every view table the database has."""
    out = {}
    for t in VIEW_TABLES:
        cols = [r[1] for r in db.execute(f"PRAGMA table_info({t})")]
        if cols:
            out[t] = (cols, db.execute(f"SELECT {', '.join(cols)} FROM {t} ORDER BY rowid").fetchall())
    return out


def read_snapshot(path):
    """(events applied, feature level, tables) of a database file, opened read only and read in one
    transaction, so it is safe beside the running container. Older files have no feature_state: level 1."""
    from urllib.parse import quote
    db = sqlite3.connect(f"file:{quote(os.path.abspath(path))}?mode=ro", uri=True, timeout=10, isolation_level=None)
    try:
        db.execute("BEGIN")
        applied = db.execute("SELECT applied FROM journal_state WHERE id = 1").fetchone()[0]
        tables = _snapshot(db)
        cols, rows = tables.get("feature_state", ((), []))
        level = rows[0][cols.index("level")] if rows else 1
        return applied, level, tables
    finally:
        db.close()


def snapshot_differences(live, rebuilt):
    """The tables whose rows differ, compared on the columns both have (an older file lacks newer ones)."""
    differ = []
    for t, (cols, rows) in live.items():
        if t not in rebuilt:
            continue
        rcols, rrows = rebuilt[t]
        both = [c for c in cols if c in rcols]
        mine, theirs = [cols.index(c) for c in both], [rcols.index(c) for c in both]
        if [tuple(r[i] for i in mine) for r in rows] != [tuple(r[i] for i in theirs) for r in rrows]:
            differ.append(t)
    return differ


class WriteOutsideJournal(RuntimeError):
    """State may change only while the journal applies an event (docs/ARCHITECTURE.md)."""


class _Apply:
    """One event being applied: hands out the ids it creates (new ones, recorded, or the recorded ones
    again on replay) and its one time."""

    def __init__(self, ids, at):
        self._replay = list(ids) if ids is not None else None
        self.ids, self.at = [], at

    def new_id(self):
        i = self._replay.pop(0) if self._replay is not None else new_id()
        self.ids.append(i)
        return i


def _journaled(method):
    def guarded(self, *args, **kwargs):
        if self._apply is None:
            raise WriteOutsideJournal(f"{method.__name__} changes state: go through the journal (JournaledStore)")
        return method(self, *args, **kwargs)
    guarded.__name__ = method.__name__
    guarded.__wrapped_journal__ = True
    return guarded


def _job(r):
    return Job(*r[:9], recipient=r[9], rule_conflict=tuple(x for x in r[10].split(",") if x), forward_target=r[11], send_hook=r[12],
               send_poll=r[13], send_deadline=r[14])


def _plugin(row):
    kind, settings = from_legacy(row[2], json.loads(row[3]))
    return Plugin(row[0], row[1], kind, settings)


def _hook(r):
    s = json.loads(r[3])
    return Hook(r[0], r[1], r[2], tuple(s["fields"]), tuple(s["keep"]), s["wait"], s["on_fail"])


def _rule(r):
    return Rule(r[0], r[1], r[2], r[3], r[4], bool(r[5]), tuple(Condition(f, p) for f, p in json.loads(r[6])), r[7])


class SqliteStore:
    def __init__(self, path=":memory:"):
        self._apply = None
        self.db = sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=10)
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript(SCHEMA)
        for table, cols in ADDED.items():
            have = {r[1] for r in self.db.execute(f"PRAGMA table_info({table})")}
            for name, decl in cols:
                if name not in have:
                    self.db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")

    def close(self):
        self.db.close()

    # ---- the journal's side ------------------------------------------------------------------
    @contextmanager
    def applying(self, ids=None, at=None):
        """A write transaction for one event. Writes are allowed only inside. Nothing is kept unless
        commit(seq) is called; leaving without it, or with an error, rolls everything back."""
        if self._apply is not None:
            raise RuntimeError("already applying an event")
        self.db.execute("BEGIN IMMEDIATE")
        self._apply = _Apply(ids, at or _now())
        try:
            yield self._apply
        finally:
            self._apply = None
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")

    def commit(self, seq):
        self.db.execute("UPDATE journal_state SET applied = ? WHERE id = 1", (seq,))
        self.db.execute("COMMIT")

    def applied(self):
        return self.db.execute("SELECT applied FROM journal_state WHERE id = 1").fetchone()[0]

    def snapshot(self):
        return _snapshot(self.db)

    def feature_level(self):
        """docs/UPGRADES.md: 1 until the operator raises it."""
        return self.db.execute("SELECT level FROM feature_state WHERE id = 1").fetchone()[0]

    @_journaled
    def set_feature_level(self, level):
        return self.db.execute("UPDATE feature_state SET level = ? WHERE id = 1 AND level < ?",
                               (level, level)).rowcount > 0

    def has_data(self):
        return any(self.db.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone() for t in ("company", "job", "rule", "forward_target", "webhook", "plugin", "entry"))

    def _new_id(self):
        return self._apply.new_id()

    def _stamp(self):
        return self._apply.at

    @contextmanager
    def _tx(self):
        self.db.execute("SAVEPOINT op")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK TO op")
            self.db.execute("RELEASE op")
            raise
        self.db.execute("RELEASE op")

    # ---- companies and jobs -------------------------------------------------------------
    @_journaled
    def add_company(self, slug, name):
        try:
            c = Company(self._new_id(), slug, name)
            self.db.execute("INSERT INTO company VALUES (?,?,?)", (c.id, c.slug, c.name))
            return c
        except sqlite3.IntegrityError:
            raise ValueError(f"company slug {slug!r} already exists") from None

    def find_company_by_slug(self, slug):
        row = self.db.execute("SELECT id, slug, name FROM company WHERE slug = ?", (slug,)).fetchone()
        return Company(*row) if row else None

    def list_companies(self):
        return [Company(*r) for r in self.db.execute("SELECT id, slug, name FROM company ORDER BY slug")]

    def get_company(self, company_id):
        row = self.db.execute("SELECT id, slug, name FROM company WHERE id = ?", (company_id,)).fetchone()
        return Company(*row) if row else None

    @_journaled
    def create_job(self, company_id, source_id, sender, subject, raw_key, status, documents, recipient=""):
        with self._tx():
            row = self.db.execute(f"SELECT {JOB} FROM job WHERE company_id = ? AND source_id = ?", (company_id, source_id)).fetchone()
            if row:
                return _job(row), False
            job = Job(self._new_id(), company_id, source_id, status, sender, subject, raw_key, "", self._stamp(), recipient)
            self.db.execute("INSERT INTO job (id, company_id, source_id, status, sender, subject, raw_key, error, created_at, recipient) VALUES (?,?,?,?,?,?,?,?,?,?)",
                            (job.id, company_id, source_id, status, sender, subject, raw_key, "", job.created_at, recipient))
            for d in documents:
                self.db.execute("INSERT INTO document (id, company_id, job_id, filename, content_type, blob_key, size, kind) VALUES (?,?,?,?,?,?,?,?)",
                                (self._new_id(), company_id, job.id, d.filename, d.content_type, d.blob_key, d.size, d.kind))
            return job, True

    def get_job(self, company_id, job_id):
        row = self.db.execute(f"SELECT {JOB} FROM job WHERE company_id = ? AND id = ?", (company_id, job_id)).fetchone()
        return _job(row) if row else None

    def list_jobs(self, company_id, status=None, text=None):
        sql, args = f"SELECT {JOB} FROM job WHERE company_id = ?", [company_id]
        if status:
            sql, args = sql + " AND status = ?", args + [status]
        # A light search: every word must appear, in any case, in the sender, subject, recipient, a file
        # name or a value read from the job. Wildcards in the words are plain text.
        for word in (text or "").split()[:8]:
            like = "%" + word.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            sql += " AND (" + " OR ".join(SEARCHED) + ")"
            args += [like] * len(SEARCHED)
        return [_job(r) for r in self.db.execute(sql + " ORDER BY id", args)]

    def list_pending(self):
        marks = ",".join("?" * len(PENDING))
        return [_job(r) for r in self.db.execute(f"SELECT {JOB} FROM job WHERE status IN ({marks}) ORDER BY id", PENDING)]

    def list_to_deliver(self):
        return [_job(r) for r in self.db.execute(f"SELECT {JOB} FROM job WHERE status = 'ready' AND forward_target != '' ORDER BY id")]

    def list_to_send(self):
        return [_job(r) for r in self.db.execute(f"SELECT {JOB} FROM job WHERE status = 'ready' AND send_hook != '' ORDER BY id")]

    @_journaled
    def set_status(self, company_id, job_id, status, error=""):
        self.db.execute("UPDATE job SET status = ?, error = ? WHERE company_id = ? AND id = ?", (status, error, company_id, job_id))

    def list_documents(self, company_id, job_id):
        return [Document(*r) for r in self.db.execute(
            "SELECT id, company_id, job_id, filename, content_type, blob_key, size, kind FROM document "
            "WHERE company_id = ? AND job_id = ? ORDER BY rowid", (company_id, job_id))]

    @_journaled
    def complete_job(self, company_id, job_id, values, status="ready", conflict=(), forward_target="", send_hook=""):
        if status not in FINAL:
            raise ValueError(f"a finished job is {', '.join(FINAL)}, not {status!r}")
        marks = ",".join("?" * len(PENDING))
        with self._tx():
            row = self.db.execute(f"SELECT 1 FROM job WHERE company_id = ? AND id = ? AND status IN ({marks})", (company_id, job_id, *PENDING)).fetchone()
            if not row:
                return False
            self.db.execute("DELETE FROM field_value WHERE company_id = ? AND job_id = ?", (company_id, job_id))  # a reprocess replaces
            for v in values:
                self.db.execute("INSERT INTO field_value (company_id, job_id, document_id, name, value) VALUES (?,?,?,?,?)",
                                (company_id, job_id, v.document_id, v.name, v.value))
            self.db.execute("UPDATE job SET status = ?, error = '', rule_conflict = ?, forward_target = ?, send_hook = ? WHERE company_id = ? AND id = ?",
                            (status, ",".join(conflict), forward_target, send_hook, company_id, job_id))
            return True

    @_journaled
    def move_job(self, company_id, job_id, from_statuses, to_status, forward_target=None, clear_conflict=True, send_hook=None):
        marks = ",".join("?" * len(from_statuses))
        cur = self.db.execute(
            "UPDATE job SET status = ?, error = '', rule_conflict = CASE WHEN ? THEN '' ELSE rule_conflict END, "
            "forward_target = COALESCE(?, forward_target), send_hook = COALESCE(?, send_hook) "
            f"WHERE company_id = ? AND id = ? AND status IN ({marks})",
            (to_status, 1 if clear_conflict else 0, forward_target, send_hook, company_id, job_id, *from_statuses))
        return cur.rowcount > 0

    @_journaled
    def restore_job(self, company_id, job_id, status, error, rule_conflict, forward_target, values, to_seq=0, send_hook="",
                    send_poll="", send_deadline=0):
        """Put a job back as it was at event to_seq (job-rewind). Documents never change, so only the
        job's own fields and its values are restored. False if there is no such job."""
        with self._tx():
            cur = self.db.execute("UPDATE job SET status = ?, error = ?, rule_conflict = ?, forward_target = ?, send_hook = ?, "
                                  "send_poll = ?, send_deadline = ? WHERE company_id = ? AND id = ?",
                                  (status, error, ",".join(rule_conflict), forward_target, send_hook, send_poll, send_deadline,
                                   company_id, job_id))
            if cur.rowcount == 0:
                return False
            self.db.execute("DELETE FROM field_value WHERE company_id = ? AND job_id = ?", (company_id, job_id))
            for v in values:
                self.db.execute("INSERT INTO field_value (company_id, job_id, document_id, name, value) VALUES (?,?,?,?,?)",
                                (company_id, job_id, v.document_id, v.name, v.value))
            return True

    @_journaled
    def settle_delivery(self, company_id, job_id, ok, error=""):
        if ok:
            cur = self.db.execute("UPDATE job SET status = 'done', forward_target = '', error = '' WHERE company_id = ? AND id = ? AND status = 'ready' AND forward_target != ''", (company_id, job_id))
        else:
            cur = self.db.execute("UPDATE job SET forward_target = '', error = ? WHERE company_id = ? AND id = ? AND status = 'ready' AND forward_target != ''", (error, company_id, job_id))
        return cur.rowcount > 0

    @_journaled
    def wait_send(self, company_id, job_id, poll_url, deadline):
        return self.db.execute("UPDATE job SET send_poll = ?, send_deadline = ? WHERE company_id = ? AND id = ? "
                               "AND status = 'ready' AND send_hook != ''", (poll_url, int(deadline), company_id, job_id)).rowcount > 0

    @_journaled
    def settle_send(self, company_id, job_id, ok, values=(), status="ready", error="", conflict=(), forward_target="", send_hook=""):
        """Settle a queued call. An answer's own rules may also close the job, flag a conflict, or queue a
        forward or the next webhook, in the same event."""
        if status not in (("ready", "held", "closed") if ok else ("ready", "held")):
            raise ValueError(f"after a send a job is ready or held (or closed by its answer's rules), not {status!r}")
        with self._tx():
            row = self.db.execute("SELECT send_hook FROM job WHERE company_id = ? AND id = ? AND status = 'ready' AND send_hook != ''",
                                  (company_id, job_id)).fetchone()
            if not row:
                return False
            if ok:  # a new answer from the same webhook replaces the last one
                prefix = row[0] + "."
                self.db.execute("DELETE FROM field_value WHERE company_id = ? AND job_id = ? AND substr(name, 1, ?) = ?",
                                (company_id, job_id, len(prefix), prefix))
                for v in values:
                    self.db.execute("INSERT INTO field_value (company_id, job_id, document_id, name, value) VALUES (?,?,?,?,?)",
                                    (company_id, job_id, v.document_id, v.name, v.value))
            self.db.execute("UPDATE job SET status = ?, send_hook = ?, send_poll = '', send_deadline = 0, error = ?, "
                            "rule_conflict = ?, forward_target = ? WHERE company_id = ? AND id = ?",
                            (status, send_hook, error, ",".join(conflict), forward_target, company_id, job_id))
            return True

    def list_field_values(self, company_id, job_id):
        return [FieldValue(*r) for r in self.db.execute(
            "SELECT company_id, job_id, document_id, name, value FROM field_value WHERE company_id = ? AND job_id = ? ORDER BY seq", (company_id, job_id))]

    @_journaled
    def add_event(self, company_id, job_id, step, outcome, attempt=1, detail=""):
        self.db.execute("INSERT INTO event (company_id, job_id, step, outcome, attempt, detail, at) VALUES (?,?,?,?,?,?,?)",
                        (company_id, job_id, step, outcome, attempt, detail, self._stamp()))

    def list_events(self, company_id, job_id):
        return [Event(*r) for r in self.db.execute(
            "SELECT company_id, job_id, step, outcome, attempt, detail, at FROM event WHERE company_id = ? AND job_id = ? ORDER BY seq", (company_id, job_id))]

    def list_event_times(self, company_id, since):
        return [tuple(r) for r in self.db.execute(
            "SELECT e.job_id, e.step, e.outcome, e.at FROM event e JOIN job j ON j.id = e.job_id AND j.company_id = e.company_id"
            " WHERE e.company_id = ? AND j.created_at >= ? ORDER BY e.seq", (company_id, since))]

    # ---- rules ---------------------------------------------------------------------------
    @_journaled
    def add_rule(self, company_id, name, action, target, conditions, enabled=True):
        with self._tx():
            if self.db.execute("SELECT COUNT(*) FROM rule WHERE company_id = ?", (company_id,)).fetchone()[0] >= MAX_RULES:
                raise ValueError(f"a company can have at most {MAX_RULES} rules")
            r = Rule(self._new_id(), company_id, name, action, target, enabled, tuple(Condition(c.field, c.pattern) for c in conditions), self._stamp())
            self.db.execute("INSERT INTO rule (id, company_id, name, action, target, enabled, conditions, created_at) VALUES (?,?,?,?,?,?,?,?)",
                            (r.id, company_id, name, action, target, int(enabled), json.dumps([[c.field, c.pattern] for c in r.conditions]), r.created_at))
            return r

    def list_rules(self, company_id, enabled_only=False):
        sql = f"SELECT {RULE} FROM rule WHERE company_id = ?" + (" AND enabled = 1" if enabled_only else "") + " ORDER BY seq"
        return [_rule(r) for r in self.db.execute(sql, (company_id,))]

    def get_rule(self, company_id, rule_id):
        row = self.db.execute(f"SELECT {RULE} FROM rule WHERE company_id = ? AND id = ?", (company_id, rule_id)).fetchone()
        return _rule(row) if row else None

    @_journaled
    def set_rule_enabled(self, company_id, rule_id, enabled):
        return self.db.execute("UPDATE rule SET enabled = ? WHERE company_id = ? AND id = ?", (int(enabled), company_id, rule_id)).rowcount > 0

    @_journaled
    def delete_rule(self, company_id, rule_id):
        return self.db.execute("DELETE FROM rule WHERE company_id = ? AND id = ?", (company_id, rule_id)).rowcount > 0

    # ---- forward targets -------------------------------------------------------------------
    @_journaled
    def add_target(self, company_id, name, address):
        if not valid_name(name):
            raise ValueError("a target name is lowercase letters, digits and dashes")
        if not valid_address(address):
            raise ValueError("that is not a valid email address")
        try:
            self.db.execute("INSERT INTO forward_target VALUES (?,?,?)", (company_id, name, address))
        except sqlite3.IntegrityError:
            raise ValueError(f"a target named {name!r} already exists") from None
        return Target(company_id, name, address)

    def get_target(self, company_id, name):
        row = self.db.execute("SELECT company_id, name, address FROM forward_target WHERE company_id = ? AND name = ?", (company_id, name)).fetchone()
        return Target(*row) if row else None

    def list_targets(self, company_id):
        return [Target(*r) for r in self.db.execute("SELECT company_id, name, address FROM forward_target WHERE company_id = ? ORDER BY name", (company_id,))]

    @_journaled
    def delete_target(self, company_id, name):
        return self.db.execute("DELETE FROM forward_target WHERE company_id = ? AND name = ?", (company_id, name)).rowcount > 0

    # ---- webhooks (docs/INTEGRATIONS.md) ---------------------------------------------------
    @_journaled
    def add_hook(self, company_id, name, url, fields=(), keep=(), wait="10s", on_fail="hold"):
        try:
            name, url, fields, keep, wait, on_fail = validate_hook(name, url, fields, keep, wait, on_fail)
        except HookError as e:
            raise ValueError(str(e)) from None
        taken = self.get_plugin(company_id, name)
        if taken and out_action(taken):
            raise ValueError(f"an upload plugin is already named {name!r}; a send rule names one or the other, so pick another name")
        settings = json.dumps({"fields": list(fields), "keep": list(keep), "wait": wait, "on_fail": on_fail})
        try:
            self.db.execute("INSERT INTO webhook VALUES (?,?,?,?)", (company_id, name, url, settings))
        except sqlite3.IntegrityError:
            raise ValueError(f"a webhook named {name!r} already exists") from None
        return Hook(company_id, name, url, fields, keep, wait, on_fail)

    def get_hook(self, company_id, name):
        row = self.db.execute("SELECT company_id, name, url, settings FROM webhook WHERE company_id = ? AND name = ?", (company_id, name)).fetchone()
        return _hook(row) if row else None

    def list_hooks(self, company_id):
        return [_hook(r) for r in self.db.execute("SELECT company_id, name, url, settings FROM webhook WHERE company_id = ? ORDER BY name", (company_id,))]

    @_journaled
    def delete_hook(self, company_id, name):
        return self.db.execute("DELETE FROM webhook WHERE company_id = ? AND name = ?", (company_id, name)).rowcount > 0

    # ---- plugins (docs/PLUGINS.md) -------------------------------------------------------------
    @_journaled
    def add_plugin(self, company_id, name, kind, settings):
        settings = validate_plugin(name, kind, settings)  # PluginError: the reason, safe to show
        kind = from_legacy(kind, {})[0]
        if out_action(Plugin(company_id, name, kind, settings)) and self.get_hook(company_id, name):
            raise ValueError(f"a webhook is already named {name!r}; a send rule names one or the other, so pick another name")
        if self.db.execute("SELECT COUNT(*) FROM plugin WHERE company_id = ?", (company_id,)).fetchone()[0] >= MAX_PLUGINS:
            raise ValueError(f"a company can have at most {MAX_PLUGINS} plugins")
        try:
            # A setup with one action is kept in the shape 0.1.4 and 0.1.5 read, so a rollback runs it as before.
            row_kind, row_settings = to_legacy(kind, settings) or (kind, settings)
            self.db.execute("INSERT INTO plugin VALUES (?,?,?,?)", (company_id, name, row_kind, json.dumps(row_settings, sort_keys=True)))
        except sqlite3.IntegrityError:
            raise ValueError(f"a plugin named {name!r} already exists") from None
        return Plugin(company_id, name, kind, settings)

    def get_plugin(self, company_id, name):
        """A database written before modules holds s3-watch and s3-put rows; they are read as the s3 module."""
        row = self.db.execute("SELECT company_id, name, kind, settings FROM plugin WHERE company_id = ? AND name = ?",
                              (company_id, name)).fetchone()
        return _plugin(row) if row else None

    def list_plugins(self, company_id=None):
        """One company's plugins, or every company's (the container runs them all)."""
        where, args = ("WHERE company_id = ?", (company_id,)) if company_id is not None else ("", ())
        return [_plugin(r) for r in
                self.db.execute(f"SELECT company_id, name, kind, settings FROM plugin {where} ORDER BY company_id, name", args)]  # noqa: S608 - fixed text

    @_journaled
    def delete_plugin(self, company_id, name):
        return self.db.execute("DELETE FROM plugin WHERE company_id = ? AND name = ?", (company_id, name)).rowcount > 0

    # ---- tags, folders and notices (domain/entries.py) --------------------------------------------
    @_journaled
    def put_entry(self, company_id, kind, name, settings):
        settings = entries.validate(kind, name, settings)
        others = self.db.execute("SELECT COUNT(*) FROM entry WHERE company_id = ? AND kind = ? AND name != ?",
                                 (company_id, kind, name)).fetchone()[0]
        if others >= entries.MAX_ENTRIES[kind]:
            raise ValueError(f"a mailbox can have at most {entries.MAX_ENTRIES[kind]} of these")
        self.db.execute("INSERT INTO entry VALUES (?,?,?,?) ON CONFLICT (company_id, kind, name) DO UPDATE SET settings = excluded.settings",
                        (company_id, kind, name, json.dumps(settings, sort_keys=True)))
        return Entry(company_id, kind, name, settings)

    @_journaled
    def delete_entry(self, company_id, kind, name):
        return self.db.execute("DELETE FROM entry WHERE company_id = ? AND kind = ? AND name = ?", (company_id, kind, name)).rowcount > 0

    def list_entries(self, company_id, kind):
        return [Entry(r[0], r[1], r[2], json.loads(r[3])) for r in self.db.execute(
            "SELECT company_id, kind, name, settings FROM entry WHERE company_id = ? AND kind = ? ORDER BY name", (company_id, kind))]

    def list_named_values(self, company_id, names):
        """{job id: {name: [values]}} for a few names over all of a company's jobs, in one query: what a list page shows."""
        out = {}
        for job_id, name, value in self.db.execute(
                f"SELECT job_id, name, value FROM field_value WHERE company_id = ? AND name IN ({','.join('?' * len(names))}) ORDER BY seq",  # noqa: S608
                (company_id, *names)):
            out.setdefault(job_id, {}).setdefault(name, []).append(value)
        return out
