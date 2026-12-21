"""The plugin manager (docs/PLUGINS.md): load, check, test and run the plugins operators set up, and keep one
broken action from touching anything else.

- Every call into a module's action runs in its own short-lived process with a time limit and a memory limit
  (run_child), so a crash, a hang or a memory blow-up costs that one call.
- Each plugin is checked again before it runs. Settings this version refuses are shown as refused, never run.
- State is kept per action (`acme/archive/put`): three failed calls in a row mark that action broken. It is
  left alone for 15 minutes, then tried once; the plugin's other actions, other plugins, mail and jobs carry
  on. The states are written to <data>/plugins/state.json (names, actions, states and codes only) for the
  `plugins` command and the portal.

The `in` actions (watch) bring work in: PluginMailIn puts them beside the mail source, so a new file becomes a
job exactly like a new email and goes through the same pipeline, journal and rules. The `out` actions (put)
take work out: a rule's send move names the plugin, and the runner calls find() and put() (domain/runner.py)."""
import hashlib
import json
import mimetypes
import os
import subprocess
import sys
import time
from email.message import EmailMessage
from email.utils import formatdate
from pathlib import Path

from smpldoc.domain.errors import MessageTooLarge
from smpldoc.domain.models import Inbound
from smpldoc.domain.plugins import (DOMAIN, PluginError, action_settings, actions_on, decode_bytes, encode_bytes,
                                    out_action, validate_plugin)

ROOT = str(Path(__file__).resolve().parents[1])  # the folder that holds the `smpldoc` package
# The child sets its own ceilings on memory and CPU time first (argv[2], argv[3]), then serves one request.
# Done in the child, not with preexec_fn, which is unsafe in a process that runs threads (the portal does).
CODE = ("import resource, sys; m, c = int(sys.argv[2]), int(sys.argv[3]); "
        "resource.setrlimit(resource.RLIMIT_AS, (m, m)); resource.setrlimit(resource.RLIMIT_CPU, (c, c)); "
        "sys.path.insert(0, sys.argv[1]); from smpldoc.modules import serve; serve()")
# What a child process may see of the container's environment: credentials for the platform role, the proxy and
# the trust store the operator set. Nothing else, so a plugin never sees another setting or secret.
CHILD_ENV = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_SHARED_CREDENTIALS_FILE", "AWS_PROFILE",
             "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI", "HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy", "SSL_CERT_FILE", "SSL_CERT_DIR")
