"""Workflows (docs/WORKFLOWS.md): a file that says which documents, then up to 5 steps, each naming an action.

    name: bills
    when: {type: bill}
    steps:
      - {uses: s3/put, with: {plugin: archive}}
      - {id: approval, uses: webhook/send, with: {webhook: approvals}}
      - {uses: email/forward, if: {approval.status: approved}, with: {to: accounts}}

Pure. `read` turns the file's tree into a document, `look` finds what is wrong with the document itself, and `fits` what is
missing in the mailbox around it. The runner asks `start_rules` and `step_rules` for conditions, in the shape routing rules
have, so one guarded evaluator matches both."""
import re
from dataclasses import dataclass, field

from .errors import RuleError
from .models import Condition, Rule
from .rules import validate_rule

MAX_STEPS, MAX_FILE = 5, 20_000
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
WATCH_DOMAIN = "plugins.smpldoc.invalid"  # the sender's domain of a watched file (domain/plugins.py)


@dataclass(frozen=True)
class Node:
    kind: str  # text | list | map
    value: object
    line: int


@dataclass(frozen=True)
class Action:
    does: str  # for people
    needs: tuple  # its inputs, all required
    move: str  # the runner's move
    ends: bool = False  # a job that takes this step is done with the workflow


ACTIONS = {
    "s3/put": Action("write the files to a bucket", ("plugin",), "send"),
    "webhook/send": Action("send the values to a web address and keep the answer", ("webhook",), "send"),
    "email/forward": Action("forward the document by email", ("to",), "forward", ends=True),
    "job/hold": Action("hold it for a person", (), "hold", ends=True),
    "job/close": Action("put it away", (), "close", ends=True),
    "job/ready": Action("leave it ready for a person", (), "review", ends=True),
}
PATTERNS = ("from", "to", "subject", "body", "filename", "format")  # patterns, as in a routing rule
EXACT = {"type": "value.smpldoc.type", "tag": "value.smpldoc.tag", "folder": "value.smpldoc.folder"}


@dataclass(frozen=True)
class Problem:
    what: str
    line: int = 0
    step: int = 0  # 1 is the first; 0 is the file
    later: bool = False  # nothing the user can fix: smpldoc has no such action

    def __str__(self):
        where = ", ".join([f"step {self.step}"] * bool(self.step) + [f"line {self.line}"] * bool(self.line))
        return f"{where}: {self.what}" if where else self.what


@dataclass(frozen=True)
class Place:
    """What the mailbox has. hooks: name -> the keys kept from its answer. plugins: name -> its actions that are on.
    unready: plugin name -> why it cannot run now."""
    hooks: dict = field(default_factory=dict)
    plugins: dict = field(default_factory=dict)
    targets: tuple = ()
    mail: bool = False
    unready: dict = field(default_factory=dict)


# ---- the file -> the document ---------------------------------------------------------------
def read(node: Node):
    """(document, [Problem]). The document is None when the file does not have the shape of a workflow."""
    problems = []

    def part(where, known, step=0):
        if where.kind != "map":
            problems.append(Problem("write this as name: value lines", where.line, step))
            return {}
        for key in where.value:
            if key not in known:
                problems.append(Problem(f"{key[:40]!r} is not used here; use {', '.join(known)}", where.value[key].line, step))
        return where.value

    def pairs(where, step=0):
        """[(name, text, line)] of a map whose values are text."""
        if where is None:
            return []
        if where.kind != "map":
            problems.append(Problem("write this as name: value lines", where.line, step))
            return []
        for key, n in where.value.items():
            if n.kind != "text":
                problems.append(Problem(f"{key[:40]}: one value, not a list", n.line, step))
        return [(key, n.value, n.line) for key, n in where.value.items() if n.kind == "text"]

    top = part(node, ("name", "when", "steps"))
    name = top.get("name")
    doc = {"name": name.value if name is not None and name.kind == "text" else "", "when": [list(p) for p in pairs(top.get("when"))], "steps": []}
    steps = top.get("steps")
    if steps is None or steps.kind != "list":
        problems.append(Problem("a workflow has steps: a list, each line starting with a dash", steps.line if steps else node.line))
        return None, problems
    for n, step in enumerate(steps.value, 1):
        got = part(step, ("name", "id", "uses", "with", "if"), n)
        text = {k: got[k].value if k in got and got[k].kind == "text" else "" for k in ("name", "id", "uses")}
        doc["steps"].append({**text, "line": step.line, "with": {k: v for k, v, _ in pairs(got.get("with"), n)},
                             "if": [list(p) for p in pairs(got.get("if"), n)]})
    return doc, problems or look(doc)


