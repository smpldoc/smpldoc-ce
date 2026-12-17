"""The journal's rules (docs/ARCHITECTURE.md), as pure functions. Adapters store events; this module
decides what a valid event is, how it is hashed, and whether a run of events is intact.

An event is a dict with exactly FIELDS plus "hash". The hash is the SHA-256 of the event without
"hash", in canonical JSON, and "prev" is the hash of the event before it (GENESIS for the first), so
an edited, missing or reordered event is always caught by verify().
"""
import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Iterable, Optional

GENESIS = "0" * 64
FIELDS = ("seq", "id", "at", "type", "company", "actor", "data", "prev")
TYPE = re.compile(r"^[a-z][a-z_]{0,30}(\.[a-z][a-z_]{0,30}){1,3}$")
ACTOR = re.compile(r"^[A-Za-z0-9_.:@-]{1,64}$")


def canonical(obj) -> bytes:
    """Sorted keys, no spaces, UTF-8, no NaN or infinity (ValueError)."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def event_hash(body: dict) -> str:
    return hashlib.sha256(canonical(body)).hexdigest()


def utc_now() -> str:
    t = datetime.now(timezone.utc)
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


def check(type_: str, company: str, actor: str, data) -> None:
    if not isinstance(type_, str) or not TYPE.match(type_):
        raise ValueError(f"bad event type {type_!r}: use lowercase words joined by dots, like job.created")
    if not isinstance(company, str) or len(company) > 64:
        raise ValueError("company must be a company id")
    if not isinstance(actor, str) or not ACTOR.match(actor):
        raise ValueError("actor must say who caused the event, like runner or cli")
    if not isinstance(data, dict):
        raise ValueError("event data must be an object")
    canonical(data)  # refuses NaN and anything JSON cannot hold


def make_event(seq: int, id_: str, at: str, type_: str, company: str, actor: str, data: dict, prev: str) -> dict:
    check(type_, company, actor, data)
    body = {"seq": seq, "id": id_, "at": at, "type": type_, "company": company, "actor": actor, "data": data, "prev": prev}
    return {**body, "hash": event_hash(body)}


def verify(events: Iterable[dict]) -> tuple[bool, int, Optional[int], str]:
    """(ok, events checked before the first problem, seq of the first bad event, why)."""
    prev, expected, good = GENESIS, 1, 0
    for e in events:
        seq = e.get("seq") if isinstance(e, dict) else None
        if seq != expected:
            return False, good, seq, f"expected event {expected}, found {seq}"
        if set(e) != set(FIELDS) | {"hash"}:
            return False, good, seq, "the event has missing or extra fields"
        if e["prev"] != prev:
            return False, good, seq, "it does not follow the previous event's hash"
        try:
            ok = event_hash({k: e[k] for k in FIELDS}) == e["hash"]
        except (TypeError, ValueError):
            ok = False
        if not ok:
            return False, good, seq, "its hash does not match its content"
        prev, expected, good = e["hash"], expected + 1, good + 1
    return True, good, None, ""
