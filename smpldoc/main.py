"""Entry point: `python -m smpldoc [run | status | check-config | link [--label NAME] | setup | users | user-add EMAIL NAME ROLE | user-reset EMAIL | user-disable EMAIL | user-enable EMAIL | user-role EMAIL ROLE | sessions-revoke | journal-verify | preflight | report [--logs FILE] | feature-level [raise] | restore | storage-copy --to s3|folder | replay --to SEQ FILE | job-rewind COMPANY JOB SEQ | bundle-validate FOLDER | add-company SLUG NAME | jobs COMPANY | job COMPANY JOB_ID]`.
Exit codes: 0 ok, 1 command failed, 2 bad usage or settings, 3 refused to start (exposure)."""
import json
import os
import re
import signal
import sys
import threading
import time
from datetime import datetime, timezone

from smpldoc import __version__
from smpldoc.adapters.fs_blob import FileBlob
from smpldoc.adapters.fs_bundle_store import FileBundleStore
from smpldoc.adapters.fs_bundle import BundleReadError, read_bundle_dir
from smpldoc.adapters.plain_text import PlainTextExtractor
from smpldoc.adapters.rules_guard import GuardedEvaluator, GuardedPicker
from smpldoc.adapters.s3_inbox import InboxError, InboxRefused
from smpldoc.cli_admin import COMMANDS as ADMIN_COMMANDS, clean, run_admin
from smpldoc.desk_cli import COMMANDS as DESK_COMMANDS, reindex, run_desk
from smpldoc.adapters.relay_pull import RelayAuthError, RelayBusy, RelayError
from smpldoc.adapters.sqlite_store import SqliteStore
from smpldoc.adapters.text_index import TextIndex
from smpldoc.config import ConfigError, load
from smpldoc.domain import bundle, levels
from smpldoc.domain.levels import JournalTooNew
from smpldoc.domain.runner import Runner
from smpldoc.domain.trend import CollectTrend, ReadingTrend
from smpldoc.exposure import ExposureError, check_exposure, probe_host, self_check
from smpldoc.health import Health, health_route
from smpldoc.http_server import Heartbeat, Route, build_server, default_routes, supervise
from smpldoc.logs import Log
from smpldoc.collect import Collector
from smpldoc.adapters.webhook_out import WebhookOut
from smpldoc.mail_source import build_mail_in, build_mail_out
from smpldoc.sizing import sizer
from smpldoc.portal.cli import COMMANDS as PEOPLE_COMMANDS, open_accounts, run_people
from smpldoc.flow_cli import COMMANDS as FLOW_COMMANDS, run_flows
from smpldoc.plugin_cli import COMMANDS as PLUGIN_COMMANDS, run_plugins

SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_clean = clean
COUNTS = ("completed", "failed", "held", "skipped", "rejected", "deferred", "delivered", "delivery_failed")


class _NoMetrics:
    def collected(self, summary, seconds=0.0): pass
    def failed(self): pass
    def handled(self, summary): pass
    def paced(self, seconds): pass


