"""The second reader (docs/modules/openrouter.md): when a job's documents go to an AI model, and what happens with the
answer. The model is asked through a plugin with a `read` or `compare` action, in its own process like any plugin call
(smpldoc/plugin_host.py). What may be asked and what is accepted is domain/answer_form.py.

- read: asked while the job is processed. It only adds values the built-in reader did not find, and never replaces one.
  Whatever is not clear (no answer, a refused value, a value that is not on the page) makes the job wait for a person.
- compare: asked after the job is done, on a thread of its own, so it holds nothing up. It never changes the job.

Every call counts towards the plugin's daily limit, which survives a restart. Nothing here raises: trouble with the AI is
never trouble for the job."""
import json
import os
import queue
import threading
import time
from collections import deque
from dataclasses import dataclass

from smpldoc.adapters.openrouter import picture
from smpldoc.domain import answer_form as af
from smpldoc.domain import known_fields as kf
from smpldoc.domain import reading as rd
from smpldoc.domain.errors import StorageDown
from smpldoc.domain.plugins import action_settings, actions_on
from smpldoc.domain.trend import OWN_FAULT
from smpldoc.plugin_host import _write_json as write_json

SMALL = 20_000  # bytes: an image below this that says nothing is a logo or a signature picture, not a document
FEW_LETTERS, DOUBTFUL = 20, 0.6  # fewer letters on all pages: nothing was read. A confidence below this: read, but not sure
WAITING = 5  # comparisons kept in line; more are left out rather than kept for later
MAX_COMPARED = 5_000_000  # bytes of a document that is compared, so a full line stays small in memory


@dataclass(frozen=True)
class Asked:
    """What the AI brought to one job."""
    values: tuple  # (document id, name, value)
    hold: bool  # a person looks before any rule acts
    outcome: str  # answered | unclear | no-answer
    note: str  # field names and codes only


@dataclass(frozen=True)
class Read:
    """One document that went to the built-in reader."""
    id: str
    load: object  # a function that gives its bytes; asked only when they are needed
    got: object  # a Reading, or the code of why there is none


def page_texts(reading) -> tuple:
    return tuple(" ".join(w.text for w in page.words) for page in reading.pages)


def says_nothing(reading) -> bool:
    return sum(c.isalnum() for text in page_texts(reading) for c in text) < FEW_LETTERS


