"""`preflight` (docs/UPGRADES.md): one read-only check of the operator's data with this image, run
beside the old container before switching to it. It takes no lock and writes nothing: the database is
opened read only, the journal is read without the writer's lock, and the rebuild happens in memory.

The report is JSON: each check passes, warns, fails or is skipped, with a detail that never holds
mail content, and `next` says what to do. Any failure means "do not switch yet"."""
import os
import shutil

from smpldoc import __version__
from smpldoc.adapters.sqlite_store import SqliteStore, read_snapshot, snapshot_differences
from smpldoc.domain import bundle, levels
from smpldoc.domain.errors import RuleError
from smpldoc.domain.journal import verify
from smpldoc.domain.journaled_store import replay_into
from smpldoc.domain.rules import validate_rule

CHECKS = ("settings", "journal", "feature_level", "rebuild", "bundles", "reader", "rules")
BUNDLE_SAMPLE = 200  # newest first: enough to catch a format this image cannot read, cheap on a bucket
SHOWN = 5  # problems named in one detail

KEEP_OLD = "Keep the old image: put its image line back in compose.yaml. Nothing has changed. "
NEXT = {
    "settings": KEEP_OLD + "Fix the settings named in the settings check, then run preflight again.",
    "journal": KEEP_OLD + "Run journal-verify with the old image too. If it also fails, restore the journal from "
                          "your backup (docs/ARCHITECTURE.md).",
    "feature_level": KEEP_OLD + "Your data was written by a newer version than this image (ERRORS.md, SD-STORE-105).",
    "rebuild": KEEP_OLD + "Stop the container, run restore to rebuild the database from the journal, start it, "
                          "then run preflight again.",
    "bundles": KEEP_OLD + "This image cannot read the bundles named in the bundles check: report it with those ids.",
    "rules": KEEP_OLD + "Change or delete the rules named in the rules check with the old image, then run preflight again.",
}


def _plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def run(settings_problem, config, read_events, bundles, db_path):
    """settings_problem: why this image refuses the full settings, or "". config: settings good enough to
    find the data, or None. read_events: () -> every journal event. bundles: a BundleStore, or None when
    there are none yet. db_path: the live database file."""
    checks = []

    def add(name, result, detail):
        checks.append({"check": name, "result": result, "detail": detail})

    add("settings", "fail" if settings_problem else "pass",
        settings_problem or "every setting is one this version knows")
    if config is None:
        for name in CHECKS[1:]:
            add(name, "skip", "the data folder could not be found from the settings")
        return _report(checks)

    # ---- journal: the hash chain, read with this version's code
    events = list(read_events())
    ok, good, bad, why = verify(events)
    if ok:
        add("journal", "pass", f"{_plural(good, 'event')}, chain intact")
    else:
        add("journal", "fail", f"broken at event {bad}: {why}; {_plural(good, 'event')} before it are intact")

    # ---- feature level: every event and the database's level are ones this version reads
    live = read_snapshot(db_path) if os.path.exists(db_path) else None
    readable = False
    if not ok:
        add("feature_level", "skip", "the journal could not be read")
    else:
        try:
            levels.check_view(live[1] if live else 1)
            for e in events:
                d = e["data"]
                levels.for_read(e["seq"], d.get("method"), d.get("v", 1), d.get("args", {}), e["type"])
            readable = True
            add("feature_level", "pass",
                f"data folder at level {live[1] if live else 1}; this version reads up to {levels.MAX_LEVEL}")
        except levels.JournalTooNew as e:
            add("feature_level", "fail", str(e))

    # ---- rebuild: the live database equals the journal replayed by this version
    view = None
    if not readable:
        add("rebuild", "skip", "the journal could not be read")
    else:
        view = SqliteStore(":memory:")
        last = events[-1]["seq"] if events else 0
        if live is None:
            replay_into(view, events)
            add("rebuild", "skip", "no database yet: the container builds it from the journal on start")
        elif live[0] > last:
            replay_into(view, events)
            add("rebuild", "fail", f"the database has applied event {live[0]}, but the journal ends at {last}")
        else:
            replay_into(view, events, to=live[0])
            differ = snapshot_differences(live[2], view.snapshot())
            replay_into(view, [e for e in events if e["seq"] > live[0]])
            if differ:
                add("rebuild", "fail", f"the database differs from a rebuild of the journal in: {', '.join(differ)}")
            else:
                behind = last - live[0]
                add("rebuild", "pass", "the database matches a rebuild of the journal" + (
                    f"; it is {_plural(behind, 'event')} behind, and the container applies them on start" if behind else ""))

    try:
        _bundles(add, view, bundles)
        _reader(add, config)
        _rules(add, view)
    finally:
        if view is not None:
            view.close()
    return _report(checks)


def _bundles(add, view, bundles):
    """The newest stored bundles still pass this version's validator."""
    if view is None:
        return add("bundles", "skip", "the journal could not be read, so the mailboxes are unknown")
    if bundles is None:
        return add("bundles", "pass", "no bundles yet")
    try:
        stored = sorted(((bid, c.slug) for c in view.list_companies() for bid in bundles.list_ids(c.slug)), reverse=True)
        problems = []
        for bid, slug in stored[:BUNDLE_SAMPLE]:
            try:
                found = bundle.validate(bundles.get(slug, bid))
            except KeyError:
                found = ["it cannot be read"]
            problems += [f"{slug}/{bid}: {p}" for p in found[:1]]
    except Exception as e:  # noqa: BLE001 - a bucket that cannot be reached is a finding, not a crash
        return add("bundles", "fail", f"the storage could not be read: {type(e).__name__}")
    checked = min(len(stored), BUNDLE_SAMPLE)
    if not stored:
        return add("bundles", "pass", "no bundles yet")
    if problems:
        return add("bundles", "fail", f"checked {checked} of {len(stored)} bundles, newest first; "
                                      f"{len(problems)} fail: " + "; ".join(problems[:SHOWN]))
    add("bundles", "pass", f"checked {checked} of {len(stored)} bundles, newest first: all valid")


def _reader(add, config):
    if config.reader == "off":
        return add("reader", "pass", "off: PDFs and images are not read")
    missing = [p for p in ("pdftotext", "tesseract") if shutil.which(p) is None]
    if missing:
        return add("reader", "warn", f"missing: {', '.join(missing)}. PDFs and images are skipped until they are installed")
    add("reader", "pass", "pdftotext and tesseract found")


def _rules(add, view):
    """Every stored rule is still one this version accepts."""
    if view is None:
        return add("rules", "skip", "the journal could not be read")
    problems, count = [], 0
    for c in view.list_companies():
        for r in view.list_rules(c.id):
            count += 1
            try:
                validate_rule(r.name, r.action, list(r.conditions), r.target)
            except RuleError as e:
                problems.append(f"rule {r.id}: {e}")
    if problems:
        return add("rules", "fail", "; ".join(problems[:SHOWN]))
    add("rules", "pass", f"{_plural(count, 'rule')}, all accepted by this version")


def _report(checks):
    results = [c["result"] for c in checks]
    result = "fail" if "fail" in results else "warn" if "warn" in results else "pass"
    if result == "fail":
        nxt = NEXT[next(c["check"] for c in checks if c["result"] == "fail")]
    else:
        nxt = ("Read the warnings, then " if result == "warn" else "Nothing stops this upgrade: ") + \
              "switch with docker compose up -d."
    return {"version": __version__, "result": result, "checks": checks, "next": nxt}