def run_loop(runner, beat, poll_seconds, wait, log, collect=None, metrics=None, timer=time.monotonic, after_cycle=None, pulse=None):
    """Run cycles until `wait(seconds)` says stop. A crash (BaseException) is never swallowed.
    `collect` (smpldoc.collect.Collector) carries "collect now" asks from the portal; `metrics`
    (smpldoc.metrics.Metrics) records each collection for the /metrics page; `after_cycle` runs after
    each cycle that worked (the canary's watch, smpldoc/canary.py); `pulse` (smpldoc/watchdog.py) is busy
    during a cycle and rests while the loop waits, so only a cycle that stops moving counts as a hang."""
    metrics = metrics or _NoMetrics()
    if pulse is not None:
        inner = wait

        def wait(seconds):
            pulse.rest()
            return inner(seconds)
    def cycle(**how):
        try:
            return runner.run_once(**how)
        except Exception as exc:  # the mail source may be down while a plugin's files were handled: count those jobs
            done = getattr(exc, "summary", None)
            if done is not None:
                metrics.handled(done)
            raise

    errors = 0
    while True:
        if pulse is not None:
            pulse.tick()
        now = collect.take() if collect else False
        started = timer()
        try:
            summary = cycle(collect_now=True) if now else cycle()
            if now:
                collect.record(ok=True, remaining=getattr(getattr(runner, "mail", None), "collect_now_remaining", None))
        except RelayBusy as busy:
            if now:  # collect now is used up for the moment: say so, then carry on at the usual pace
                beat.beat()
                errors = 0
                collect.record(ok=False, retry_after=busy.retry_after)
                log({"lane": "engine", "component": "engine.mail_in", "event": "collect_now_used_up", "seconds": busy.retry_after})
                metrics.paced(busy.retry_after)
                if wait(poll_seconds):
                    return
                continue
            # paced by the relay: healthy, just wait as told (capped)
            beat.beat()
            errors = 0
            seconds = min(max(busy.retry_after, 1), 3900)
            if collect is not None:
                collect.paced(busy.retry_after)
            log({"lane": "engine", "component": "engine.mail_in", "event": "relay_waiting", "seconds": seconds})
            metrics.paced(seconds)
            if wait(seconds):
                return
            continue
        except RelayError as exc:
            errors += 1
            if now:
                collect.record(ok=False)
            metrics.failed()
            if isinstance(exc, RelayAuthError):
                log({"lane": "engine", "component": "engine.mail_in", "event": "relay_error", "level": "error",
                     "code": "SD-MAIL-102", "error": type(exc).__name__})
            else:
                log({"lane": "engine", "component": "engine.mail_in", "event": "relay_error", "level": "warn",
                     "code": "SD-MAIL-101", "error": type(exc).__name__})
        except InboxError as exc:
            errors += 1
            metrics.failed()
            refused = isinstance(exc, InboxRefused)
            log({"lane": "engine", "component": "engine.mail_in", "event": "inbox_error", "level": "error" if refused else "warn",
                 "code": "SD-MAIL-105" if refused else "SD-MAIL-101", "error": type(exc).__name__})
        except Exception as exc:  # the message may hold document text: log the class only
            errors += 1
            metrics.failed()
            log({"lane": "engine", "component": "engine.runner", "event": "cycle_error", "level": "error",
                 "code": "SD-RUN-101", "error": type(exc).__name__})
        else:
            errors = 0
            beat.beat()
            if collect is not None and not now:
                collect.collected()
            metrics.collected(summary, timer() - started)
            log({"lane": "engine", "component": "engine.runner", "event": "cycle", **{k: getattr(summary, k, 0) for k in COUNTS}})
            if after_cycle is not None:
                after_cycle()
        if wait(poll_seconds * min(2 ** errors, 8) if errors else poll_seconds):
            return


def _objects(config, env):
    from smpldoc.adapters.aws_creds import CredentialProvider
    from smpldoc.adapters.s3_storage import StorageObjects
    return StorageObjects(config.storage_bucket, config.storage_region, CredentialProvider(env), endpoint=config.storage_endpoint,
                     prefix=config.storage_prefix)


def _journal(config, env):
    """Where the journal lives (docs/ARCHITECTURE.md): the data folder, or a bucket."""
    if config.storage == "s3":
        from smpldoc.adapters.s3_storage import S3Journal
        return S3Journal(_objects(config, env), lock_file=os.path.join(config.data_dir, "journal.lock"))
    from smpldoc.adapters.fs_journal import FileJournal
    return FileJournal(config.data_dir)


def _events(config, env):
    """Read every event without taking the writer's lock (verify, restore, replay)."""
    if config.storage == "s3":
        from smpldoc.adapters.s3_storage import S3Journal
        return S3Journal(_objects(config, env)).read()
    from smpldoc.adapters.fs_journal import read_events
    return read_events(config.data_dir)


def _files(config, env):
    """(blob, bundles): originals and bundles, in the data folder or the bucket."""
    if config.storage == "s3":
        from smpldoc.adapters.s3_storage import S3Blob, S3BundleStore
        o = _objects(config, env)
        return S3Blob(o), S3BundleStore(o)
    return FileBlob(os.path.join(config.data_dir, "blobs")), FileBundleStore(os.path.join(config.data_dir, "bundles"))


def _open(config, actor="cli", env=None):
    """The store, journaled: every change is an event in the journal first (docs/ARCHITECTURE.md). The
    database is always on the local disk; the journal is wherever SMPLDOC_STORAGE says."""
    from smpldoc.domain.journaled_store import JournaledStore
    os.makedirs(config.data_dir, mode=0o700, exist_ok=True)
    return JournaledStore(SqliteStore(os.path.join(config.data_dir, "smpldoc.db")), _journal(config, env or os.environ), actor=actor,
                          scratch=lambda: SqliteStore(":memory:"))


def _relay_info(config):
    from urllib.parse import urlsplit
    return {"source": config.mail_source, "linked": bool(config.relay_token),
            "relay_host": urlsplit(config.relay_url).hostname if config.relay_url else ""}


def _container_running(data_dir):
    """The running container holds <data dir>/run.lock for its whole life (see main's run path)."""
    import fcntl
    path = os.path.join(data_dir, "run.lock")
    if not os.path.exists(path):
        return False
    with open(path, "a") as f:
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    return False


