"""What an operator names in a mailbox besides rules and targets: tags, folders, workflows (domain/flows.py), and where to say
that something is held.

They share one kind of journal event (`entry.put`, `entry.deleted`), so a new kind of entry needs no new event. Each kind
has one check here, used by the commands and the portal alike. Pure.

A **folder** (docs/FOLDERS.md) is a place documents land: a client, a team, a job opening. A document lands in the first
folder that takes it, by the +tag on the address it was sent to, then by who sent it, then by its type or tag."""
import re
from typing import Mapping, Sequence

from . import doctype, flows
from .deliver import valid_address, valid_name

KINDS = ("tag", "folder", "notice", "workflow")
HELD = "held"  # the one notice there is
MAX_ENTRIES = {"tag": doctype.MAX_TAGS, "folder": 200, "notice": 1, "workflow": 20}
MAX_LIST = 50
# Values smpldoc adds itself, beside the ones read from a document. No label or webhook can make a name with this prefix.
PREFIX = "smpldoc."
TYPE, TAG, FOLDER, CHECK = PREFIX + "type", PREFIX + "tag", PREFIX + "folder", PREFIX + "check"
_DOMAIN = re.compile(r"@?[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def validate(kind: str, name: str, settings: Mapping) -> dict:
    """The settings cleaned, or ValueError with a reason that is safe to show."""
    if kind == "tag":
        return doctype.validate_tag(name, settings)
    if kind == "folder":
        return _folder(name, settings)
    if kind == "notice":
        if name != HELD or set(settings) != {"target"} or not valid_name(settings["target"]):
            raise ValueError("a notice says which forward target hears that something is held")
        return {"target": settings["target"]}
    if kind == "workflow":
        return flows.validate_entry(name, settings)
    raise ValueError(f"an entry is one of {', '.join(KINDS)}")


def _list(settings, key, clean):
    items = [str(x).strip() for x in settings.get(key) or ()]
    items = list(dict.fromkeys(clean(x) for x in items if x))
    if len(items) > MAX_LIST:
        raise ValueError(f"{key}: at most {MAX_LIST}")
    return items


def _folder(name, settings) -> dict:
    if not doctype.NAME.fullmatch(name or ""):
        raise ValueError("a folder name is lowercase letters, digits and dashes, at most 41: it is also the +tag of its address")
    if set(settings) - {"title", "senders", "types", "people", "forward"}:
        raise ValueError("a folder has a title, senders, types, people and a forward target")
    title = _CONTROL.sub(" ", str(settings.get("title") or name)).strip()[:80] or name

    def sender(x):
        x = x.lower()
        if not (valid_address(x) or _DOMAIN.fullmatch(x)):
            raise ValueError("a sender is an email address, or a domain such as example.com")
        return x.lstrip("@") if "@" not in x[1:] else x

    def person(x):
        if not valid_address(x):
            raise ValueError("people are the email addresses they sign in with")
        return x.lower()

    def type_(x):
        if not doctype.NAME.fullmatch(x):
            raise ValueError("types are built-in types or your own tags")
        return x

    forward = settings.get("forward") or ""
    if forward and not valid_name(forward):
        raise ValueError("choose a forward target from the list")
    return {"title": title, "senders": _list(settings, "senders", sender), "types": _list(settings, "types", type_),
            "people": _list(settings, "people", person), "forward": forward}


def folder_for(folders: Mapping[str, Mapping], *, recipient: str = "", sender: str = "", kinds: Sequence[str] = ()) -> str:
    """The folder a document lands in, or "". `kinds` are its types and tags. A +tag that names no folder is ignored."""
    if not folders:
        return ""
    local = recipient.partition("@")[0].lower()
    tag = local.partition("+")[2]
    if tag in folders:
        return tag
    who = sender.lower()
    domain = who.rpartition("@")[2]
    names = sorted(folders)
    for name in names:
        senders = folders[name].get("senders", ())
        if who in senders or any("@" not in s and (domain == s or domain.endswith("." + s)) for s in senders):
            return name
    return next((n for n in names if set(kinds) & set(folders[n].get("types", ()))), "")


def may_open(folder: Mapping | None, email: str, admin: bool) -> bool:
    """A folder with people listed is private to them and to admins. No list: everyone who signs in."""
    people = (folder or {}).get("people") or ()
    return admin or not people or email.lower() in people