def _condition(key, value):
    """One line of `when` as a rule's condition. Types, tags and folders are the exact word; the rest are patterns."""
    if key == "watch":
        return Condition("from", f"^{re.escape(value)}@{re.escape(WATCH_DOMAIN)}$")
    if key in EXACT:
        return Condition(EXACT[key], f"^{re.escape(value)}$")
    return Condition(key, value)


def _bad(conditions):
    """Why a pattern is not acceptable, or None."""
    try:
        validate_rule("x", "review", conditions)
    except RuleError as e:
        return str(e).removeprefix("condition 1: ")
    return None


def names_of(step):
    """What a step sends to: the plugin, webhook or forward target it names, or ""."""
    needs = ACTIONS[step["uses"]].needs if step["uses"] in ACTIONS else ()
    return step["with"].get(needs[0], "") if needs else ""


def id_of(step):
    """How later steps name this one: its id, or what it sends to."""
    return step["id"] or names_of(step)


def look(doc) -> list:
    """What is wrong with the document itself."""
    out = []
    if not NAME.fullmatch(doc["name"]):
        out.append(Problem("name: lowercase letters, digits and dashes, at most 41"))
    if not doc["when"]:
        out.append(Problem("when: say which documents, such as type: bill"))
    for key, value, line in doc["when"]:
        if key not in PATTERNS and key not in EXACT and key != "watch" and not key.startswith("value."):
            out.append(Problem(f"when: {key[:40]!r} is not something to look at; use {', '.join((*EXACT, 'watch', *PATTERNS))} or value.NAME", line))
        elif not value:
            out.append(Problem(f"when: {key} is empty", line))
        elif (why := _bad([_condition(key, value)])):
            out.append(Problem(f"when: {key}: {why}", line))
    if not 1 <= len(doc["steps"]) <= MAX_STEPS:
        out.append(Problem(f"a workflow has 1 to {MAX_STEPS} steps; hand longer work to a tool such as n8n with webhook/send"))
    ids, sent, over = {}, set(), False
    for n, step in enumerate(doc["steps"], 1):
        def say(what, line=step["line"], later=False, n=n):
            out.append(Problem(what, line, n, later))
        if over:
            say("no job gets here: the step before always ends the workflow. Give that one an if, or remove this one")
        action = ACTIONS.get(step["uses"])
        if action is None:
            say("say what it uses, such as uses: s3/put" if not step["uses"] else
                f"smpldoc has no action {step['uses'][:40]!r}; it has {', '.join(ACTIONS)}", later=bool(step["uses"]))
            continue
        for need in action.needs:
            if not step["with"].get(need):
                say(f"{step['uses']} needs with: {need}")
        for extra in sorted(set(step["with"]) - set(action.needs)):
            say(f"{step['uses']} does not take {extra[:40]!r}" + (f"; it takes {', '.join(action.needs)}" if action.needs else ""))
        for key, value, line in step["if"]:
            who = key.partition(".")[0]
            if key.startswith("value.") or key in EXACT or key in PATTERNS:
                condition = _condition(key, value)
            elif who in ids and key.partition(".")[2]:
                condition = Condition(f"value.{ids[who]}.{key.partition('.')[2]}", value)
            else:
                say(f"if: {key[:60]!r} is not known here: no earlier step is called {who[:40]!r}", line)
                continue
            if not value:
                say(f"if: {key} is empty", line)
            elif (why := _bad([condition])):
                say(f"if: {key}: {why}", line)
        target, name = names_of(step), id_of(step)
        if action.move == "send" and target:
            if target in sent:
                say(f"{target!r} is used by an earlier step; a workflow sends to each one once")
            sent.add(target)
            if not NAME.fullmatch(name) or name == "value" or name in PATTERNS or name in EXACT:
                say(f"id: {name[:40]!r} cannot be used; use lowercase letters, digits and dashes")
            elif name in ids:
                say(f"id: {name!r} is the id of an earlier step")
            ids[name] = target
        over = over or action.ends and not step["if"]
    return out


