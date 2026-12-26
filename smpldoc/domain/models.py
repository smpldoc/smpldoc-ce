from dataclasses import dataclass, field
from typing import Optional

VERDICTS = ("pass", "fail", "unknown")
# Job statuses. received/extracting are unfinished; held, done and failed are resting states.
PENDING = ("received", "extracting")


@dataclass(frozen=True)
class Inbound:
    """One message waiting at a MailIn adapter. `verdict` is the one normalised sender check."""
    id: str
    receipt: str
    sender: str
    recipient: str
    verdict: str
    size: int


@dataclass(frozen=True)
class Company:
    id: str
    slug: str
    name: str


@dataclass(frozen=True)
class NewDocument:
    filename: str
    content_type: str
    blob_key: str
    size: int
    kind: str = "attachment"  # "body" for the message text, otherwise "attachment"


@dataclass(frozen=True)
class Document:
    id: str
    company_id: str
    job_id: str
    filename: str
    content_type: str
    blob_key: str
    size: int
    kind: str = "attachment"


@dataclass(frozen=True)
class Job:
    id: str
    company_id: str
    source_id: str
    status: str
    sender: str
    subject: str
    raw_key: str
    error: str
    created_at: str
    recipient: str = ""
    rule_conflict: tuple = ()  # ids of rules that matched but disagreed: a person must choose
    forward_target: str = ""  # a queued forward, until it is sent or fails
    send_hook: str = ""  # a queued webhook call, until it is answered or fails
    send_poll: str = ""  # the status address a slow webhook gave (202), checked until it answers
    send_deadline: int = 0  # unix time when waiting for that answer ends


@dataclass(frozen=True)
class NewValue:
    document_id: str
    name: str
    value: str


@dataclass(frozen=True)
class FieldValue:
    company_id: str
    job_id: str
    document_id: str
    name: str
    value: str


@dataclass(frozen=True)
class Event:
    company_id: str
    job_id: str
    step: str
    outcome: str
    attempt: int
    detail: str
    at: str


@dataclass(frozen=True)
class Condition:
    field: str
    pattern: str


@dataclass(frozen=True)
class Rule:
    id: str
    company_id: str
    name: str
    action: str  # review | hold | close | forward | send
    target: str  # forward target or webhook name, only for forward and send
    enabled: bool
    conditions: tuple
    created_at: str


@dataclass(frozen=True)
class Target:
    company_id: str
    name: str
    address: str


@dataclass(frozen=True)
class Hook:
    """A webhook an operator named (docs/INTEGRATIONS.md). Jobs can be sent only to a named webhook."""
    company_id: str
    name: str
    url: str
    fields: tuple = ()  # the value names to send; empty sends every value
    keep: tuple = ()  # answer keys that become job values, as <name>.<key>
    wait: str = "10s"  # none | 10s | 1m | 5m | 24h: the whole time to wait for an answer
    on_fail: str = "hold"  # hold | carry-on


@dataclass(frozen=True)
class HookAnswer:
    """What a webhook said: its 2xx status, body, and for a 202 the status address and Retry-After."""
    status: int
    body: bytes = field(default=b"", repr=False)
    location: Optional[str] = None
    retry_after: Optional[str] = None


@dataclass(frozen=True)
class Entry:
    """A tag, a folder or a notice an operator named (domain/entries.py)."""
    company_id: str
    kind: str
    name: str
    settings: dict


@dataclass(frozen=True)
class Attachment:
    filename: str
    content_type: str
    data: bytes = field(repr=False)


@dataclass(frozen=True)
class OutgoingMail:
    to: str
    subject: str
    text: str
    attachments: tuple = ()
