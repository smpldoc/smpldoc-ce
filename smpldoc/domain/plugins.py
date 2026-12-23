"""Plugins, the pure part (docs/PLUGINS.md, docs/modules/): which modules exist, the actions inside each, the
typed settings they take, and the checks every setup passes before it is saved or run.

A module is one product, such as an S3-compatible bucket. Its actions are switches inside it: `watch` brings
files in, `put` writes them out. A plugin is a named, typed setup of a module: the settings its actions share,
the actions switched on (`actions=watch,put`) and each action's own settings, written with its name in front
(`watch.folder=in/`). It is never code: anything that is not one of the module's settings, or not of its type,
is refused with a reason. The manager (smpldoc/plugin_host.py) loads, tests and runs plugins, each action on
its own; each action's work lives in smpldoc/modules/<module>/<action>.py and runs in a separate short-lived
process.

Secrets are never a setting. A setting can only name a file that holds one."""
import base64
import ipaddress
import json
import os.path
import re
import socket
import unicodedata
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urlsplit

from .answer_form import FormError, parse_fields
from .errors import SmpldocError
from .rules import _unsafe
from .schema_check import check

NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
SEGMENT = re.compile(r"^[^/\\\x00-\x1f\x7f]{1,255}$")  # the same as an S3 key segment smpldoc accepts
MAX_PLUGINS = 20  # per company
MAX_IMPORT_BYTES = 256_000
DOMAIN = "plugins.smpldoc.invalid"  # the sender and recipient domain of a job a plugin brought in; .invalid never routes


class PluginError(SmpldocError):
    """A plugin setup is not acceptable. The message says why and is safe to show."""


@dataclass(frozen=True)
class Plugin:
    """A plugin an operator set up for a company."""
    company_id: str
    name: str
    kind: str
    settings: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Action:
    """One switch inside a module: watch, put. Its settings are written with the action's name in front,
    `watch.folder=in/`, and it runs, fails and pauses on its own."""
    name: str
    direction: str  # in: brings work in, like a mail source; out: a rule's send move names the plugin; reader: reads documents
    label: str
    properties: dict  # its own settings, as JSON Schema properties the standard-library checker understands
    defaults: dict
    calls: tuple  # what the manager may ask the action's code to do
    check: object  # its own settings with the module's -> the same, or PluginError


@dataclass(frozen=True)
class Module:
    """One product: the settings its actions share, asked once, and the actions an operator switches on."""
    name: str
    label: str
    properties: dict
    required: tuple
    defaults: dict
    check: object
    actions: dict  # name -> Action, in the order they are shown
    resolve: object = None  # shared settings as saved -> as an action's code sees them (an address worked out)