def _restore(config, env, out, err) -> int:
    """Rebuild the database from the journal (docs/ARCHITECTURE.md). The old file is kept aside."""
    from smpldoc.domain.journal import verify
    if _container_running(config.data_dir):
        print("the container is running on this data folder: stop the container first, then restore", file=err)
        return 1
    ok, good, bad, why = verify(_events(config, env))
    if not ok:
        print(f"journal broken at event {bad}: {why}. Nothing was changed.", file=err)
        return 1
    db = os.path.join(config.data_dir, "smpldoc.db")
    if os.path.exists(db):
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(db + suffix):
                os.rename(db + suffix, f"{db}.before-restore-{stamp}{suffix}")
    store = _open(config, env=env)
    try:
        print(f"restored {store.view.applied()} events into {db}", file=out)
    finally:
        store.close()
    return 0


def _replay(args, config, env, out, err) -> int:
    """Write the state as of one event to a separate database file, for looking at. Changes nothing."""
    from smpldoc.domain.journaled_store import replay_into
    if len(args) != 3 or args[0] != "--to" or not args[1].isdigit():
        print("usage: replay --to SEQ NEW_FILE.db", file=err)
        return 2
    seq, path = int(args[1]), args[2]
    if os.path.exists(path):
        print(f"{path} exists: replay writes only to a new file", file=err)
        return 1
    view = SqliteStore(path)
    try:
        replay_into(view, _events(config, env), to=seq)
        print(f"wrote the state as of event {view.applied()} to {path}", file=out)
    finally:
        view.close()
    return 0


def _preflight(env, out) -> int:
    """docs/UPGRADES.md: check the data with this image before switching to it. Reads only."""
    report = _preflight_report(env)
    json.dump(report, out, indent=2)
    out.write("\n")
    return 1 if report["result"] == "fail" else 0


def _preflight_report(env):
    from smpldoc import preflight
    try:
        load(env)
        problem = ""
    except ConfigError as e:
        problem = str(e)
    try:
        config = load(env, need_relay=False)
    except ConfigError:
        config = None
    bundles = db = None
    events = (lambda: ())
    if config is not None:
        db, events = os.path.join(config.data_dir, "smpldoc.db"), (lambda: _events(config, env))
        if config.storage == "s3":
            from smpldoc.adapters.s3_storage import S3BundleStore
            bundles = S3BundleStore(_objects(config, env))
        elif os.path.isdir(os.path.join(config.data_dir, "bundles")):  # never create it: preflight writes nothing
            bundles = FileBundleStore(os.path.join(config.data_dir, "bundles"))
    return preflight.run(problem, config, events, bundles, db)


def _report(args, env, out, err, stdin) -> int:
    """docs/UPGRADES.md, "Report a problem": a redacted support file. Reads only."""
    import sqlite3
    from smpldoc import canary, report
    from smpldoc.domain.canary import judge
    try:
        source = report.parse_args(args)
    except report.ReportUsage as e:
        print(str(e), file=err)
        return 2
    logs = None
    if source is not None:
        try:
            if source == "-":
                logs = report.read_logs(stdin or sys.stdin)
            else:
                with open(source, encoding="utf-8", errors="replace") as f:
                    logs = report.read_logs(f)
        except OSError as e:
            print(f"cannot read the log file: {e.strerror}", file=err)
            return 1
    try:
        config = load(env, need_relay=False)
    except ConfigError:
        config = None
    switch, states, running = None, [], False
    if config is not None and os.path.isdir(config.data_dir):
        switch, running = canary.read_switch(config.data_dir), _container_running(config.data_dir)
        db = os.path.join(config.data_dir, "smpldoc.db")
        if os.path.exists(db):
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            try:
                states = con.execute("SELECT created_at, status FROM job").fetchall()
            finally:
                con.close()
    upgrade = canary.describe(switch, judge(switch, states, datetime.now(timezone.utc)))
    json.dump(report.build(env, config, _preflight_report(env), upgrade, running, logs), out, indent=2)
    out.write("\n")
    return 0


def _feature_level(args, config, env, out, err) -> int:
    """docs/UPGRADES.md: show the data folder's feature level, or raise it to the highest this version reads."""
    if args not in ([], ["raise"]):
        print("usage: feature-level [raise]", file=err)
        return 2
    store = _open(config, env=env)
    try:
        now, top = store.feature_level(), levels.MAX_LEVEL
        if not args:
            print(f"this data folder is at feature level {now}; this version reads up to {top}", file=out)
        elif now >= top:
            print(f"already at feature level {now}, the highest this version reads: nothing to raise", file=out)
        else:
            store.raise_feature_level(top)
            print(f"raised to {top}. Older versions, which read up to {now}, now stop at start on this data folder; "
                  "to go back to one, restore the backup you took before raising.", file=out)
        return 0
    finally:
        store.close()


