"""Webhooks, the pure part: what an operator may set, the body that is sent, how it is signed, and what is
kept from the answer (docs/INTEGRATIONS.md; smpldoc-standards decision 0006, 3rd-party integrations).

Everything an operator sets is a choice from a short list: no templates and no code. The body carries the
job, its values and its file names, never the file bytes. Everything in it that came from mail is
untrusted data for the receiving service, as it is for us."""
import hashlib
import hmac
import ipaddress
import json
import re
from typing import Optional, Sequence
from urllib.parse import urlsplit

from smpldoc import USER_AGENT

from .errors import HookBadAnswer, HookError
from .models import Hook

# How long a call may take, by the operator's choice of wait. "none": the answer is not read.
WAITS = {"none": 10, "10s": 10, "1m": 60}
ON_FAIL = ("hold", "carry-on")
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
KEY = re.compile(r"[A-Za-z0-9_-]{1,40}(\.[A-Za-z0-9_-]{1,40}){0,3}")
FIELD = re.compile(r"[^\x00-\x1f\x7f,]{1,60}")
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
LOOPBACK = ("localhost",)
MAX_URL, MAX_KEEP, MAX_FIELDS, MAX_ANSWER_VALUE, MAX_SENT_VALUE = 2000, 20, 50, 1000, 2000


def _loopback(host: str) -> bool:
    if host in LOOPBACK:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_url(url: str) -> str:
    if not url or len(url) > MAX_URL or re.search(r"[\x00-\x20\x7f]", url):
        raise HookError(f"a webhook address is one https URL of at most {MAX_URL} characters, with no spaces")
    try:
        u = urlsplit(url)
        host = u.hostname
    except ValueError:
        raise HookError("that is not a valid URL") from None
    if not host:
        raise HookError("a webhook address needs a host")
    if "@" in u.netloc:
        raise HookError("put no user name or password in the address: use the signing secret")
    if u.fragment:
        raise HookError("a webhook address has no #fragment")
    if u.scheme != "https" and not (u.scheme == "http" and _loopback(host)):
        raise HookError("a webhook address must be https (plain http only to this machine)")
    return url


def validate_hook(name, url, fields=(), keep=(), wait="10s", on_fail="hold"):
    """Return (name, url, fields, keep, wait, on_fail) cleaned, or raise HookError with a reason."""
    if not NAME.fullmatch(name or ""):
        raise HookError("a webhook name is lowercase letters, digits and dashes, at most 41")
    url = check_url(url)
    fields, keep = tuple(fields or ()), tuple(keep or ())
    if len(fields) > MAX_FIELDS or not all(FIELD.fullmatch(f or "") for f in fields):
        raise HookError(f"fields to send: at most {MAX_FIELDS} value names, without commas")
    if len(keep) > MAX_KEEP or not all(KEY.fullmatch(k or "") for k in keep):
        raise HookError(f"answer keys to keep: at most {MAX_KEEP}, letters, digits, - and _, "
                        "with a dot to reach inside (result.status), at most 4 deep")
    if wait not in WAITS:
        raise HookError(f"wait must be one of {', '.join(WAITS)}")
    if on_fail not in ON_FAIL:
        raise HookError(f"on-fail must be one of {', '.join(ON_FAIL)}")
    return name, url, fields, keep, wait, on_fail


def build_body(job, values: Sequence, documents: Sequence, hook: Hook) -> bytes:
    """The JSON that is sent: the job, its values (the first of each name; only the chosen ones when the
    webhook names some) and its attached files' names, types and sizes. The same job gives the same bytes."""
    chosen = {}
    for v in values:
        if (not hook.fields or v.name in hook.fields) and v.name not in chosen:
            chosen[v.name] = str(v.value)[:MAX_SENT_VALUE]
    body = {
        "smpldoc": 1,
        "hook": hook.name,
        "job": {"id": job.id, "from": job.sender, "to": job.recipient, "subject": job.subject,
                "received_at": job.created_at},
        "values": chosen,
        "files": [{"name": d.filename, "type": d.content_type, "size": d.size} for d in documents if d.kind != "body"],
    }
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")


def sign(secret: bytes, timestamp: int, body: bytes) -> str:
    """HMAC-SHA256 over "<unix time>." + body, as t=<time>,v1=<hex>. The receiver recomputes it with the
    same secret and refuses an old time, so a copied call cannot be replayed later."""
    mac = hmac.new(secret, f"{int(timestamp)}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={int(timestamp)},v1={mac}"


def request_headers(job, hook: Hook, body: bytes, secret: Optional[bytes], now: int) -> dict:
    """Headers for one call. The idempotency key is the same for the same job, webhook and body, so a
    retry or a repeat after a crash looks like the same call to the service."""
    headers = {"Content-Type": "application/json", "User-Agent": USER_AGENT, "Smpldoc-Job": job.id,
               "Idempotency-Key": f"{job.id}-{hook.name}-{hashlib.sha256(body).hexdigest()[:16]}"}
    if secret:
        headers["Smpldoc-Signature"] = sign(secret, now, body)
    return headers


def _scalar(value) -> Optional[str]:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float, str)):
        return CONTROL.sub(" ", str(value))[:MAX_ANSWER_VALUE]
    return None


def read_answer(hook: Hook, data: bytes) -> list:
    """The kept part of an answer, as (name, value) pairs named <webhook>.<key>. Read only when the
    webhook waits and keeps something; then the answer must be a JSON object. Only text, numbers and
    true/false are kept; a missing key is skipped."""
    if hook.wait == "none" or not hook.keep:
        return []
    try:
        answer = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise HookBadAnswer("the answer is not JSON") from None
    if not isinstance(answer, dict):
        raise HookBadAnswer("the answer is not a JSON object")
    out = []
    for key in hook.keep:
        node = answer
        for part in key.split("."):
            node = node.get(part) if isinstance(node, dict) else None
        value = _scalar(node)
        if value is not None:
            out.append((f"{hook.name}.{key}", value))
    return out