class SecondReader:
    def __init__(self, host, pictures, data_dir, *, log=None, clock=time.time, background=True, progress=None):
        self.host, self.pictures, self.log, self.clock = host, pictures, log or (lambda line: None), clock
        self.progress = progress or (lambda: None)
        self._spent_file = os.path.join(data_dir, "plugins", "ai-calls.json")
        self._total_file = os.path.join(data_dir, "plugins", "ai-compared.json")
        self._lock = threading.Lock()  # the day's calls are counted from two threads
        self._spent, self._totals = self._load(self._spent_file), self._load(self._total_file)
        self._said = {}  # plugin -> the day its limit was said
        self._line, self._done, self._thread, self._background = queue.Queue(WAITING), deque(), None, background
        for ref, total in self._totals.items():
            self.host.notes[ref] = self._told(total)

    # ---- asking -------------------------------------------------------------------------------
    def _load(self, path):
        try:
            with open(path, encoding="utf-8") as f:
                got = json.load(f)
            return got if isinstance(got, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, path, data):
        try:
            write_json(path, data)
        except OSError:
            pass  # a full disk: the count in memory is right until a restart

    def _may_spend(self, plugin, settings, action) -> bool:
        """Count one call, or say no: the day's limit is reached. With both actions on, comparing stops at half of it, so
        there is always something left for a document that could not be read."""
        ref, day = f"{plugin.company_id}/{plugin.name}", time.strftime("%Y-%m-%d", time.gmtime(self.clock()))
        with self._lock:
            used = self._spent.get(ref) or {}
            calls = used.get("calls", 0) if used.get("day") == day else 0
            limit = int(settings["daily-limit"])
            if calls < (limit // 2 if action == "compare" and "read" in actions_on(plugin) else limit):
                self._spent[ref] = {"day": day, "calls": calls + 1}
                self._save(self._spent_file, self._spent)
                return True
            if action == "compare":  # nothing waits for a comparison
                return False
            said, self._said[ref] = self._said.get(ref), day
        if said != day:
            self.log({"lane": "engine", "component": "engine.plugins", "company": plugin.company_id, "plugin": plugin.name,
                      "kind": plugin.kind, "event": "ai.limit", "level": "warn", "code": "SD-PLUG-104", "calls": calls})
        return False

    def _args(self, question, fields, pictures):
        return {"question": question, "fields": [list(f) for f in fields], "pictures": [list(p) for p in pictures]}

    # ---- read ---------------------------------------------------------------------------------
    def read(self, job, docs, found):
        """What the AI adds to a job, or None when it was not asked. docs: (id, load, Reading or code) of each PDF and image
        of the job (Read). found: the (name, value)
        pairs the built-in reader has from all of the job's documents."""
        try:
            return self._read(job, docs, found)
        except StorageDown:
            raise  # not the AI's trouble: the job waits for the storage like any other work
        except Exception as exc:  # its class only: a message may hold document text
            self.log({"lane": "engine", "component": "engine.plugins", "trace": job.id, "company": job.company_id, "event": "ai.error",
                      "level": "warn", "code": "SD-PLUG-101", "error": type(exc).__name__})
            return Asked((), True, "no-answer", "the AI reader stopped on an error")

    def _read(self, job, docs, found):
        plugin = self.host.with_action(job.company_id, "read")
        if plugin is None:
            return None
        s = action_settings(plugin.settings, "read")
        fields, names = af.parse_fields(s["fields"]), {n for n, _ in found}
        values, notes, hold, outcomes, started = [], [], False, [], self.clock()
        for doc in (Read(*d) for d in docs):
            wanted, unsure = self._wanted(doc, s, fields, names)
            if not wanted:
                continue
            data = doc.load()
            kind = rd.sniff(data)
            if kind in ("png", "jpeg") and len(data) < SMALL:
                continue
            words = () if isinstance(doc.got, str) else page_texts(doc.got)
            answer = self._ask(plugin, s, kind, data, wanted, words)
            if answer is None:
                outcomes.append("no-answer")
                notes.append("no answer")
                continue
            against = [(f.name, f.value) for f in kf.read(doc.got)] if unsure else []
            differs = [n for n, result, _b, _a in af.compare(against, answer, wanted) if n in unsure and result == "different"]
            new = [(n, v) for n, v in answer.values if n not in names]
            values += [(doc.id, n, v) for n, v in new]
            names |= {n for n, _ in new}
            unclear = [f"{n or 'the answer'} ({why})" for n, why in answer.problems] + [f"{n} (not on the page)" for n in answer.unseen] \
                + [f"{n} (read differently)" for n in differs]
            outcomes.append("unclear" if unclear else "answered")
            notes.append("; ".join(t for t in (
                "read " + ", ".join(n for n, _ in new) if new else "",
                "not there: " + ", ".join(answer.missing) if answer.missing else "",
                "unclear: " + ", ".join(unclear) if unclear else "") if t) or "nothing new")
            hold = hold or bool(unclear)
        if not outcomes:
            return None
        outcome = next((o for o in ("no-answer", "unclear") if o in outcomes), "answered")
        hold = hold or outcome == "no-answer" or s["then"] == "hold" and bool(values)
        self.log({"lane": "engine", "component": "engine.plugins", "trace": job.id, "company": job.company_id, "plugin": plugin.name,
                  "kind": plugin.kind, "event": "ai.read", "outcome": outcome, "documents": len(outcomes), "kept": len(values),
                  "held": hold, "ms": int((self.clock() - started) * 1000)})
        return Asked(tuple(values), hold, outcome, " | ".join(notes)[:500])

    @staticmethod
    def _wanted(doc, s, fields, names):
        """(the fields to ask for from this document, the names among them the built-in reader was not sure of)."""
        if isinstance(doc.got, str):
            return ((), frozenset()) if doc.got in OWN_FAULT else (tuple(f for f in fields if f[0] not in names), frozenset())
        if says_nothing(doc.got):
            return tuple(f for f in fields if f[0] not in names), frozenset()
        if s["when"] != "unsure":
            return (), frozenset()
        doubted = frozenset(f.name for f in kf.read(doc.got) if f.confidence < DOUBTFUL)
        return tuple(f for f in fields if f[0] not in names or f[0] in doubted), doubted

    def _ask(self, plugin, s, kind, data, fields, words):
        self.progress()
        pictures = [picture(*p) for p in self.pictures(kind, data)]
        if not pictures:
            return None

        def call(question):
            self.progress()
            if not self.host.may_call(plugin, "read", "ask") or not self._may_spend(plugin, s, "read"):
                return None
            got = self.host.ask(plugin, "read", self._args(question, fields, pictures))
            return None if got is None else got.get("text")
        return af.fill(call, fields, words)

    # ---- compare ------------------------------------------------------------------------------
    def compare_later(self, job, docs) -> bool:
        """Put a finished job in line to be compared, when it is one of the few. True when it was."""
        try:
            return self._compare_later(job, docs)
        except Exception:  # noqa: BLE001 - the job is done; it is only not compared
            return False

    def _compare_later(self, job, docs):
        plugin = self.host.with_action(job.company_id, "compare")
        if plugin is None:
            return False
        s = action_settings(plugin.settings, "compare")
        if not af.chosen(job.id, s["how-often"]) or not self.host.may_call(plugin, "compare", "ask"):
            return False
        for doc in (Read(*d) for d in docs):
            if isinstance(doc.got, str) or says_nothing(doc.got):
                continue
            data = doc.load()
            if len(data) > MAX_COMPARED:
                continue
            built_in = [(f.name, f.value) for f in kf.read(doc.got)]
            fields = list(af.parse_fields(s["fields"])) if s.get("fields") else []
            for name, _ in built_in:
                if name not in dict(fields) and af.NAME.fullmatch(name) and len(fields) < af.MAX_FIELDS:
                    fields.append((name, "text"))
            if not fields:
                continue
            task = (job, plugin, s, data, page_texts(doc.got), tuple(fields), built_in)
            if not self._background:
                self._done.append(self._compare(*task))
                return True
            try:
                self._line.put_nowait(task)
            except queue.Full:
                return False
            if self._thread is None:
                self._thread = threading.Thread(target=self._work, daemon=True, name="ai-compare")
                self._thread.start()
            return True
        return False

    def _work(self):
        while True:
            self._done.append(self._compare(*self._line.get()))

    def _compare(self, job, plugin, s, data, words, fields, built_in):
        """One comparison, on the second thread: the calls and their answers. The engine writes down the outcome (compared)."""
        answers, found, answer = [], [], None
        try:
            pictures = [picture(*p) for p in self.pictures(rd.sniff(data), data)]

            def call(question):
                if not self._may_spend(plugin, s, "compare"):
                    return None
                answers.append(self.host.ask_raw(plugin, "compare", self._args(question, fields, pictures)))
                return answers[-1]["result"].get("text") if answers[-1].get("ok") else None
            answer = af.fill(call, fields, words) if pictures else None
            found = af.compare(built_in, answer, fields) if answer is not None else []
        except Exception as exc:  # its class only
            answers.append({"ok": False, "error": type(exc).__name__})
        return job, plugin, answers, answer, found

    def compared(self):
        """The comparisons finished since the last call, for the engine to write down: [(job, outcome, [detail of each event])]."""
        out = []
        while self._done:
            job, plugin, answers, answer, found = self._done.popleft()
            for got in answers:
                self.host.settle(plugin, "compare", "ask", got)
            if answer is None or not found and answer.problems:
                self._say_compared(job, plugin, "no-answer", {})
                continue
            count = {k: sum(1 for _n, result, _b, _a in found if result == k) for k in ("same", "different", "only-ai", "only-built-in")}
            self._add_up(plugin, count)
            outcome = "same" if count["same"] == len(found) else "different"
            self._say_compared(job, plugin, outcome, count)
            words = {"different": "{n}: read as {b!r}, the AI says {a!r}", "only-ai": "{n}: only the AI found {a!r}",
                     "only-built-in": "{n}: the AI did not find {b!r}"}
            details = [f"{count['same']} of {len(found)} values the same"]
            details += [words[result].format(n=n, b=b[:100], a=a[:100]) for n, result, b, a in found if result != "same"]
            out.append((job, outcome, details))
        return out

    def _say_compared(self, job, plugin, outcome, count):
        self.log({"lane": "engine", "component": "engine.plugins", "trace": job.id, "company": job.company_id, "plugin": plugin.name,
                  "kind": plugin.kind, "event": "ai.compared", "outcome": outcome, **{k.replace("-", "_"): v for k, v in count.items()}})

    def _add_up(self, plugin, count):
        """The plugin's running total, shown beside it in the portal and by `plugins`. A new model starts a new one."""
        ref, model = f"{plugin.company_id}/{plugin.name}/compare", plugin.settings["model"]
        total = self._totals.get(ref) or {}
        if total.get("model") != model:
            total = {"model": model, "documents": 0}
        total = {**total, "documents": total["documents"] + 1, **{k: total.get(k, 0) + v for k, v in count.items()}}
        self._totals[ref] = total
        self.host.note(ref, self._told(total))
        self._save(self._total_file, self._totals)

    @staticmethod
    def _told(total) -> str:
        try:
            values = sum(total.get(k, 0) for k in ("same", "different", "only-ai", "only-built-in"))
            return f"{total.get('same', 0)} of {values} values the same in {total['documents']} document{'' if total['documents'] == 1 else 's'}"
        except (TypeError, KeyError, AttributeError):
            return ""