def _status(config, env, out) -> int:
    """One JSON answer for a person or an AI assistant (docs/AI_SETUP.md): what is set up and the next
    step. Never prints a secret: only whether the relay token exists."""
    import shutil
    from smpldoc import __version__
    info = _relay_info(config)
    data_ok = os.path.isdir(config.data_dir)
    admin = False
    if data_ok and os.path.exists(os.path.join(config.data_dir, "accounts.db")):
        accounts = open_accounts(config.data_dir)
        try:
            admin = accounts.has_admin()
        finally:
            accounts.close()
    from smpldoc import canary
    mailboxes, jobs, level = [], {}, 1
    switch = canary.read_switch(config.data_dir) if data_ok else None
    verdict = canary.Verdict("none")
    if data_ok and os.path.exists(os.path.join(config.data_dir, "smpldoc.db")):
        db = SqliteStore(os.path.join(config.data_dir, "smpldoc.db"))  # read only: no journal needed
        try:
            level = db.feature_level()
            for c in db.list_companies():
                mailboxes.append(c.slug)
                for j in db.list_jobs(c.id):
                    jobs[j.status] = jobs.get(j.status, 0) + 1
            verdict = canary.assess(config.data_dir, db)
        finally:
            db.close()
    reader = "off" if config.reader == "off" else (
        "ready" if shutil.which("pdftotext") and shutil.which("tesseract") else "programs missing: PDFs and images are skipped")
    steps = []
    if config.mail_source is None:
        steps.append("set SMPLDOC_RELAY_URL (or the S3 mail settings), then run `link`")
    elif config.mail_source == "relay" and not info["linked"]:
        steps.append("run `link` and approve the code it shows at the relay's sign-up page")
    if config.portal != "off" and not admin:
        steps.append("run `setup` for a one-time code, then open the portal and make the first admin")
    if verdict.state == "rollback":
        steps.append(verdict.next)
    running = _container_running(config.data_dir)
    if not running:
        steps.append("start the container (`docker compose up -d`)")
    from smpldoc.features import versions
    json.dump({"version": __version__, "features": versions(),
               "mail": {"source": config.mail_source, "relay_host": info["relay_host"], "linked": info["linked"]},
               "portal": {"mode": config.portal, "admin_exists": admin, "port": config.port},
               "metrics": config.metrics, "reader": reader, "storage": config.storage,
               "running": running, "mailboxes": mailboxes, "jobs": jobs,
               "feature_level": {"data": level, "image": levels.MAX_LEVEL},
               "upgrade": canary.describe(switch, verdict),
               "next_steps": steps}, out, indent=2)
    out.write("\n")
    return 0


def _desk_files(config, blob, reader, index, collect):
    """What the portal's desk uses (smpldoc/portal/desk.py): the documents, their pages, and search."""
    from smpldoc.portal.desk import Files
    return Files(get=blob.get, put=blob.put, pictures=reader.pages if reader else None, to_pdf=reader.searchable_pdf if reader else None,
                 index=index, wake=collect.nudge if collect else lambda: None, max_bytes=config.max_message_bytes)


def _flow_engine(config, env):
    """What a dry run of a workflow needs (smpldoc/try_flow.py), made when one starts: a reader of its own, as in the container."""
    def engine():
        scratch, reader = os.path.join(config.data_dir, "scratch"), None
        if config.reader == "local":
            from smpldoc.adapters.local_reader import LocalReader
            reader = LocalReader(scratch, languages=config.reader_languages, max_pages=config.reader_max_pages)
            reader = reader if reader.versions() else None
        return scratch, reader, GuardedEvaluator(), _files(config, env)[0]
    return engine


def _open_new(config, env):
    """The store for `link` and `add-company`. A data folder nothing was ever written to starts with every feature on: there
    is no earlier version it could go back to (docs/UPGRADES.md)."""
    store = _open(config, env=env)
    if store.journal.last() is None:
        store.raise_feature_level(levels.MAX_LEVEL)
    return store


def _mcp(args, config, out, err, stdin) -> int:
    """docs/ASK_AI.md: answer an AI app over standard input and output. Reads only."""
    from smpldoc.mcp_server import Desk, serve
    only = args[1] if len(args) == 2 and args[0] == "--folder" else ""
    if args and not only:
        print("usage: mcp [--folder NAME]", file=err)
        return 2
    db = os.path.join(config.data_dir, "smpldoc.db")
    if not os.path.exists(db):
        print("there is no data here yet: start the container first", file=err)
        return 1
    store = SqliteStore(db)  # the view, which refuses every write outside the journal
    try:
        return serve(Desk(store, TextIndex(config.data_dir), only, health=lambda: _ask_health(config)), stdin or sys.stdin, out)
    finally:
        store.close()