def fits(doc, place: Place) -> list:
    """What the mailbox lacks for this document, or has set up differently."""
    out, kept = [], {}
    for key, value, line in doc["when"]:
        if key == "watch" and "watch" not in place.plugins.get(value, ()):
            out.append(Problem(f"when: no plugin {value[:41]!r} that watches a folder", line))
    for n, step in enumerate(doc["steps"], 1):
        def say(what, line=step["line"], n=n):
            out.append(Problem(what, line, n))
        target, uses = names_of(step), step["uses"]
        if uses == "s3/put":
            if "put" not in place.plugins.get(target, ()):
                say(f"no plugin {target!r} that writes to a bucket: add it under Plugins")
            elif target in place.unready:
                say(f"plugin {target!r}: {place.unready[target]}")
            kept[id_of(step)] = {"files"}
        elif uses == "webhook/send":
            if target not in place.hooks:
                say(f"no webhook {target!r}: add it under Webhooks")
            kept[id_of(step)] = set(place.hooks.get(target, ()))
        elif uses == "email/forward":
            if target not in place.targets:
                say(f"no forward target {target!r}: add it under Forward targets")
            if not place.mail:
                say("no mail server is set up to send email (CONFIG.md, SMPLDOC_SMTP_HOST)")
        for key, _value, line in step["if"]:
            who, _, what = key.partition(".")
            if who in kept and what not in kept[who]:
                gives = f"; it gives {', '.join(sorted(kept[who]))}" if kept[who] else ": keep it from the webhook's answer (keep=)"
                say(f"if: {who} gives no {what!r}{gives}", line)
    return out


# ---- running --------------------------------------------------------------------------------
def start_rules(docs) -> list:
    """One rule for each workflow: it matches when the workflow starts. Its id is the workflow's name."""
    return [Rule(d["name"], "", d["name"], "send", d["name"], True, tuple(_condition(k, v) for k, v, _ in d["when"]), "") for d in docs]


def step_rules(doc, after=-1) -> list:
    """One rule for each later step that has an `if`. Its id is the step's place."""
    ids = {id_of(s): names_of(s) for s in doc["steps"] if ACTIONS[s["uses"]].move == "send"}

    def condition(key, value):
        who, _, what = key.partition(".")
        return Condition(f"value.{ids[who]}.{what}", value) if who in ids else _condition(key, value)
    return [Rule(str(n), "", "", "send", str(n), True, tuple(condition(k, v) for k, v, _ in s["if"]), "")
            for n, s in enumerate(doc["steps"]) if n > after and s["if"]]


def next_step(doc, after, matched):
    """(the place of the step to take after `after`, or None at the end; the places skipped). matched: ids of step_rules that match."""
    skipped = []
    for n in range(after + 1, len(doc["steps"])):
        if not doc["steps"][n]["if"] or str(n) in matched:
            return n, skipped
        skipped.append(n)
    return None, skipped


def place_of(doc, target):
    """The place of the step that sends to this webhook or plugin, or None."""
    return next((n for n, s in enumerate(doc["steps"]) if s["uses"] in ACTIONS and ACTIONS[s["uses"]].move == "send" and names_of(s) == target), None)


def validate_entry(name, settings) -> dict:
    """The saved form (domain/entries.py), checked again whoever wrote it. ValueError with a reason."""
    if set(settings) != {"on", "doc", "file"} or not isinstance(settings["on"], bool) or not isinstance(settings["file"], str):
        raise ValueError("a workflow is saved with its file, and is on or off")
    if len(settings["file"]) > MAX_FILE:
        raise ValueError(f"a workflow file has at most {MAX_FILE} characters")
    try:
        problems = look(settings["doc"])
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ValueError("this is not a workflow") from None
    if problems:
        raise ValueError(str(problems[0]))
    if settings["doc"]["name"] != name:
        raise ValueError("a workflow is saved under its own name")
    return {"on": settings["on"], "doc": settings["doc"], "file": settings["file"]}
