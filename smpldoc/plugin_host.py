"""The plugin manager (docs/PLUGINS.md): load, check, test and run the plugins operators set up, and keep one
broken action from touching anything else.

- Every call into a module's action runs in its own short-lived process with a time limit and a memory limit
  (run_child), so a crash, a hang or a memory blow-up costs that one call.
- Each plugin is checked again before it runs (_vet). Settings this version refuses are shown as refused, never run.
- State is kept per action (`acme/archive/put`): three failed calls in a row mark that action broken. It is
  left alone for 15 minutes, then tried once. Calls are counted by kind, so a watch that can list a folder
  but not read its files is broken too, until a read works; the plugin's other actions, other plugins, mail and jobs carry
  on. The states are written to <data>/plugins/state.json (names, actions, states and codes only) for the
  `plugins` command and the portal.

- A watch never holds up mail: its call is waited for a few seconds, then goes on beside the engine, and a later
  cycle takes the answer (_in_time). A folder of any length is listed in parts, one a cycle.

The `in` actions (watch) bring work in: PluginMailIn puts them beside the mail source, so a new file becomes a
job exactly like a new email and goes through the same pipeline, journal and rules. The `out` actions (put)
take work out: a rule's send move names the plugin, and the runner calls find() and put() (domain/runner.py)."""
import hashlib
import json
import mimetypes
import os
import subprocess
import sys
import threading
import time
from email.message import EmailMessage
from email.utils import formatdate
from pathlib import Path

from smpldoc.domain.answer_form import judge
from smpldoc.domain.errors import MessageTooLarge, StillRunning
from smpldoc.domain.models import Inbound
from smpldoc.domain.plugins import (DOMAIN, PluginError, action_settings, actions_on, decode_bytes, encode_bytes,
                                    out_action, vet_plugin)

ROOT = str(Path(__file__).resolve().parents[1])  # the folder that holds the `smpldoc` package
# The child sets its own ceilings on memory and CPU time first (argv[2], argv[3]), then serves one request.
# Done in the child, not with preexec_fn, which is unsafe in a process that runs threads (the portal does).
CODE = ("import resource, sys; m, c = int(sys.argv[2]), int(sys.argv[3]); "
        "resource.setrlimit(resource.RLIMIT_AS, (m, m)); resource.setrlimit(resource.RLIMIT_CPU, (c, c)); "
        "sys.path.insert(0, sys.argv[1]); from smpldoc.modules import serve; serve(int(sys.argv[4]))")
# What a child process may see of the container's environment: credentials for the platform role, the proxy and
# the trust store the operator set. Nothing else, so a plugin never sees another setting or secret.
CHILD_ENV = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_SHARED_CREDENTIALS_FILE", "AWS_PROFILE",
             "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI", "HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy", "SSL_CERT_FILE", "SSL_CERT_DIR")
# A module that has no business with the platform's own credentials never sees them.
NO_AWS = frozenset({"openrouter"})
CALL_SECONDS = 60
GRACE_SECONDS = 5  # how long the engine waits for a watch or an upload before it goes on with other work
NUDGE_SECONDS = 20  # a late answer wakes the engine, at most this often: each time it also asks the relay
MEMORY_BYTES = 256 << 20  # half of the example container (compose.yaml, deploy/kubernetes), so a call never crowds out the engine
MIN_REQUEST = 40_000_000