def _ask_health(config) -> dict:
    """The running container's own answer (/health), asked on this machine only, or that it does not run."""
    import urllib.request
    from urllib.error import HTTPError
    if not _container_running(config.data_dir):
        return {"state": "not running", "repair": [], "what": "The container is stopped. Mail waits at its source and nothing is lost.",
                "do": "Start it (docker compose up -d), then ask again."}
    try:
        try:
            page = urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f"http://{probe_host(config.bind)}:{config.port}/health", timeout=5)
        except HTTPError as e:  # 503 when storage or the engine is down: the page says so all the same
            page = e
        with page:
            return json.loads(page.read(200_000))["answer"]
    except (OSError, ValueError, KeyError):
        return {"state": "no answer", "repair": [], "what": "The container runs, but its health page does not answer from here.",
                "do": f"Open /health on the container's port ({config.port}). If that does not answer either, restart the container."}


def _bundle_validate(args, out, err) -> int:
    if len(args) != 1:
        print("usage: bundle-validate FOLDER", file=err)
        return 2
    try:
        files = read_bundle_dir(args[0])
    except BundleReadError as e:
        print(_clean(str(e)), file=err)
        return 1
    problems = bundle.validate(files)
    for problem in problems:
        print(_clean(problem), file=err)
    if problems:
        return 1
    kind = json.loads(files["fields.json"])["kind"]
    print(f"bundle ok: {bundle.FORMAT} {json.loads(files['manifest.json'])['version']}, {kind}", file=out)
    return 0


def portal_plugins(data_dir, env):
    """For the portal's Plugins page (docs/PLUGINS.md): the running container's plugin states, and a live test that
    runs in its own process like every plugin call, with a shorter limit so a page never waits long."""
    from smpldoc.plugin_host import PluginHost, read_states
    return (lambda: read_states(data_dir)), (lambda plugin: PluginHost(None, data_dir, env=env, timeout=20).test(plugin))


