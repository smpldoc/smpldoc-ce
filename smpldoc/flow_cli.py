"""Commands for workflows (docs/WORKFLOWS.md). The portal does the same with the same checks (domain/flows.py)."""
import sys

from smpldoc.adapters.yaml_file import YamlProblem, read
from smpldoc.cli_admin import clean
from smpldoc.domain import flows
from smpldoc.domain.levels import FeatureLevelTooLow
from smpldoc.try_flow import SAMPLES, place, try_workflow

COMMANDS = {"workflows", "workflow-add", "workflow-try", "workflow-on", "workflow-off", "workflow-delete", "workflow-export"}
USAGE = {
    "workflows": "workflows COMPANY",
    "workflow-add": "workflow-add COMPANY FILE   (- reads it from standard input; it is saved switched off)",
    "workflow-try": f"workflow-try COMPANY NAME [sample={'|'.join(SAMPLES)} | job=JOB_ID] [STEP.KEY=ANSWER ...]",
    "workflow-on": "workflow-on COMPANY NAME",
    "workflow-off": "workflow-off COMPANY NAME   (jobs on their way finish)",
    "workflow-delete": "workflow-delete COMPANY NAME",
    "workflow-export": "workflow-export COMPANY NAME   (prints the file)",
}


def parse(text):
    """(document or None, [Problem]) of a workflow file."""
    try:
        return flows.read(read(text))
    except YamlProblem as e:
        return None, [flows.Problem(e.what, e.line)]


def save(store, company_id, text):
    """Save a file under its own name, switched off. Returns (name, problems); with problems nothing is saved."""
    doc, problems = parse(text)
    if problems:
        return "", problems
    store.put_entry(company_id, "workflow", doc["name"], {"on": False, "doc": doc, "file": text})
    return doc["name"], []


def find(store, company_id, name):
    return next((w for w in store.list_entries(company_id, "workflow") if w.name == name), None)


def switch(store, company_id, entry, on, mail):
    """Switch one on or off. On only when nothing is missing: returns the problems, and changes nothing with any."""
    problems = flows.fits(entry.settings["doc"], place(store, company_id, mail)) if on else []
    if not problems and entry.settings["on"] != on:
        store.put_entry(company_id, "workflow", entry.name, {**entry.settings, "on": on})
    return problems


def answers_of(pairs):
    """{"approval": {"status": "approved"}} from ["approval.status=approved"]. ValueError when one is not like that."""
    out = {}
    for pair in pairs:
        key, eq, value = pair.partition("=")
        step, dot, what = key.strip().partition(".")
        if not (eq and dot and step and what):
            raise ValueError(f"an answer is written STEP.KEY=VALUE, not {clean(pair, 40)!r}")
        out.setdefault(step, {})[what] = value.strip()
    return out


def run_flows(command, args, store, out, err, stdin, *, mail, engine) -> int:
    """`engine`: () -> (scratch folder, reader or None, evaluate, blob), made only for a dry run."""
    def say(text):
        print(text, file=out)

    def fail(*lines):
        for line in lines:
            print(line, file=err)
        return 1

    if len(args) < (1 if command == "workflows" else 2) or command not in ("workflow-try",) and len(args) > (1 if command == "workflows" else 2):
        return fail("usage: " + USAGE[command])
    company = store.find_company_by_slug(args[0])
    if company is None:
        return fail(f"no company {clean(args[0], 63)!r}")
    if command == "workflows":
        for w in store.list_entries(company.id, "workflow"):
            problems = flows.fits(w.settings["doc"], place(store, company.id, mail))
            say(f"{w.name}  {'on' if w.settings['on'] else 'off'}  {len(w.settings['doc']['steps'])} steps" + (f"  [needs: {problems[0]}]" if problems else ""))
        return 0
    try:
        if command == "workflow-add":
            if args[1] == "-":
                text = (stdin or sys.stdin).read(flows.MAX_FILE + 1)
            else:
                with open(args[1], encoding="utf-8") as f:
                    text = f.read(flows.MAX_FILE + 1)
            name, problems = save(store, company.id, text)
            if problems:
                return fail(*(f"not saved: {p}" for p in problems))
            say(f"workflow {name} saved, switched off. Try it with workflow-try, then workflow-on")
            return 0
    except FeatureLevelTooLow as e:
        return fail(str(e))
    except (OSError, UnicodeDecodeError) as e:
        return fail(f"cannot read that file: {type(e).__name__}")
    except ValueError as e:
        return fail(str(e))
    entry = find(store, company.id, args[1])
    if entry is None:
        return fail(f"no workflow {clean(args[1], 41)!r}")
    if command == "workflow-export":
        out.write(entry.settings["file"].rstrip("\n") + "\n")
    elif command == "workflow-delete":
        store.delete_entry(company.id, "workflow", entry.name)
        say("deleted")
    elif command in ("workflow-on", "workflow-off"):
        problems = switch(store, company.id, entry, command == "workflow-on", mail)
        if problems:
            return fail(*(f"not switched on: {p}" for p in problems))
        say(f"workflow {entry.name} is {command.rpartition('-')[2]}")
    else:
        return _try(entry, args[2:], store, company, say, fail, mail, engine)
    return 0


def _try(entry, rest, store, company, say, fail, mail, engine):
    picked = {k: v for k, _, v in (x.partition("=") for x in rest) if k in ("sample", "job")}
    if picked.get("sample", "invoice") not in SAMPLES:
        return fail(f"a sample is one of {', '.join(SAMPLES)}")
    try:
        answers = answers_of(x for x in rest if x.partition("=")[0] not in ("sample", "job"))
    except ValueError as e:
        return fail(str(e))
    scratch, reader, evaluate, blob = engine()
    own = {}
    if "job" in picked:
        job = store.get_job(company.id, picked["job"])
        if job is None or not job.raw_key:
            return fail("no such job, or its email is not kept")
        try:
            own = {"raw": blob.get(company.id, job.raw_key), "sender": job.sender, "recipient": job.recipient}
        except KeyError:
            return fail("that job's email is missing from the storage")
    report = try_workflow(store, company, entry.settings["doc"], scratch, mail=mail, reader=reader, evaluate=evaluate,
                          sample=picked.get("sample", "invoice"), answers=answers, **own)
    say(report.says)
    for p in report.problems:
        say(f"  {p}")
    if report.read:
        say("  read: " + clean(", ".join(f"{k.removeprefix('smpldoc.')}={v}" for k, v in report.read.items()), 400))
    for n, text, ok in report.steps:
        say(f"  {'step ' + str(n) if n else 'then'}: {'' if ok else 'NO: '}{clean(text, 300)}")
    if report.status:
        say(f"  the job would end as {report.status}")
    return 0 if report.result == "works" else 1