def limits(max_bytes):
    """(memory, request) in bytes for one call: the usual ones, or more where the operator allows larger files. A file is
    held in the process about four times over, once as base64 text."""
    return max(MEMORY_BYTES, (96 << 20) + 5 * max_bytes), max(MIN_REQUEST, max_bytes // 2 * 3)


FAILS_TO_BREAK = 3
PAUSE_SECONDS = 900
SHOWN_SECONDS = 3600  # /health names a broken action for an hour after its last failed call (docs/OPERATIONS.md)
MAX_SEEN = 100_000


class NotYet(StillRunning, OSError):
    """The bucket has not answered yet. Its call goes on, and a later cycle takes the answer."""


class PluginFailed(Exception):
    """A call into an upload action failed this time. The runner tries again, then holds the job."""
    permanent = False


class PluginBroken(Exception):
    """The action is paused after failing in a row (SD-PLUG-102): no call is made until the pause ends."""
    permanent = True


class PluginRefused(Exception):
    """This version refuses the plugin's saved setup (SD-PLUG-103): it is never run."""
    permanent = True


def run_child(request, timeout=CALL_SECONDS, env=None):
    """One call into a module's action, in its own process. Always returns {"ok": ...}; never raises."""
    env = os.environ if env is None else env
    child_env = {"LANG": "C.UTF-8", **{k: env[k] for k in CHILD_ENV if env.get(k)
                                          and not (k.startswith("AWS_") and request.get("kind") in NO_AWS)}}
    try:
        memory, size = limits(int(request.get("max_bytes") or 0))
        done = subprocess.run([sys.executable, "-I", "-B", "-c", CODE, ROOT, str(memory), str(int(timeout) + 5), str(size)],
                              input=json.dumps(request).encode(), capture_output=True, timeout=timeout, env=child_env)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "TimedOut", "reason": f"no answer within {int(timeout)} seconds"}
    except OSError:  # the machine has no process or memory to spare for it now
        return {"ok": False, "error": "NotStarted", "reason": "the plugin process could not be started"}
    if done.returncode != 0:
        return {"ok": False, "error": "Crashed", "reason": f"the plugin process ended with code {done.returncode}"}
    try:
        answer = json.loads(done.stdout)
    except ValueError:
        answer = None
    if not isinstance(answer, dict) or not isinstance(answer.get("ok"), bool):
        return {"ok": False, "error": "Crashed", "reason": "the plugin process gave no readable answer"}
    return answer


class SeenFiles:
    """The files a watch has already turned into jobs: key -> etag, in <data>/plugins/. A file whose etag
    changes is new again. A lost file only costs a re-read: the job's id comes from the file, so it is not
    made twice."""

    def __init__(self, data_dir, company_id, name):
        self.path = os.path.join(data_dir, "plugins", f"seen-{company_id}-{name}.json")
        try:
            with open(self.path, encoding="utf-8") as f:
                self.files = json.load(f)
        except (OSError, ValueError):
            self.files = {}

    def has(self, key, etag):
        return self.files.get(key) == etag

    def add(self, key, etag):
        self.files.pop(key, None)
        self.files[key] = etag
        for old in list(self.files)[:-MAX_SEEN]:
            del self.files[old]
        self._save()

    def keep_only(self, keys):
        """Forget files no longer in the folder (only after a complete listing), so one put back is new."""
        gone = set(self.files) - set(keys)
        for key in gone:
            del self.files[key]
        if gone:
            self._save()

    def _save(self):
        _write_json(self.path, self.files)


def _write_json(path, data):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def _iso(seconds):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


