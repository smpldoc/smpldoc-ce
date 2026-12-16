"""Plugins, the pure part (docs/PLUGINS.md): which kinds exist, the typed settings each takes, and the checks
every setup passes before it is saved or run.

A plugin is a named, typed setup of a kind that ships in the image. It is never code: an operator picks a
kind and fills in its settings, and anything that is not one of the kind's settings, or not of its type, is
refused with a reason. The manager (smpldoc/plugin_host.py) loads, tests and runs plugins; each kind's own
work lives in smpldoc/plugin_kinds/, and runs in a separate short-lived process.

Secrets are never a setting. A setting can only name a file that holds one."""
import base64
import json
import re
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urlsplit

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
class Kind:
    name: str
    direction: str  # in: brings work in, like a mail source
    label: str
    schema: dict  # the settings, as a JSON Schema the standard-library checker understands
    defaults: dict
    actions: tuple  # what the manager may ask the kind's module to do


_PATH = {"type": "string", "minLength": 2, "maxLength": 300}
KINDS = {
    "s3-watch": Kind(
        name="s3-watch", direction="in",
        label="Watch a folder in an S3-compatible bucket (AWS S3, Cloudflare R2, MinIO, Backblaze B2, Wasabi) "
              "and make a job of each new file",
        schema={
            "type": "object", "additionalProperties": False, "required": ["bucket", "region"],
            "properties": {
                "bucket": {"type": "string", "pattern": r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$",
                           "description": "The bucket name"},
                "region": {"type": "string", "pattern": r"^[a-z0-9-]{2,30}$",
                           "description": "The bucket's region; 'auto' for Cloudflare R2"},
                "endpoint": {"type": "string", "maxLength": 300,
                             "description": "For a service other than AWS: its https address"},
                "folder": {"type": "string", "maxLength": 500,
                           "description": "The folder to watch, ending in '/'; empty for the top of the bucket"},
                "match": {"type": "string", "maxLength": 200,
                          "description": "A regular expression a file name must match; empty takes every file"},
                "credentials": {"enum": ["platform", "files"],
                                "description": "platform: the container's role or AWS_* settings; files: two key files"},
                "key-id-file": {**_PATH, "description": "With credentials=files: the file holding the access key id"},
                "secret-file": {**_PATH, "description": "With credentials=files: the file holding the secret key"},
            }},
        defaults={"folder": "", "match": "", "credentials": "platform"},
        actions=("list", "fetch", "test")),
}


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


def _s3_watch(s: dict) -> dict:
    if s.get("endpoint"):
        _https(s["endpoint"], "endpoint")
    folder = s["folder"]
    if folder and (not folder.endswith("/") or any(not SEGMENT.match(p) or p in (".", "..") for p in folder[:-1].split("/"))):
        raise PluginError("folder must look like 'scans/' or 'in/scans/', with no '..', or be empty for the top of the bucket")
    if s["match"]:
        problem = _unsafe(s["match"])
        if problem:
            raise PluginError(f"match: {problem}")
        try:
            re.compile(s["match"])
        except (re.error, RecursionError, OverflowError):
            raise PluginError("match is not a valid regular expression") from None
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


CHECKS = {"s3-watch": _s3_watch}


def validate_plugin(name, kind, settings) -> dict:
    """The settings, checked and with the kind's defaults filled in, or PluginError with the reason."""
    if not isinstance(name, str) or not NAME.match(name):
        raise PluginError("a plugin name is lowercase letters, digits and dashes, at most 41 characters")
    if kind not in KINDS:
        raise PluginError(f"no plugin kind {str(kind)[:40]!r}; kinds: {', '.join(KINDS)}")
    if not isinstance(settings, dict):
        raise PluginError("settings must be an object of setting names and values")
    k = KINDS[kind]
    unknown = sorted(set(settings) - set(k.schema["properties"]))
    if unknown:
        raise PluginError(f"{kind} has no setting {unknown[0]!r}; its settings: {', '.join(k.schema['properties'])}")
    problems = check(settings, k.schema)
    if problems:
        raise PluginError(f"{kind}: {problems[0]}")
    return CHECKS[kind]({**k.defaults, **settings})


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
    added, so a file with one mistake changes nothing. Returns [(name, kind, settings)]."""
    if len(text) > MAX_IMPORT_BYTES:
        raise PluginError("an import file is at most 256 KB")
    try:
        doc = json.loads(text)
    except ValueError:
        raise PluginError("the file is not JSON") from None
    if not isinstance(doc, dict) or set(doc) != {"plugins"} or not isinstance(doc["plugins"], list):
        raise PluginError('an import file holds one key, "plugins", a list')
    if len(doc["plugins"]) > MAX_PLUGINS:
        raise PluginError(f"at most {MAX_PLUGINS} plugins")
    out, names = [], set()
    for i, p in enumerate(doc["plugins"], 1):
        label = f"plugin {i}" + (f" ({p['name']})" if isinstance(p, dict) and isinstance(p.get("name"), str) else "")
        if not isinstance(p, dict) or set(p) != {"name", "kind", "settings"}:
            raise PluginError(f'{label}: needs exactly "name", "kind" and "settings"')
        if p["name"] in names:
            raise PluginError(f"{label}: the name is used twice")
        names.add(p["name"])
        try:
            out.append((p["name"], p["kind"], validate_plugin(p["name"], p["kind"], p["settings"])))
        except PluginError as e:
            raise PluginError(f"{label}: {e}") from None
    return out


def export(plugins) -> str:
    """The same shape parse_import reads. Settings hold file paths, never a secret."""
    return json.dumps({"plugins": [{"name": p.name, "kind": p.kind, "settings": p.settings} for p in plugins]}, indent=2)


def wanted(key: str, folder: str, match: str) -> bool:
    """Whether an s3-watch takes this object: directly in the folder (not below it), and a name that matches."""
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