_PATH = {"type": "string", "minLength": 2, "maxLength": 300}
# Each service that speaks the S3 API, by name: its address (from the region or the account), and the region
# used when none is given (None: the region must be given). docs/modules/s3.md shows the same table.
PROVIDERS = {
    "aws": {"label": "Amazon S3", "endpoint": None, "region": None},
    "r2": {"label": "Cloudflare R2", "endpoint": "https://{account}.r2.cloudflarestorage.com", "region": "auto"},
    "gcs": {"label": "Google Cloud Storage, and Firebase Storage", "endpoint": "https://storage.googleapis.com",
            "region": "auto"},
    "spaces": {"label": "DigitalOcean Spaces", "endpoint": "https://{region}.digitaloceanspaces.com", "region": None},
    "b2": {"label": "Backblaze B2", "endpoint": "https://s3.{region}.backblazeb2.com", "region": None},
    "wasabi": {"label": "Wasabi", "endpoint": "https://s3.{region}.wasabisys.com", "region": None},
    "minio": {"label": "MinIO, or another service at an address you give", "endpoint": None, "region": "us-east-1"},
}
_BUCKET = {
    "provider": {"enum": list(PROVIDERS), "description": "The service: " + ", ".join(
        f"{k} ({v['label']})" for k, v in PROVIDERS.items()) + ". Empty means aws"},
    "bucket": {"type": "string", "pattern": r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$", "description": "The bucket name"},
    "region": {"type": "string", "pattern": r"^[a-z0-9-]{2,30}$",
               "description": "The bucket's region; may be left empty for r2, gcs and minio"},
    "account": {"type": "string", "description": "With provider=r2: the Cloudflare account id"},
    "endpoint": {"type": "string", "maxLength": 300,
                 "description": "With provider=minio, or aws for another service: its https address"},
}
_KEYS = {
    "credentials": {"enum": ["platform", "files"],
                    "description": "platform: the container's role or AWS_* settings; files: two key files"},
    "key-id-file": {**_PATH, "description": "With credentials=files: the file holding the access key id"},
    "secret-file": {**_PATH, "description": "With credentials=files: the file holding the secret key"},
}
# The placeholders an upload path may use. Each is cleaned to one safe path piece (piece()).
PLACEHOLDERS = ("company", "job", "date", "year", "month", "day", "file", "name", "ext", "plugin")
VALUE_PLACEHOLDER = re.compile(r"value\.[^{}/\\\x00-\x1f\x7f]{1,80}")
MAX_KEY = 200


def _https(url: str, what: str) -> None:
    try:
        u = urlsplit(url)
        host = u.hostname
    except ValueError:
        raise PluginError(f"{what} is not a valid address") from None
    if not host or re.search(r"[\x00-\x20\x7f]", url):
        raise PluginError(f"{what} needs a host and no spaces")
    if "@" in u.netloc:
        raise PluginError(f"{what}: put no user name or password in the address")
    loopback = host in ("localhost", "127.0.0.1", "::1")
    if u.scheme != "https" and not (u.scheme == "http" and loopback):
        raise PluginError(f"{what} must be https (plain http only to this machine)")
    if u.query or u.fragment or u.path not in ("", "/"):
        raise PluginError(f"{what} is the service's address only, with no path")


def _pattern(s: dict, key: str) -> None:
    if s[key]:
        problem = _unsafe(s[key])
        if problem:
            raise PluginError(f"{key}: {problem}")
        try:
            re.compile(s[key])
        except (re.error, RecursionError, OverflowError):
            raise PluginError(f"{key} is not a valid regular expression") from None


def _s3(s: dict) -> dict:
    name = s.get("provider", "aws")
    preset = PROVIDERS[name]
    if "account" in s and name != "r2":
        raise PluginError("account is used only with provider=r2")
    if name == "r2" and not re.fullmatch(r"[0-9a-f]{32}", s.get("account", "")):
        raise PluginError("provider=r2 needs account: the Cloudflare account id, 32 letters a-f and digits")
    if preset["endpoint"] and "endpoint" in s:
        raise PluginError(f"endpoint is set by provider={name}; leave it out")
    if name == "minio" and not s.get("endpoint"):
        raise PluginError("provider=minio needs endpoint: the service's https address")
    if preset["region"] is None and "region" not in s:
        raise PluginError(f"provider={name} needs region" if name != "aws" else "s3: region is required")
    if s.get("endpoint"):
        _https(s["endpoint"], "endpoint")
    return _keys(s)


def _s3_resolve(s: dict) -> dict:
    """The address and region the client calls, from the provider; settings without one are used as saved."""
    preset = PROVIDERS.get(s.get("provider", "aws"), PROVIDERS["aws"])
    out = {k: v for k, v in s.items() if k != "account"}
    region = out.setdefault("region", preset["region"] or "")
    if preset["endpoint"]:
        out["endpoint"] = preset["endpoint"].format(region=region, account=s.get("account", ""))
    return out


def _watch(s: dict) -> dict:
    folder = s["folder"]
    if folder and (not folder.endswith("/") or any(not SEGMENT.match(p) or p in (".", "..") for p in folder[:-1].split("/"))):
        raise PluginError("folder must look like 'scans/' or 'in/scans/', with no '..', or be empty for the top of the bucket")
    _pattern(s, "match")
    return s


def _put(s: dict) -> dict:
    _pattern(s, "files")
    template_parts(s["path"])
    return s


def _keys(s: dict) -> dict:
    files = [k for k in ("key-id-file", "secret-file") if k in s]
    if s["credentials"] == "files":
        for k in ("key-id-file", "secret-file"):
            if k not in s:
                raise PluginError(f"credentials=files needs {k}")
            if not s[k].startswith("/") or "\x00" in s[k]:
                raise PluginError(f"{k} must be an absolute path, such as /run/secrets/{k.split('-file')[0].replace('-', '_')}")
    elif files:
        raise PluginError(f"{files[0]} is used only with credentials=files")
    return s


_ASKS = {
    "model": {"type": "string", "pattern": r"[A-Za-z0-9][A-Za-z0-9._:/~-]{2,119}",
              "description": "The model's name on OpenRouter, such as maker/model. It must read images and support structured outputs"},
    "key-file": {**_PATH, "description": "The file holding your OpenRouter API key"},
    "fields": {"type": "string", "maxLength": 900,
               "description": "What to read, each with its type: customer:name,total:amount,due:date. Types: text, name, "
                              "date, amount, number, email"},
    "privacy": {"enum": ["zero-retention", "no-training", "any"],
                "description": "Which companies may run the model. zero-retention: only ones that do not keep your pages; "
                               "no-training: they may keep them, never train on them; any: no limit, which most free models need"},
    "daily-limit": {"type": "string", "pattern": r"[1-9][0-9]{0,4}", "description": "The most calls in one day (UTC)"},
    "endpoint": {"type": "string", "maxLength": 300,
                 "description": "Leave empty for OpenRouter. The https address of your own gateway that speaks its API"},
}


def _openrouter(s: dict) -> dict:
    if not s["key-file"].startswith("/") or "\x00" in s["key-file"]:
        raise PluginError("key-file must be an absolute path, such as /run/secrets/openrouter_key")
    if s.get("endpoint"):
        _https(s["endpoint"], "endpoint")
    if s.get("fields"):
        try:
            parse_fields(s["fields"])
        except FormError as e:
            raise PluginError(str(e)) from None
    return s


def _second_reader(s: dict) -> dict:
    if not s.get("fields"):
        raise PluginError("fields is required: what to read, such as customer:name,total:amount,due:date")
    return s


MODULES = {
    "s3": Module(
        name="s3", label="A bucket on Amazon S3, Cloudflare R2, Google Cloud or Firebase, DigitalOcean Spaces, "
                         "Backblaze B2, Wasabi or MinIO",
        properties={**_BUCKET, **_KEYS}, required=("bucket",), defaults={"credentials": "platform"}, check=_s3,
        resolve=_s3_resolve,
        actions={
            "watch": Action(
                name="watch", direction="in", label="Make a job of each new file in a folder of the bucket. Read only",
                properties={
                    "folder": {"type": "string", "maxLength": 500,
                               "description": "The folder to watch, ending in '/'; empty for the top of the bucket"},
                    "match": {"type": "string", "maxLength": 200,
                              "description": "A regular expression a file name must match; empty takes every file"}},
                defaults={"folder": "", "match": ""}, calls=("list", "fetch", "test"), check=_watch),
            "put": Action(
                name="put", direction="out",
                label="Write a job's files, and its values if you like, to the bucket at a path you design. "
                      "A rule's send move names the plugin",
                properties={
                    "path": {"type": "string", "minLength": 1, "maxLength": 300,
                             "description": "Where each file goes, from " + ", ".join("{" + p + "}" for p in PLACEHOLDERS)
                                            + " and {value.NAME}, such as {company}/{date}/{file}"},
                    "files": {"type": "string", "maxLength": 200,
                              "description": "A regular expression a file name must match; empty uploads every file"},
                    "values": {"enum": ["none", "json"],
                               "description": "json: also write the values read from the job, as values.json"}},
                defaults={"path": "{company}/{date}/{job}/{file}", "files": "", "values": "none"}, calls=("put", "test"),
                check=_put),
        }),
    "openrouter": Module(
        name="openrouter", label="An AI model, through OpenRouter and with your own key, as a second reader. Pages are sent to it "
                                 "only by the actions you switch on",
        properties=_ASKS, required=("model", "key-file"), defaults={"privacy": "zero-retention", "daily-limit": "40"}, check=_openrouter,
        actions={
            "read": Action(
                name="read", direction="reader", label="Read your fields from a PDF or an image the built-in reader could not read",
                properties={
                    "when": {"enum": ["failed", "unsure"],
                             "description": "failed: the built-in reader could not read the document. unsure: also when its print was "
                                            "hard to read or one of your fields was not found"},
                    "then": {"enum": ["hold", "rules"],
                             "description": "hold: a person checks the job first. rules: your rules act on the values at once, unless "
                                            "something about the answer is unclear"}},
                defaults={"when": "failed", "then": "hold"}, calls=("ask", "test"), check=_second_reader),
            "compare": Action(
                name="compare", direction="reader",
                label="Now and then, have the AI read a document that was read well, and count where the two differ. It never changes a job",
                properties={
                    "how-often": {"enum": ["light", "medium", "heavy"],
                                  "description": "light: about 1 job in 100; medium: 1 in 10; heavy: 1 in 2"}},
                defaults={"how-often": "light"}, calls=("ask", "test"), check=lambda s: s),
        }),
}
# The kinds before modules (0.1.4 and 0.1.5), each one action of a module. Their saved setups and export files
# are read as that module with that one action switched on.
LEGACY = {"s3-watch": ("s3", "watch"), "s3-put": ("s3", "put")}


def from_legacy(kind, settings):
    """(kind, settings) in the module form. A kind from before modules becomes its module with its one action."""
    if kind not in LEGACY or not isinstance(settings, dict):
        return kind, settings
    module, action = LEGACY[kind]
    shared = MODULES[module].properties
    return module, {**{k: v for k, v in settings.items() if k in shared}, "actions": action,
                    **{f"{action}.{k}": v for k, v in settings.items() if k not in shared}}


def to_legacy(kind, settings):
    """The kind and settings from before modules, for a setup with one action that had a kind of its own; else
    None. Written while the data folder is below feature level 3, so the versions before modules read it."""
    if kind not in MODULES or not isinstance(settings, dict):
        return None
    on = str(settings.get("actions", "")).replace(" ", "").split(",")
    legacy = [k for k, (m, a) in LEGACY.items() if m == kind and [a] == on]
    if not legacy:
        return None
    if settings.get("provider", "aws") != "aws":
        return None  # the versions before modules know only aws and an address
    settings = {k: v for k, v in settings.items() if k != "provider"}
    shared, prefix = MODULES[kind].properties, on[0] + "."
    if any(k not in shared and k != "actions" and not k.startswith(prefix) for k in settings):
        return None
    return legacy[0], {(k[len(prefix):] if k.startswith(prefix) else k): v for k, v in settings.items() if k != "actions"}


def module_name(kind):
    """The module a kind names: itself, or the module of a kind from before modules."""
    return LEGACY[kind][0] if kind in LEGACY else kind


def _actions(module, value) -> list:
    if not isinstance(value, str) or not value.strip():
        raise PluginError(f"actions: switch on one or more of {', '.join(module.actions)}, as actions={','.join(module.actions)}")
    on = [a.strip() for a in value.split(",")]
    for a in on:
        if a not in module.actions:
            raise PluginError(f"actions: {module.name} has no action {a[:40]!r}; its actions: {', '.join(module.actions)}")
    if len(set(on)) != len(on):
        raise PluginError("actions: an action is named twice")
    return [a for a in module.actions if a in on]


def action_settings(settings: dict, action: str) -> dict:
    """What one action's code sees: the module's shared settings and the action's own, without its name in front."""
    prefix = action + "."
    shared = {k: v for k, v in settings.items() if "." not in k and k != "actions"}
    module = next((m for m in MODULES.values() if m.resolve and set(shared) <= set(m.properties)), None)
    return {**(module.resolve(shared) if module else shared),
            **{k[len(prefix):]: v for k, v in settings.items() if k.startswith(prefix)}}


def actions_on(plugin) -> list:
    """The actions a saved plugin has switched on, in the module's order; none for a setup this version refuses."""
    module = MODULES.get(plugin.kind)
    if module is None or not isinstance(plugin.settings, dict):
        return []
    try:
        return _actions(module, plugin.settings.get("actions"))
    except PluginError:
        return []


def out_action(plugin):
    """The action a send uses (put), or None. A send names a webhook or a plugin with such an action on."""
    return next((a for a in actions_on(plugin) if MODULES[plugin.kind].actions[a].direction == "out"), None)


def validate_plugin(name, kind, settings) -> dict:
    """The settings in the module form, checked and with the defaults filled in, or PluginError with the reason.
    A kind from before modules is read as its module (from_legacy)."""
    if not isinstance(name, str) or not NAME.match(name):
        raise PluginError("a plugin name is lowercase letters, digits and dashes, at most 41 characters")
    if not isinstance(settings, dict):
        raise PluginError("settings must be an object of setting names and values")
    kind, settings = from_legacy(kind, settings)
    if kind not in MODULES:
        raise PluginError(f"no plugin kind {str(kind)[:40]!r}; kinds: {', '.join(MODULES)}")
    m = MODULES[kind]
    props = {**m.properties, "actions": {"type": "string", "maxLength": 100},
             **{f"{a}.{k}": p for a, act in m.actions.items() for k, p in act.properties.items()}}
    unknown = sorted(set(settings) - set(props))
    if unknown:
        raise PluginError(f"{kind} has no setting {unknown[0][:60]!r}; its settings: {', '.join(props)}")
    on = _actions(m, settings.get("actions"))
    off = [k for k in settings if "." in k and k.split(".", 1)[0] not in on]
    if off:
        raise PluginError(f"{off[0]} is used only when {off[0].split('.', 1)[0]} is switched on (actions={','.join(on)})")
    problems = check(settings, {"type": "object", "additionalProperties": False, "required": list(m.required), "properties": props})
    if problems:
        raise PluginError(f"{kind}: {problems[0]}")
    full = {**m.defaults, **{f"{a}.{k}": v for a in on for k, v in m.actions[a].defaults.items()}, **settings,
            "actions": ",".join(on)}
    m.check(full)
    for a in on:
        try:
            m.actions[a].check(action_settings(full, a))
        except PluginError as e:
            raise PluginError(f"{a}: {e}") from None
    return full


# ---- the check before a setup is saved, and again each time before it runs ----------------------------
MAX_SETTINGS = 60
MAX_VALUE = 1000
BIDI = frozenset("\u200e\u200f\u061c\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")  # reorder text on a screen
HOST = re.compile(r"[A-Za-z0-9_]([A-Za-z0-9._-]{0,251}[A-Za-z0-9])?")


def _shown(value) -> str:
    """Anything as short text that is safe in a message."""
    return ascii(value if isinstance(value, str) else type(value).__name__)[:60]


def _hidden(text: str) -> bool:
    """Whether text holds a character a person would not see: control, line or paragraph break, half a pair, reordering."""
    return any(c in BIDI or unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp") for c in text)


def _service_host(url: str) -> None:
    """An endpoint names a host that could be a bucket service: never this network link's own addresses, where clouds
    answer with credentials."""
    try:
        u = urlsplit(url)
        host, _port = u.hostname or "", u.port
    except ValueError:
        raise PluginError("endpoint is not a valid address") from None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        if not HOST.fullmatch(host):
            raise PluginError("endpoint: the host holds letters, digits, '.', '-' and '_' only") from None
        try:
            ip = ipaddress.ip_address(socket.inet_aton(host))  # the short, octal and hex ways to write an address
        except OSError:
            return
    ip = getattr(ip, "ipv4_mapped", None) or ip
    if ip.is_link_local or ip.is_unspecified or ip.is_multicast:
        raise PluginError("endpoint: this address is never a bucket service")


def _key_path(key: str, path: str) -> None:
    clean = "/" + os.path.normpath(path).lstrip("/")
    if ".." in path.split("/") or clean.split("/")[1] in ("proc", "sys", "dev"):
        raise PluginError(f"{key} must be a file you mounted for this plugin, such as /run/secrets/{key.split('-file')[0].replace('-', '_')}")


def vet_plugin(name, kind, settings) -> dict:
    """The whole check of a setup from outside, whatever its shape: well formed, nothing hidden in it, every setting one
    of the module's and of its type (validate_plugin), and no address or file that is never a plugin's. Used when
    a setup is added or imported, and by the manager before each run. Not used when the journal is replayed: a
    check that grows stricter refuses the plugin, never the data folder."""
    if not isinstance(name, str) or not NAME.fullmatch(name) or name.endswith("\n"):
        raise PluginError("a plugin name is lowercase letters, digits and dashes, at most 41 characters")
    if not isinstance(kind, str) or kind not in (*MODULES, *LEGACY):
        raise PluginError(f"no plugin kind {_shown(kind)}; kinds: {', '.join(MODULES)}")
    if not isinstance(settings, dict) or len(settings) > MAX_SETTINGS:
        raise PluginError("settings must be an object of setting names and values")
    for k, v in settings.items():
        if not isinstance(k, str) or not isinstance(v, str):
            raise PluginError(f"setting {_shown(k)}: a setting is a name and a text")
        if len(v) > MAX_VALUE:
            raise PluginError(f"setting {_shown(k)} is too long")
        if _hidden(k) or _hidden(v):
            raise PluginError(f"setting {_shown(k)} holds a hidden character, such as a line break")
    full = validate_plugin(name, kind, settings)
    if full.get("endpoint"):
        _service_host(full["endpoint"])
    for k in ("key-id-file", "secret-file", "key-file"):
        if k in full:
            _key_path(k, full[k])
    return full


def _once(pairs) -> dict:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise PluginError("the file writes the same key twice")
    return out


def parse_settings(pairs) -> dict:
    """key=value words from the command line. Only the first '=' splits, so a pattern may hold one."""
    out = {}
    for pair in pairs:
        key, eq, value = pair.partition("=")
        if not eq or not key:
            raise PluginError(f"settings are written as name=value, not {pair[:60]!r}")
        if key in out:
            raise PluginError(f"{key} is set twice")
        out[key] = value
    return out


def parse_import(text) -> list:
    """An import file: {"plugins": [{"name", "kind", "settings"}, ...]}. Every plugin is checked before any is
    added, so a file with one mistake changes nothing. Returns [(name, module, settings)] in the module form; a
    file from before modules is read too."""
    if len(text) > MAX_IMPORT_BYTES:
        raise PluginError("an import file is at most 256 KB")
    try:
        doc = json.loads(text, object_pairs_hook=_once)
    except (ValueError, RecursionError):
        raise PluginError("the file is not JSON") from None
    if not isinstance(doc, dict) or set(doc) != {"plugins"} or not isinstance(doc["plugins"], list):
        raise PluginError('an import file holds one key, "plugins", a list')
    if len(doc["plugins"]) > MAX_PLUGINS:
        raise PluginError(f"at most {MAX_PLUGINS} plugins")
    out, names = [], set()
    for i, p in enumerate(doc["plugins"], 1):
        label = f"plugin {i}" + (f" ({p['name']})" if isinstance(p, dict) and isinstance(p.get("name"), str) and NAME.fullmatch(p["name"].strip())
                                 and not _hidden(p["name"]) else "")
        if not isinstance(p, dict) or set(p) != {"name", "kind", "settings"}:
            raise PluginError(f'{label}: needs exactly "name", "kind" and "settings"')
        try:
            out.append((p["name"], module_name(p["kind"]) if isinstance(p["kind"], str) else "", vet_plugin(p["name"], p["kind"], p["settings"])))
        except PluginError as e:
            raise PluginError(f"{label}: {e}") from None
        if p["name"] in names:
            raise PluginError(f"{label}: the name is used twice")
        names.add(p["name"])
    return out


def export(plugins) -> str:
    """The same shape parse_import reads. Settings hold file paths, never a secret."""
    return json.dumps({"plugins": [{"name": p.name, "kind": p.kind, "settings": p.settings} for p in plugins]}, indent=2)


def wanted(key: str, folder: str, match: str) -> bool:
    """Whether an s3 watch takes this object: directly in the folder (not below it), and a name that matches."""
    if not key.startswith(folder):
        return False
    name = key[len(folder):]
    if not name or "/" in name:
        return False
    return not match or re.search(match, name) is not None


def encode_bytes(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def decode_bytes(text: Optional[str]) -> bytes:
    return base64.b64decode(text or "", validate=True)


# ---- upload paths (s3 put) ---------------------------------------------------------------------------
_LITERAL = re.compile(r"^[A-Za-z0-9._ -]*$")


def template_parts(path: str) -> list:
    """An upload path template split into its parts: ("text", s) and ("field", name). PluginError says
    what is wrong with it. Text holds letters, digits, '.', '_', '-', spaces and '/' between pieces only."""
    parts, i = [], 0
    while i < len(path):
        if path[i] == "{":
            end = path.find("}", i)
            if end < 0 or "{" in path[i + 1:end]:
                raise PluginError("path: a '{' has no matching '}' brace")
            name = path[i + 1:end]
            if name not in PLACEHOLDERS and not VALUE_PLACEHOLDER.fullmatch(name):
                raise PluginError(f"path: no placeholder {{{name[:40]}}}; use " + ", ".join("{" + p + "}" for p in PLACEHOLDERS)
                                  + " or {value.NAME}")
            parts.append(("field", name))
            i = end + 1
            continue
        if path[i] == "}":
            raise PluginError("path: a '}' brace has no '{' before it")
        end = min([j for j in (path.find("{", i), path.find("}", i)) if j >= 0] or [len(path)])
        parts.append(("text", path[i:end]))
        i = end
    for kind, text in parts:
        if kind == "text" and not _LITERAL.match(text.replace("/", "")):
            raise PluginError("path: only letters, digits, '.', '_', '-', spaces, '/' and placeholders; no other character")
    shape = "".join(text if kind == "text" else "x" for kind, text in parts)
    if shape.startswith("/"):
        raise PluginError("path: do not start with '/'; it starts at the top of the bucket")
    if shape.endswith("/"):
        raise PluginError("path: do not end with '/'; end with a file name such as {file}")
    pieces = shape.split("/")
    if any(p == "" for p in pieces):
        raise PluginError("path: no empty piece ('//')")
    if any(not p.strip(" .") for p in pieces):
        raise PluginError("path: no '.' or '..' pieces")
    return parts


def piece(text: str, limit: int = 120) -> str:
    """Any text as safe path text: no '/', no '\\', no control character. A whole piece of a key is made safe
    after joining (plan_upload), so '.', '..' and empty pieces never reach the bucket."""
    return re.sub(r"[^A-Za-z0-9._ -]", "_", str(text)).strip()[:limit].strip()


def pick(pattern: str, names) -> list:
    """Whether each file name matches, in order. The service runs this in a time-limited process
    (adapters/rules_guard.py), as it does rules: a regular expression cannot be interrupted."""
    match = re.compile(pattern)
    return [match.search(name[:255]) is not None for name in names]


def pick_json(text: str) -> str:
    raw = json.loads(text)
    return json.dumps(pick(raw["pattern"], raw["names"]))


def plan_upload(settings: dict, fields: dict, files, values=(), pick=pick) -> list:
    """Where each of a job's files goes: [(key, ref)], for files [(filename, ref)] whose name matches. With
    values=json a last entry (key, bytes) holds the values. fields: company, job, created (ISO time), plugin.
    PluginError when the path needs a value the job lacks, or two entries would share a path."""
    parts = template_parts(settings["path"])
    held = {}
    for name, value in values:
        held.setdefault(name, value)
    date = str(fields.get("created", ""))[:10]
    year, month, day = (date.split("-") + ["", "", ""])[:3]

    def render(filename):
        stem, dot, ext = filename.rpartition(".")
        if not dot or not stem:
            stem, ext = filename, ""
        base = {"company": fields["company"], "job": fields["job"], "date": date, "year": year, "month": month, "day": day,
                "file": filename, "name": stem, "ext": ext, "plugin": fields["plugin"]}
        out = []
        for kind, text in parts:
            if kind == "text":
                out.append(text)
            elif text.startswith("value."):
                if text[6:] not in held:
                    raise PluginError(f"path: the job has no value {text[6:]!r}")
                out.append(piece(held[text[6:]]))
            else:
                out.append(piece(base[text]))
        key = "".join(out)
        if key.endswith(".") and parts[-1] == ("field", "ext"):
            key = key[:-1]  # {name}.{ext} for a file with no extension
        pieces = [p if p.strip(" .") else "_" for p in key.split("/")]
        return "/".join(pieces)[:MAX_KEY].rstrip("/") or "_"

    files = list(files)
    if settings["files"] and files:
        files = [f for f, wanted_one in zip(files, pick(settings["files"], [name for name, _ in files]), strict=True) if wanted_one]
    plan = [(render(name), ref) for name, ref in files]
    if settings["values"] == "json":
        body = json.dumps({"job": fields["job"], "values": [[n, v] for n, v in values]}, ensure_ascii=False).encode()
        plan.append((render("values.json"), body))
    keys = [k for k, _ in plan]
    if len(set(keys)) != len(keys):
        raise PluginError("path: two files would be written to the same path; put {file} or {name} in it")
    return plan