CALL_SECONDS = 60
MEMORY_BYTES = 1 << 30
FAILS_TO_BREAK = 3
PAUSE_SECONDS = 900
MAX_SEEN = 100_000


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
    child_env = {"LANG": "C.UTF-8", **{k: env[k] for k in CHILD_ENV if env.get(k)}}
    try:
        done = subprocess.run([sys.executable, "-I", "-B", "-c", CODE, ROOT, str(MEMORY_BYTES), str(int(timeout) + 5)],
                              input=json.dumps(request).encode(), capture_output=True, timeout=timeout, env=child_env)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "TimedOut", "reason": f"no answer within {int(timeout)} seconds"}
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
                 timeout=CALL_SECONDS):
        self.store, self.data_dir, self.env = store, data_dir, os.environ if env is None else env
        self.log, self.run, self.clock = log or (lambda line: None), run or run_child, clock
        self.max_bytes, self.timeout = max_bytes, timeout
        self._state = {}  # company/name -> {"state", "code", "since", "fails", "until"}
        self._seen = {}
        self._inflight = {}  # message id -> (plugin, key, etag)

    # ---- the plugins and their state, per action -------------------------------------------
    def _plugins(self):
        """The plugins this version accepts, each with its settings checked; the state of each action on."""
        out, every, known = [], self.store.list_plugins(), set()
        for p in every:
            ref = f"{p.company_id}/{p.name}"
            try:
                validate_plugin(p.name, p.kind, p.settings)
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
                if f"{ref}/{action}" not in self._state:
                    self._set(f"{ref}/{action}", "loaded", None)
            out.append(p)
        for ref in set(self._state) - known:  # deleted, or the action switched off
            del self._state[ref]
        self._save_states()
        return out

    def _set(self, ref, state, code, **extra):
        self._state[ref] = {"state": state, "code": code, "since": _iso(self.clock()), "fails": 0, "until": 0, **extra}

    def states(self):
        return {ref: {k: v for k, v in s.items() if k in ("state", "code", "since")} for ref, s in self._state.items()}

    def _save_states(self):
        try:
            _write_json(os.path.join(self.data_dir, "plugins", "state.json"), self.states())
        except OSError:
            pass  # the state file is for people; the plugins work without it

    def _request(self, plugin, action, call, args=None):
        return {"kind": plugin.kind, "action": action, "call": call, "settings": action_settings(plugin.settings, action),
                "args": args or {}, "max_bytes": self.max_bytes}

    def _call(self, plugin, action, call, args=None):
        """One guarded call into one action. Counts that action's failures; the third in a row marks it broken.
        None on failure."""
        ref = f"{plugin.company_id}/{plugin.name}/{action}"
        state = self._state[ref]
        if state["state"] == "broken" and self.clock() < state["until"]:
            return None
        answer = self.run(self._request(plugin, action, call, args), timeout=self.timeout, env=self.env)
        where = {"company": plugin.company_id, "plugin": plugin.name, "kind": plugin.kind, "action": action, "call": call}
        if answer.get("ok"):
            if state["state"] == "broken":
                self.log({"lane": "engine", "component": "engine.plugins", **where, "event": "plugin.recovered"})
                self._set(ref, "loaded", None)
                self._save_states()
            state = self._state[ref]
            state["fails"] = 0
            return answer["result"]
        if answer.get("error") == "TooLarge":
            raise MessageTooLarge("the file is over the size limit")
        state["fails"] += 1
        if state["fails"] >= FAILS_TO_BREAK:
            self._set(ref, "broken", "SD-PLUG-102", until=self.clock() + PAUSE_SECONDS, fails=state["fails"])
            self.log({"lane": "engine", "component": "engine.plugins", **where, "event": "plugin.broken", "level": "error",
                      "code": "SD-PLUG-102", "error": str(answer.get("error"))[:40], "tries": FAILS_TO_BREAK,
                      "pause_seconds": PAUSE_SECONDS})
            self._save_states()
        else:
            self.log({"lane": "engine", "component": "engine.plugins", **where, "event": "plugin.failed", "level": "warn",
                      "code": "SD-PLUG-101", "error": str(answer.get("error"))[:40], "try": state["fails"]})
        return None

    def test(self, plugin):
        """A live check of one setup, now, for the `plugin-test` command and the portal: (ok, what to say). Each
        action on is checked in its own process like any call; the running state is left alone."""
        try:
            settings = validate_plugin(plugin.name, plugin.kind, plugin.settings)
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
            if action == "put":
                said.append(f"put can reach s3://{s['bucket']}/{got['reachable']} (writing is checked by the first upload)")
            else:
                n = got["files"]
                more = "" if got["complete"] else f" (only the first {n} looked at: the folder is larger)"
                said.append(f"watch sees {n} matching file{'' if n == 1 else 's'} in s3://{s['bucket']}/{s['folder']}{more}")
        return ok, "; ".join(said)

    # ---- the `out` actions, as a send target ---------------------------------------------
    def find(self, company_id, name):
        """The company's plugin of that name with an upload action on, or None: a send names a webhook or one of these."""
        p = self.store.get_plugin(company_id, name)
        return p if p is not None and out_action(p) else None

    def put(self, plugin, items) -> int:
        """Write [(key, bytes)] through the plugin's upload action, in its own process. Returns how many were written."""
        try:
            validate_plugin(plugin.name, plugin.kind, plugin.settings)
        except PluginError:
            raise PluginRefused("this version refuses the plugin's setup") from None
        action = out_action(plugin)
        ref = f"{plugin.company_id}/{plugin.name}/{action}"
        if action is None or ref not in {f"{p.company_id}/{p.name}/{a}" for p in self._plugins() for a in actions_on(p)}:
            raise PluginRefused("the plugin is not loaded")
        if sum(len(data) for _key, data in items) > self.max_bytes:
            raise MessageTooLarge("too much to upload at once")
        got = self._call(plugin, action, "put", {"items": [{"key": key, "data": encode_bytes(data)} for key, data in items]})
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
        out = []
        inflight = {(v[0].company_id, v[0].name, v[1], v[2]) for v in self._inflight.values()}
        for p in self._plugins():
            if "watch" not in actions_on(p) or len(out) >= limit:
                continue
            listed = self._call(p, "watch", "list")
            if listed is None:
                continue
            seen = self._seen_for(p)
            if listed["complete"]:
                seen.keep_only({f["key"] for f in listed["files"]})
            company = self.store.get_company(p.company_id)
            for f in listed["files"]:
                if len(out) >= limit:
                    break
                if seen.has(f["key"], f["etag"]) or (p.company_id, p.name, f["key"], f["etag"]) in inflight:
                    continue
                digest = hashlib.sha256(json.dumps([p.company_id, p.name, f["key"], f["etag"], f["size"]]).encode()).hexdigest()[:40]
                m = Inbound(id=f"plugin:{digest}", receipt=f["key"], sender=f"{p.name}@{DOMAIN}",
                            recipient=f"{company.slug}@{DOMAIN}", verdict="pass", size=max(f["size"], 0))
                self._inflight[m.id] = (p, f["key"], f["etag"])
                out.append(m)
        return out

    def fetch(self, message) -> bytes:
        p, key, _etag = self._inflight[message.id]
        got = self._call(p, "watch", "fetch", {"key": key})
        if got is None:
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
        mail["Message-ID"] = f"<{message.id.split(':', 1)[1]}@{DOMAIN}>"
        mail.add_attachment(data, maintype=kind[0], subtype=kind[1], filename=name)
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
        self.mail, self.host = mail, host

    def __getattr__(self, name):  # the relay's queue and pace, for metrics and Collect now
        return getattr(self.mail, name)

    def poll(self, limit, collect_now=False):
        got = self.mail.poll(limit, collect_now=True) if collect_now else self.mail.poll(limit)
        return got + (self.host.poll(limit) if self.host is not None else [])

    def _for(self, message):
        return self.host if self.host is not None and self.host.owns(message) else self.mail

    def fetch(self, message):
        return self._for(message).fetch(message)

    def ack(self, message):
        return self._for(message).ack(message)

    def nack(self, message):
        return self._for(message).nack(message)