def read_states(data_dir):
    try:
        with open(os.path.join(data_dir, "plugins", "state.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


class PluginHost:
    def __init__(self, store, data_dir, *, env=None, log=None, run=None, clock=time.time, max_bytes=25_000_000,
                 timeout=CALL_SECONDS, grace=GRACE_SECONDS, nudge=None):
        self.store, self.data_dir, self.env = store, data_dir, os.environ if env is None else env
        self.log, self.run, self.clock = log or (lambda line: None), run or run_child, clock
        self.max_bytes, self.timeout, self.grace = max_bytes, timeout, grace
        self.nudge = nudge or (lambda: None)  # wakes the engine when an answer it did not wait for is there
        self._nudged, self._nudging, self._nudge_lock = -NUDGE_SECONDS, False, threading.Lock()
        self._running = {}  # company/name/action -> [(request, its answer, set when it is there)]: calls beside the engine (_in_time)
        self._part = {}  # company/name/action -> {"after": the key a long folder is listed from, "keys": those of the parts before}
        self._state = {}  # company/name -> {"state", "code", "since", "at", "setup", "fails": {call: in a row}, "until": {call: time}}
        self._unread = {}  # company/name/action -> {(key, etag): None}: files a read failed for, the longest ago first
        self._seen = {}
        self.notes = {}  # company/name/action -> a line to show beside its state (smpldoc/second_reader.py)
        self._inflight = {}  # message id -> (plugin, key, etag)

    # ---- the plugins and their state, per action -------------------------------------------
    def _plugins(self):
        """The plugins this version accepts, each with its settings checked; the state of each action on."""
        out, every, known = [], self.store.list_plugins(), set()
        for p in every:
            ref = f"{p.company_id}/{p.name}"
            try:
                self._vet(p)
            except PluginError:
                known.add(ref)
                if self._state.get(ref, {}).get("state") != "refused":
                    self._set(ref, "refused", "SD-PLUG-103")
                    self.log({"lane": "engine", "component": "engine.plugins", "company": p.company_id, "plugin": p.name,
                              "kind": p.kind, "event": "plugin.refused", "level": "error", "code": "SD-PLUG-103"})
                continue
            self._state.pop(ref, None)  # refused before, accepted now
            for action in actions_on(p):
                known.add(f"{ref}/{action}")
                setup = (p.kind, action_settings(p.settings, action))
                if self._state.get(f"{ref}/{action}", {}).get("setup") != setup:  # new, or set up anew under its old name
                    self._set(f"{ref}/{action}", "loaded", None, setup=setup)
                    self._unread.pop(f"{ref}/{action}", None)
                    self._part.pop(f"{ref}/{action}", None)
            out.append(p)
        for ref in set(self._state) - known:  # deleted, or the action switched off
            del self._state[ref]
            for kept in (self._unread, self._running, self._part):
                kept.pop(ref, None)
        self._save_states()
        return out

    def _vet(self, plugin):
        """The full check of one saved setup before it runs: its settings (vet_plugin), and that a file whose content is
        sent to the service is not one of the container's own secrets. PluginError says why not."""
        settings = vet_plugin(plugin.name, plugin.kind, plugin.settings)
        for sent in ("key-id-file", "key-file"):
            if sent not in settings:
                continue
            secrets = [v for k, v in self.env.items() if k.startswith("SMPLDOC_") and k.endswith("_FILE") and v]
            own = {os.path.realpath(p) for p in (*secrets, os.path.join(self.data_dir, "relay_token"))}  # link.py saves it there
            if os.path.realpath(settings[sent]) in own:
                raise PluginError(f"{sent} is one of the container's own secrets; name a file made for this plugin")
        return settings

    def _set(self, ref, state, code, **extra):
        now, setup = self.clock(), self._state.get(ref, {}).get("setup")
        self._state[ref] = {"state": state, "code": code, "since": _iso(now), "at": now, "setup": setup, "fails": {}, "until": {}, **extra}

    def problem(self):
        """What is wrong with the plugins now, for /health: (code, since) or None. A refused setup counts until it is gone;
        a broken action for an hour after its last failed call."""
        states = list(self._state.values())  # a copy: /health asks from another thread
        refused = [s["at"] for s in states if s["state"] == "refused"]
        if refused:
            return "SD-PLUG-103", min(refused)
        broken = [s["at"] for s in states if s["state"] == "broken" and self.clock() - s["at"] < SHOWN_SECONDS]
        return ("SD-PLUG-102", max(broken)) if broken else None

    def states(self):
        return {ref: {**{k: v for k, v in s.items() if k in ("state", "code", "since")},
                      **({"note": self.notes[ref]} if self.notes.get(ref) else {})} for ref, s in self._state.items()}

    def _save_states(self):
        try:
            _write_json(os.path.join(self.data_dir, "plugins", "state.json"), self.states())
        except OSError:
            pass  # the state file is for people; the plugins work without it

    def _request(self, plugin, action, call, args=None):
        return {"kind": plugin.kind, "action": action, "call": call, "settings": action_settings(plugin.settings, action),
                "args": args or {}, "max_bytes": self.max_bytes}

    def _call(self, plugin, action, call, args=None, in_time=False):
        """One guarded call into one action. Counts failures in a row of each kind of call; the third marks the action
        broken, and only that kind of call working again clears it. None on failure. With `in_time` it raises NotYet
        when there is no answer after a few seconds; asked again, it takes the answer once it is there."""
        ref = f"{plugin.company_id}/{plugin.name}/{action}"
        state = self._state[ref]
        paused = self.clock() < state["until"].get(call, 0)
        if paused and call != "fetch":  # poll() picks what may be read during a pause
            return None
        request = self._request(plugin, action, call, args)
        answer = self._in_time(ref, request) if in_time else self.run(request, timeout=self.timeout, env=self.env)
        return self._settle(plugin, action, call, answer, paused)

    def _in_time(self, ref, request):
        """The answer to this request, or NotYet. Each action has one call running at most, on a thread of its own: while
        that one hangs, nothing more is asked of its bucket, and nothing else waits for it."""
        calls = self._running.setdefault(ref, [])
        mine = next((c for c in calls if c[0] == request), None)
        if any(not c[2].is_set() for c in calls):  # it had its few seconds when it was started
            raise NotYet("the bucket has not answered yet")
        if mine is None:
            calls[:] = [c for c in calls if c[0]["call"] != request["call"]]  # an answer nobody came for
            mine, late = (request, {}, threading.Event()), threading.Event()
            calls.append(mine)
            threading.Thread(target=self._run_beside, args=(*mine, late), daemon=True).start()
            if not mine[2].wait(self.grace):
                late.set()
                if not mine[2].is_set():  # answered just now: take it after all
                    raise NotYet("the bucket has not answered yet")
        calls.remove(mine)
        return mine[1]

    def _run_beside(self, request, answer, there, late):
        try:
            answer.update(self.run(request, timeout=self.timeout, env=self.env))
        except Exception as exc:  # the same as a call that failed: its class only
            answer.update(ok=False, error=type(exc).__name__)
        finally:
            there.set()
            if late.is_set():
                self._wake()

    def _wake(self):
        """Nudge the engine now, or as soon as the last nudge is long enough ago. Many answers make one nudge."""
        with self._nudge_lock:
            if self._nudging:
                return
            self._nudging, wait = True, max(0.0, self._nudged + NUDGE_SECONDS - time.monotonic())

        def go():
            with self._nudge_lock:
                self._nudging, self._nudged = False, time.monotonic()
            self.nudge()
        if wait:
            timer = threading.Timer(wait, go)
            timer.daemon = True
            timer.start()
        else:
            go()

    def _settle(self, plugin, action, call, answer, paused=False):
        """Count what one call brought: its result, or None for a failure."""
        ref = f"{plugin.company_id}/{plugin.name}/{action}"
        where = {"company": plugin.company_id, "plugin": plugin.name, "kind": plugin.kind, "action": action, "call": call}
        if answer.get("ok"):
            self._works(ref, call, where)
            return answer["result"]
        if answer.get("error") == "TooLarge" and call != "list":  # a file, not the folder's listing
            raise MessageTooLarge("the file is over the size limit")
        self._fails(ref, call, where, answer.get("error"), paused)
        return None

    def _fails(self, ref, call, where, error, paused=False):
        """Count one failure of this kind of call. The third in a row marks the action broken and pauses that kind."""
        state = self._state[ref]
        fails = {**state["fails"], call: state["fails"].get(call, 0) + 1}
        if fails[call] >= FAILS_TO_BREAK and not paused:
            self._set(ref, "broken", "SD-PLUG-102", until={**state["until"], call: self.clock() + PAUSE_SECONDS}, fails=fails)
            self.log({"lane": "engine", "component": "engine.plugins", **where, "event": "plugin.broken", "level": "error",
                      "code": "SD-PLUG-102", "error": str(error)[:40], "tries": FAILS_TO_BREAK,
                      "pause_seconds": PAUSE_SECONDS})
            self._save_states()
        else:
            state["fails"] = fails
            self.log({"lane": "engine", "component": "engine.plugins", **where, "event": "plugin.failed", "level": "warn",
                      "code": "SD-PLUG-101", "error": str(error)[:40], "try": fails[call]})

    def _works(self, ref, call, where):
        """This kind of call works. The action has recovered once no other kind is still failing."""
        state = self._state[ref]
        state["fails"].pop(call, None)
        if state["until"].pop(call, None) is not None and not state["until"]:
            self.log({"lane": "engine", "component": "engine.plugins", **where, "event": "plugin.recovered"})
            self._set(ref, "loaded", None, fails=state["fails"])
            self._save_states()

    def test(self, plugin):
        """A live check of one setup, now, for the `plugin-test` command and the portal: (ok, what to say). Each
        action on is checked in its own process like any call; the running state is left alone."""
        try:
            settings = self._vet(plugin)
        except PluginError as e:
            return False, f"refused: {e}"
        checked = type(plugin)(plugin.company_id, plugin.name, plugin.kind, settings)
        said, ok = [], True
        for action in actions_on(checked):
            answer = self.run(self._request(checked, action, "test"), timeout=self.timeout, env=self.env)
            if not answer.get("ok"):
                ok = False
                said.append(f"{action}: {answer.get('error')}: {answer.get('reason') or 'no details'}")
                continue
            s, got = action_settings(settings, action), answer["result"]
            if plugin.kind == "openrouter":
                good = not judge(got.get("text"), [tuple(f) for f in got["fields"]]).problems
                ok = ok and good
                said.append(f"{action}: {got.get('model') or s['model']} " + ("answers, and fills in the form" if good else
                            "answers, but does not keep to the form; choose another model"))
            elif action == "put":
                said.append(f"put can reach s3://{s['bucket']}/{got['reachable']} (writing is checked by the first upload)")
            else:
                n = got["files"]
                more = "" if got["complete"] else f" (only the first {n} looked at: the folder is larger)"
                said.append(f"watch sees {n} matching file{'' if n == 1 else 's'} in s3://{s['bucket']}/{s['folder']}{more}"
                            + (" and can read them" if got.get("read") else " (reading is checked by the first file)"))
        return ok, "; ".join(said)

    # ---- the `reader` actions (smpldoc/second_reader.py) ---------------------------------
    def with_action(self, company_id, action):
        """The company's first plugin, by name, that is loaded or paused with this action on; None when there is none."""
        return next((p for p in sorted(self._plugins(), key=lambda p: p.name)
                     if p.company_id == company_id and action in actions_on(p)), None)

    def note(self, ref, text):
        """Show a line beside an action's state in the portal and in `plugins`."""
        self.notes[ref] = text
        self._save_states()

    def may_call(self, plugin, action, call) -> bool:
        """Whether this kind of call is not paused after failing."""
        state = self._state.get(f"{plugin.company_id}/{plugin.name}/{action}")
        return state is not None and self.clock() >= state["until"].get(call, 0)

    def ask(self, plugin, action, args):
        """One guarded question to a model: {"text", "model"}, or None."""
        return self._call(plugin, action, "ask", args)

    def ask_raw(self, plugin, action, args) -> dict:
        """The same question from another thread. It touches no state here: the engine counts the answer later (settle)."""
        return self.run(self._request(plugin, action, "ask", args), timeout=self.timeout, env=self.env)

    def settle(self, plugin, action, call, answer):
        if f"{plugin.company_id}/{plugin.name}/{action}" in self._state:  # not deleted meanwhile
            self._settle(plugin, action, call, answer)

    # ---- the `out` actions, as a send target ---------------------------------------------
    def find(self, company_id, name):
        """The company's plugin of that name with an upload action on, or None: a send names a webhook or one of these."""
        p = self.store.get_plugin(company_id, name)
        return p if p is not None and out_action(p) else None

    def busy(self, plugin) -> bool:
        """Is an upload of this plugin still running? Another one waits its turn, so its files need not be read yet."""
        return any(not c[2].is_set() for c in list(self._running.get(f"{plugin.company_id}/{plugin.name}/{out_action(plugin)}", ())))

    def put(self, plugin, items) -> int:
        """Write [(key, bytes)] through the plugin's upload action, in its own process. Returns how many were written, or
        raises NotYet when that takes long: the upload goes on, and the same call asked again takes its answer."""
        try:
            self._vet(plugin)
        except PluginError:
            raise PluginRefused("this version refuses the plugin's setup") from None
        action = out_action(plugin)
        ref = f"{plugin.company_id}/{plugin.name}/{action}"
        if action is None or ref not in {f"{p.company_id}/{p.name}/{a}" for p in self._plugins() for a in actions_on(p)}:
            raise PluginRefused("the plugin is not loaded")
        if sum(len(data) for _key, data in items) > self.max_bytes:
            raise MessageTooLarge("too much to upload at once")
        got = self._call(plugin, action, "put", {"items": [{"key": key, "data": encode_bytes(data)} for key, data in items]}, in_time=True)
        if got is None:
            if self._state[ref]["state"] == "broken":
                raise PluginBroken("the upload is paused after failing")
            raise PluginFailed("the upload did not go through")
        return int(got["written"])

    # ---- the `in` actions, as a mail source ----------------------------------------------
    def _seen_for(self, p):
        ref = f"{p.company_id}/{p.name}"
        if ref not in self._seen:
            self._seen[ref] = SeenFiles(self.data_dir, p.company_id, p.name)
        return self._seen[ref]

    def poll(self, limit):
        """New files of every watch. Trouble in one is counted against that action alone, as a failed call is: the
        others, and the mail polled beside them (PluginMailIn), go on."""
        out = []
        for p in self._plugins():
            if "watch" not in actions_on(p) or len(out) >= limit:
                continue
            ref = f"{p.company_id}/{p.name}/watch"
            if self.clock() < self._state[ref]["until"].get("poll", 0):
                continue
            where = {"company": p.company_id, "plugin": p.name, "kind": p.kind, "action": "watch", "call": "poll"}
            try:
                found = self._poll_one(p, limit - len(out))
            except NotYet:
                continue
            except Exception as exc:  # its class only: a message may hold a file's name
                self._fails(ref, "poll", where, type(exc).__name__)
                continue
            self._works(ref, "poll", where)
            for m, taken in found:
                self._inflight[m.id] = taken
                out.append(m)
        return out

    def _poll_one(self, p, limit):
        """Up to `limit` new files of one watch: [(message, (plugin, key, etag))]."""
        ref = f"{p.company_id}/{p.name}/watch"
        part = self._part.setdefault(ref, {"after": "", "keys": set()})
        listed = self._call(p, "watch", "list", {"after": part["after"]} if part["after"] else None, in_time=True)
        if listed is None:
            return []
        every = part["keys"] | {(f["key"], f["etag"]) for f in listed["files"]}
        out, inflight = [], {(v[0].company_id, v[0].name, v[1], v[2]) for v in self._inflight.values()}
        seen = self._seen_for(p)
        if listed["complete"]:
            seen.keep_only({key for key, _etag in every})
        company = self.store.get_company(p.company_id)
        for f in self._to_read(p, listed, seen, every):
            if len(out) >= limit:
                break
            if seen.has(f["key"], f["etag"]) or (p.company_id, p.name, f["key"], f["etag"]) in inflight:
                continue
            digest = hashlib.sha256(json.dumps([p.company_id, p.name, f["key"], f["etag"], f["size"]]).encode()).hexdigest()[:40]
            m = Inbound(id=f"plugin:{digest}", receipt=f["key"], sender=f"{p.name}@{DOMAIN}",
                        recipient=f"{company.slug}@{DOMAIN}", verdict="pass", size=max(f["size"], 0))
            out.append((m, (p, f["key"], f["etag"])))
        if not out:  # everything in this part is taken: the next cycle looks at the one after it, or starts again
            self._part[ref] = {"after": "", "keys": set()} if listed["complete"] else {"after": listed["next"], "keys": every}
        return out

    def _to_read(self, p, listed, seen, every):
        """The listed files not taken yet, in the order to try them. Files a read failed for come last. While reading is
        broken, one file a cycle: a new one, or after the pause the one that failed longest ago."""
        ref = f"{p.company_id}/{p.name}/watch"
        unread, until = self._unread.get(ref, {}), self._state[ref]["until"].get("fetch")
        there = {(f["key"], f["etag"]): f for f in listed["files"]}
        if listed["complete"]:
            for gone in [k for k in unread if k not in every]:
                del unread[gone]
            if until is not None and not unread:  # nothing left that could not be read
                self._works(ref, "fetch", {"company": p.company_id, "plugin": p.name, "kind": p.kind, "action": "watch", "call": "fetch"})
                until = None
        new = [f for k, f in there.items() if k not in unread and not seen.has(*k)]
        old = [there[k] for k in unread if k in there]
        if until is None:
            return new + old
        return (old or new)[:1] if self.clock() >= until else new[:1]

    def fetch(self, message) -> bytes:
        p, key, etag = self._inflight[message.id]
        unread = self._unread.setdefault(f"{p.company_id}/{p.name}/watch", {})
        got = self._call(p, "watch", "fetch", {"key": key}, in_time=True)  # NotYet: the runner gives it back and asks again
        unread.pop((key, etag), None)
        if got is None:
            unread[(key, etag)] = None  # to the end of the line
            raise OSError("the plugin could not fetch the file now")  # the runner gives it back and tries later
        data = decode_bytes(got["data"])
        if len(data) > self.max_bytes:
            raise MessageTooLarge("the file is over the size limit")
        name = key.rsplit("/", 1)[-1]
        kind = (mimetypes.guess_type(name)[0] or "application/octet-stream").split("/", 1)
        mail = EmailMessage()
        mail["From"], mail["To"] = message.sender, message.recipient
        mail["Subject"] = key
        mail["Date"] = formatdate(0, usegmt=True)  # fixed, so the same file is always the same bytes
        ident = message.id.split(":", 1)[1]
        mail["Message-ID"] = f"<{ident}@{DOMAIN}>"
        mail.add_attachment(data, maintype=kind[0], subtype=kind[1], filename=name)
        mail.set_boundary(f"=_{ident}")  # fixed too; the file is base64, which never holds a boundary line
        return mail.as_bytes()

    def ack(self, message):
        p, key, etag = self._inflight.pop(message.id)
        self._seen_for(p).add(key, etag)

    def nack(self, message):
        self._inflight.pop(message.id, None)

    def owns(self, message):
        return message.id.startswith("plugin:")


class PluginMailIn:
    """The mail source and the plugins that bring work in, as one source for the runner."""

    def __init__(self, mail, host):
        self.mail, self.host, self.trouble = mail, host, None

    def __getattr__(self, name):  # the relay's queue and pace, for metrics and Collect now
        return getattr(self.mail, name)

    def poll(self, limit, collect_now=False):
        """Mail, then the plugins' files. A mail source that cannot be reached does not keep the files waiting: they are
        returned, and the trouble is kept for the runner to raise once they are handled."""
        self.trouble, got = None, []
        try:
            got = self.mail.poll(limit, collect_now=True) if collect_now else self.mail.poll(limit)
        except Exception as exc:
            self.trouble = exc
        files = self.host.poll(limit) if self.host is not None else []
        if self.trouble is not None and not files:
            raise self.trouble
        return got + files

    def _for(self, message):
        return self.host if self.host is not None and self.host.owns(message) else self.mail

    def beside(self, message):
        """Whether this one can be fetched while others are. A plugin's files come one at a time."""
        beside = getattr(self.mail, "beside", None)
        return beside is not None and self._for(message) is self.mail and beside(message)

    def fetch(self, message):
        return self._for(message).fetch(message)

    def ack(self, message):
        return self._for(message).ack(message)

    def nack(self, message):
        return self._for(message).nack(message)