def main(argv, env=None, *, out=None, err=None, stop=None, extra_routes=(), stdin=None):
    env = os.environ if env is None else env
    out, err = out or sys.stdout, err or sys.stderr
    stop = stop or threading.Event()
    command, args = (argv[0], argv[1:]) if argv else ("run", [])

    def write(line):
        err.write(line)
        err.flush()
    log = Log(write, version=__version__)  # docs/OPERATIONS.md; the level follows SMPLDOC_LOG once settings are read

    if command == "bundle-validate":
        return _bundle_validate(args, out, err)

    try:
        if command == "link":
            from smpldoc.link import link
            label = args[1] if len(args) == 2 and args[0] == "--label" else ""
            if args and not label:
                print("usage: link [--label NAME]", file=err)
                return 2
            config = load(env, need_relay=False)
            if not config.relay_url:
                print("set SMPLDOC_RELAY_URL to the relay first, for example https://relay.smpldoc.com", file=err)
                return 2
            return link(config.relay_url, label, config.data_dir, lambda: _open_new(config, env), out, err)
        if command == "restore":
            return _restore(load(env, need_relay=False), env, out, err)
        if command == "storage-copy":
            from smpldoc import storage_copy
            config = load(env, need_relay=False)
            return storage_copy.run(args, config, env, lambda: _objects(config, env),
                                    lambda: _container_running(config.data_dir), out, err)
        if command == "replay":
            return _replay(args, load(env, need_relay=False), env, out, err)
        if command == "preflight":
            return _preflight(env, out)
        if command == "report":
            return _report(args, env, out, err, stdin)
        if command == "feature-level":
            return _feature_level(args, load(env, need_relay=False), env, out, err)
        if command == "journal-verify":
            from smpldoc.domain.journal import verify
            ok, good, bad, why = verify(_events(load(env, need_relay=False), env))
            if not ok:
                print(f"journal broken at event {bad}: {why}. {good} events before it are intact.", file=err)
                return 1
            print(f"journal ok: {good} events", file=out)
            return 0
        if command == "add-company":
            if len(args) != 2 or not SLUG.match(args[0]):
                print("usage: add-company SLUG NAME   (slug: lowercase letters, digits, dashes)", file=err)
                return 1
            store = _open_new(load(env, need_relay=False), env)
            try:
                store.add_company(args[0], args[1])
            except ValueError as e:
                print(str(e), file=err)
                return 1
            finally:
                store.close()
            print(f"added {args[0]}", file=out)
            return 0
        if command in PEOPLE_COMMANDS:
            return run_people(command, args, load(env, need_relay=False).data_dir, out, err)
        if command == "load":
            from smpldoc.collect import read_pace
            from smpldoc.load_cli import RELAY_LEASE, run_load
            config = load(env, need_relay=False)
            store = _open(config, env=env)
            try:  # the relay's pace as the running container saw it (smpldoc/collect.py), or None: not seen yet
                return run_load(args, store, config.poll_seconds, config.batch, out, err,
                                pace=read_pace(config.data_dir) if config.relay_url else 0,
                                lease=RELAY_LEASE if config.relay_url else None)
            finally:
                store.close()
        if command in PLUGIN_COMMANDS:  # docs/PLUGINS.md
            config = load(env, need_relay=False)
            return run_plugins(command, args, lambda: _open(config, env=env), config.data_dir, env, out, err, stdin)
        if command in DESK_COMMANDS:  # docs/TYPES.md, docs/FOLDERS.md
            store = _open(load(env, need_relay=False), env=env)
            try:
                return run_desk(command, args, store, out, err)
            finally:
                store.close()
        if command in FLOW_COMMANDS:  # docs/WORKFLOWS.md
            config = load(env, need_relay=False)
            store = _open(config, env=env)
            try:
                return run_flows(command, args, store, out, err, stdin, mail=build_mail_out(config) is not None, engine=_flow_engine(config, env))
            finally:
                store.close()
        if command == "reindex":  # docs/ASK_AI.md
            config = load(env, need_relay=False)
            store = _open(config, env=env)
            try:
                return reindex(store, *_files(config, env), TextIndex(config.data_dir), out)
            finally:
                store.close()
        if command == "mcp":
            return _mcp(args, load(env, need_relay=False), out, err, stdin)
        if command in ADMIN_COMMANDS:
            store = _open(load(env, need_relay=False), env=env)
            try:
                return run_admin(command, args, store, out, err)
            finally:
                store.close()
        if command in ("jobs", "job"):
            need = 1 if command == "jobs" else 2
            if len(args) != need:
                print("usage: jobs COMPANY   |   job COMPANY JOB_ID", file=err)
                return 1
            store = _open(load(env, need_relay=False), env=env)
            try:
                company = store.find_company_by_slug(args[0])
                if company is None:
                    print(f"no company {_clean(args[0], 63)!r}", file=err)
                    return 1
                if command == "jobs":
                    for j in store.list_jobs(company.id):
                        print(f"{j.id}  {j.status:<10}  {j.created_at[:19]}  {_clean(j.subject, 60)}" + (f"  [{_clean(j.error, 40)}]" if j.error else "")
                              + ("  [needs review]" if j.rule_conflict else "") + (f"  [forward queued: {_clean(j.forward_target, 41)}]" if j.forward_target else "")
                              + (f"  [{'waiting on' if j.send_poll else 'send queued'}: {_clean(j.send_hook, 41)}]" if j.send_hook else ""), file=out)
                    return 0
                job = store.get_job(company.id, args[1])
                if job is None:
                    print("no such job", file=err)
                    return 1
                print(f"job {job.id}  status {job.status}  from {_clean(job.sender, 80)}  subject {_clean(job.subject, 80)}", file=out)
                for d in store.list_documents(company.id, job.id):
                    print(f"  document {_clean(d.filename, 80)} ({d.content_type}, {d.size} bytes)", file=out)
                for v in store.list_field_values(company.id, job.id):
                    print(f"  value {_clean(v.name, 60)}: {_clean(v.value)}", file=out)
                for e in store.list_events(company.id, job.id):
                    print(f"  step {e.at[:19]} {e.step} {e.outcome} attempt {e.attempt}" + (f" ({_clean(e.detail, 60)})" if e.detail else ""), file=out)
                return 0
            finally:
                store.close()
        if command == "status":
            return _status(load(env, need_relay=False), env, out)
        if command == "check-config":
            c = load(env)
            print(f"config ok: mail={c.mail_source} bind={c.bind}:{c.port} data={c.data_dir}", file=out)
            return 0
        if command != "run":
            print("usage: python -m smpldoc [run | status | check-config | link [--label NAME] | setup | users | user-add EMAIL NAME ROLE | user-reset EMAIL | user-disable EMAIL | user-enable EMAIL | user-role EMAIL ROLE | sessions-revoke | journal-verify | preflight | report [--logs FILE] | feature-level [raise] | restore | replay --to SEQ FILE | job-rewind COMPANY JOB SEQ | bundle-validate FOLDER | add-company SLUG NAME | jobs COMPANY | job COMPANY JOB_ID | load [COMPANY] [--days N] | rules | targets | hooks | job-action ... | plugin-kinds | plugins | plugin-add | plugin-test | plugin-delete | plugin-import | plugin-export | types | tag-add | tag-delete | folders | folder-add | folder-delete | notify-held | correct | reindex | workflows | workflow-add | workflow-try | workflow-on | workflow-off | workflow-delete | workflow-export | mcp [--folder NAME]]  (see docs/ROUTING.md, docs/INTEGRATIONS.md, docs/PLUGINS.md, docs/TYPES.md, docs/FOLDERS.md, docs/WORKFLOWS.md, docs/ASK_AI.md)", file=err)
            return 2
        config = load(env)
    except ConfigError as e:
        print(f"config error: {e}", file=err)
        return 2
    except JournalTooNew as e:  # a newer version wrote this data folder (docs/UPGRADES.md)
        print(str(e), file=err)
        return 3

    mail_out = build_mail_out(config)
    # Health per part (docs/OPERATIONS.md): fed by every log line, served at /health.
    health = Health(version=__version__, off=[part for part, off in (("engine.deliver", mail_out is None),
                                                                      ("ui.portal", config.portal == "off")) if off])
    trend, collecting = ReadingTrend(), CollectTrend()
    health.watch("engine.mail_in", collecting.problem, only=False)
    health.watch("engine.extract", trend.problem, only=False)
    watchers = [health.observe, trend.observe, collecting.observe]
    log = Log(write, version=__version__, level=config.log_level, observe=lambda line: [see(line) for see in watchers])
    beat = Heartbeat()
    routes = default_routes(beat, max_age=max(120, config.poll_seconds * 10)) + [health_route(health)] + list(extra_routes)
    mail_in, metrics = build_mail_in(config, env), None
    if config.metrics:  # opt-in: numbers and times only (smpldoc/metrics.py)
        from smpldoc.metrics import Metrics, metrics_route
        from smpldoc.features import versions
        metrics = Metrics(version=__version__, waiting=lambda: getattr(mail_in, "waiting", None), health=health, features=versions())
        routes.append(metrics_route(metrics))
        watchers.append(metrics.observe)
    # The portal's own pages, probed like protected routes: signed out, they must refuse.
    probes = [Route("/", None, public=False), Route("/admin", None, public=False)] if config.portal != "off" else []
    try:
        check_exposure(config.bind, routes, auth_configured=False)
        check_exposure(config.bind, probes, auth_configured=True)  # the portal has its own sign-in
    except ExposureError as e:
        print(f"Refusing to start: {e}", file=err)
        return 3

    import fcntl
    os.makedirs(config.data_dir, mode=0o700, exist_ok=True)
    run_lock = open(os.path.join(config.data_dir, "run.lock"), "a")  # held for life: restore refuses meanwhile
    try:
        fcntl.flock(run_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("another container is already running on this data folder", file=err)
        return 3
    try:
        store = _open(config, actor="runner", env=env)
    except JournalTooNew as e:  # never guess at data a newer version wrote (docs/UPGRADES.md)
        log({"lane": "lifecycle", "component": "lifecycle.container", "event": "refused", "level": "error",
             "code": "SD-STORE-105", "event_seq": e.seq, "image_reads_up_to": levels.MAX_LEVEL})
        print(f"Refusing to start: {e}", file=err)
        return 3
    # The canary (docs/UPGRADES.md, "After the switch"): note a version switch, then watch the first jobs.
    from smpldoc import canary
    switch, switched = canary.record_start(config.data_dir, __version__,
                                           has_jobs=any(store.list_jobs(c.id) for c in store.list_companies()))
    canary_watch = canary.Watch(lambda: canary.assess(config.data_dir, store), log,
                         switched=datetime.fromisoformat(switch.since) if switch.previous else None)
    blob, bundles = _files(config, env)
    # Self-healing (docs/OPERATIONS.md): strikes survive a restart; the pulse feeds the watchdog.
    from smpldoc.adapters.fs_strikes import FileStrikes
    from smpldoc.watchdog import Pulse, watch
    pulse = Pulse()
    reader = None
    if config.reader == "local":
        from smpldoc.adapters.local_reader import LocalReader
        reader = LocalReader(os.path.join(config.data_dir, "scratch"), languages=config.reader_languages,
                             max_pages=config.reader_max_pages, progress=pulse.tick)
    # Plugins that bring work in sit beside the mail source, each call in its own process (docs/PLUGINS.md).
    # Plugins that take work out are send targets, as webhooks are.
    from smpldoc.plugin_host import PluginHost, PluginMailIn
    plugins = PluginHost(store, config.data_dir, env=env, log=log, max_bytes=config.max_message_bytes, nudge=lambda: collect.nudge() if collect else None)
    health.watch("engine.plugins", plugins.problem)
    mail_in = PluginMailIn(mail_in, plugins)
    second = None
    if reader is not None:  # an AI model as a second reader, only through a plugin the operator set up (docs/modules/openrouter.md)
        from smpldoc.second_reader import SecondReader
        second = SecondReader(plugins, reader.pictures, config.data_dir, log=log, progress=pulse.tick)
    index = TextIndex(config.data_dir)
    runner = Runner(mail_in, store, blob,
                    PlainTextExtractor(), batch=config.batch,
                    bundles=bundles, reader=reader,
                    mail_out=mail_out, evaluate=GuardedEvaluator(), max_forward_bytes=config.max_forward_bytes,
                    integration=WebhookOut(), hook_secret=config.hook_secret, log=log,
                    max_message_bytes=config.max_message_bytes, strikes=FileStrikes(config.data_dir), pulse=pulse.tick,
                    stall_minutes=config.stall_minutes, outputs=plugins, pick=GuardedPicker(), second=second,
                    index=index, to_pdf=reader.searchable_pdf if reader is not None else None, size=sizer(config.parallel))
    health.watch("engine.send", runner.paused_hooks, only=False)
    # The container's own sample goes the whole way, now and then, so that /health can say it works.
    from smpldoc.sample_check import SampleCheck, keep_checking
    sample = SampleCheck(os.path.join(config.data_dir, "scratch"), log, reader=reader and LocalReader(
        os.path.join(config.data_dir, "scratch"), languages=config.reader_languages), languages=config.reader_languages,
        evaluate=GuardedEvaluator(), objects=(lambda: _objects(config, env)) if config.storage == "s3" else None)
    health.expect(sample.fresh)
    turn = Collector(stop)  # waits, less when a person asks for a check
    sample.nudge = turn.nudge
    checking = threading.Thread(target=keep_checking, args=(sample, turn.wait), daemon=True)
    accounts = portal = None
    collect = Collector(stop, data_dir=config.data_dir) if config.mail_source == "relay" else None  # the relay paces; the portal can hurry it
    if config.portal != "off":
        from smpldoc.portal.web import Portal
        accounts = open_accounts(config.data_dir)
        portal = Portal(accounts, lambda actor="portal": _open(config, actor=actor, env=env), mode=config.portal,
                        public_url=config.public_url, relay=lambda: _relay_info(config), log=log, collect=collect,
                        health=health, sample=sample, flow_engine=_flow_engine(config, env), flow_mail=mail_out is not None, files=_desk_files(config, blob, reader, index, collect), **dict(zip(("plugin_states", "plugin_test"), portal_plugins(config.data_dir, env), strict=True)))
    server = build_server(config.bind, config.port, routes, portal=portal)
    # The portal's server in its own thread, started again if it stops on an error (SD-UI-202).
    threading.Thread(target=lambda: supervise(server.serve_forever, log, stop.wait), daemon=True).start()
    try:
        try:
            self_check(f"http://{probe_host(config.bind)}:{server.server_address[1]}", routes + probes)
        except ExposureError as e:
            print(f"Refusing to start: {e}", file=err)
            return 3
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGTERM, signal.SIGINT):
                signal.signal(sig, lambda *_: stop.set())
            if config.hang_seconds:  # only the real process: a test calling main() must never be ended
                def hung():
                    err.flush()
                    os._exit(70)  # the platform starts it again; the journal resumes the work
                threading.Thread(target=lambda: watch(pulse, config.hang_seconds, log, hung, stop.wait), daemon=True).start()
        # Which programs read PDFs and images: their versions, "missing" (files are then skipped), or "off".
        log({"lane": "lifecycle", "component": "lifecycle.container", "event": "started", "bind": config.bind, "port": config.port, "portal": config.portal,
             "reader": "off" if reader is None else reader.versions() or "missing", "feature_level": store.feature_level()})
        if switched and switch.previous:
            log({"lane": "lifecycle", "component": "lifecycle.upgrade", "event": "switched", "from_version": switch.previous,
                 "to_version": switch.version})
        if accounts is not None and not accounts.has_admin():
            log({"lane": "lifecycle", "component": "lifecycle.portal", "event": "portal.setup_needed",
                 "how": "run `setup` on this machine for a one-time code"})
        wait = collect.wait if collect else stop.wait
        if "SMPLDOC_RELAY_HEALTH" in env:  # until 0.2.2 it sent health to the relay; it does nothing now, and stops no start
            log({"lane": "lifecycle", "component": "lifecycle.container", "event": "setting.retired", "name": "SMPLDOC_RELAY_HEALTH"})
        checking.start()
        run_loop(runner, beat, config.poll_seconds, wait, log, collect=collect, metrics=metrics,
                 after_cycle=canary_watch.tick, pulse=pulse)
        log({"lane": "lifecycle", "component": "lifecycle.container", "event": "stopped"})
        return 0
    finally:
        stop.set()
        if checking.ident:
            checking.join(5)  # let a sample on its way out clear its folder
        server.shutdown()
        server.server_close()
        store.close()
        if accounts is not None:
            accounts.close()
