"""The ports. The core talks to the outside world only through these; adapters implement them.
Every adapter must pass the shared contract tests in tests/contracts.py."""
from typing import ContextManager, Iterator, Mapping, Optional, Protocol, Sequence

from .models import (Company, Document, Entry, Event, FieldValue, Hook, HookAnswer, Inbound, Job, NewDocument, NewValue, OutgoingMail, Rule, Target)
from .plugins import Plugin
from .reading import Reading


class MailIn(Protocol):
    def poll(self, limit: int, collect_now: bool = False) -> list[Inbound]:
        """Hand out up to `limit` messages. A handed-out message is in flight: not given again
        until it is nacked (or the adapter's lease runs out). `collect_now` asks a paced source to
        collect sooner than its pace; sources that are not paced ignore it."""

    def fetch(self, message: Inbound) -> bytes:
        """The exact raw RFC 822 bytes."""

    def ack(self, message: Inbound) -> None:
        """Done with it for good."""

    def nack(self, message: Inbound) -> None:
        """Give it back so it is delivered again."""


class MailOut(Protocol):
    def send(self, mail: OutgoingMail) -> str:
        """Send one message and return its Message-ID. Raises SendError(permanent=...)."""


class Integration(Protocol):
    """A 3rd-party call (docs/INTEGRATIONS.md). Only to an address an operator named."""

    def call(self, url: str, body: bytes, headers: Mapping[str, str], timeout: float) -> HookAnswer:
        """POST the body and return the 2xx answer. Raises HookRefused (permanent), HookUnreachable
        (worth a retry) or HookBadAnswer (too large)."""

    def poll(self, url: str, headers: Mapping[str, str], timeout: float) -> HookAnswer:
        """GET a status address a 202 gave. 202 again means still working. Raises as call does."""


class Blob(Protocol):
    def put(self, company_id: str, data: bytes) -> str:
        """Store bytes. The key is the sha256 hex of the content, so storing twice is harmless."""

    def get(self, company_id: str, key: str) -> bytes:
        """Raises KeyError for an unknown key, another company's key or a malformed key."""


class BundleStore(Protocol):
    """Bundles (docs/BUNDLE_FORMAT.md): a set of files under relative paths, kept per company slug.
    Storage is the source of truth, so a bundle is written whole or not at all."""

    def put(self, company: str, bundle_id: str, files: Mapping[str, bytes]) -> None:
        """Replace the bundle with these files, all at once. Raises ValueError, writing nothing, for a bad
        company, id or path, or if manifest.json is missing."""

    def get(self, company: str, bundle_id: str) -> dict[str, bytes]:
        """Raises KeyError for an unknown bundle, another company's bundle or a malformed name."""

    def list_ids(self, company: str) -> list[str]:
        """Bundle ids of one company, sorted (so oldest first: ids are time ordered)."""


class Journal(Protocol):
    """The append-only, hash-chained record of every change (docs/ARCHITECTURE.md). One writer at a time."""

    def append(self, type_: str, company: str, actor: str, data: dict) -> dict:
        """Number, hash and store one event, durably, before returning it. Raises ValueError, storing
        nothing, for a bad type, actor or data. Never overwrites an existing event."""

    def read(self, after: int = 0) -> Iterator[dict]:
        """Events with seq > after, in order."""

    def last(self) -> Optional[dict]:
        """The newest event, or None for an empty journal."""

    def writing(self) -> ContextManager:
        """Hold the single writer's lock, with the newest event loaded, across a decide-then-append.
        Re-entrant. append() takes it by itself when called outside."""


class Extractor(Protocol):
    def extract(self, filename: str, content_type: str, data: bytes) -> list[tuple[str, str]]:
        """Return (field name, value) pairs. Raise ExtractError if the document cannot be read."""


class Reader(Protocol):
    def read(self, kind: str, data: bytes) -> "Reading":
        """Read a PDF or an image (kind from reading.sniff) into pages of words with positions.
        Raise reading.ReadError when the file cannot be read."""


class Store(Protocol):
    """Every method takes the company id and reads or writes only that company's rows.
    The one exception is list_pending, which the runner uses to resume unfinished work."""

    def add_company(self, slug: str, name: str) -> Company: ...
    def find_company_by_slug(self, slug: str) -> Optional[Company]: ...
    def get_company(self, company_id: str) -> Optional[Company]: ...
    def list_companies(self) -> list[Company]:
        """Every company, by slug: the mailboxes this container serves. For the portal's company list."""
    def create_job(self, company_id: str, source_id: str, sender: str, subject: str, raw_key: str,
                   status: str, documents: Sequence[NewDocument], recipient: str = "") -> tuple[Job, bool]:
        """Idempotent on (company, source_id): returns (job, created). Job and documents are one
        atomic write."""
    def get_job(self, company_id: str, job_id: str) -> Optional[Job]: ...
    def list_jobs(self, company_id: str, status: Optional[str] = None, text: Optional[str] = None) -> list[Job]:
        """text: a light search, every word in the sender, subject, recipient, a file name or a read value."""
    def list_pending(self) -> list[Job]: ...
    def set_status(self, company_id: str, job_id: str, status: str, error: str = "") -> None: ...
    def list_documents(self, company_id: str, job_id: str) -> list[Document]: ...
    def complete_job(self, company_id: str, job_id: str, values: Sequence[NewValue], status: str = "ready",
                     conflict: Sequence[str] = (), forward_target: str = "", send_hook: str = "") -> bool:
        """Atomically replace the job's values and set its next status (ready, held or closed), a rule
        conflict and a queued forward or webhook call. False if the job was not unfinished."""
    def move_job(self, company_id: str, job_id: str, from_statuses: Sequence[str], to_status: str,
                 forward_target: Optional[str] = None, clear_conflict: bool = True, send_hook: Optional[str] = None) -> bool:
        """Compare-and-set a status. False if the job was not in one of `from_statuses`."""
    def list_to_deliver(self) -> list[Job]: ...
    def settle_delivery(self, company_id: str, job_id: str, ok: bool, error: str = "") -> bool: ...
    def list_to_send(self) -> list[Job]:
        """Ready jobs with a queued webhook call, across companies, for the runner."""
    def wait_send(self, company_id: str, job_id: str, poll_url: str, deadline: int) -> bool:
        """A queued call was accepted (202): remember where to check and until when. False if none queued."""
    def settle_send(self, company_id: str, job_id: str, ok: bool, values: Sequence[NewValue] = (),
                    status: str = "ready", error: str = "", conflict: Sequence[str] = (), forward_target: str = "",
                    send_hook: str = "") -> bool:
        """Clear the queued call and set the job ready or held with an error. On success the answer's
        values replace any earlier answer from the same webhook, and the answer's rules may close the job,
        flag a conflict, or queue a forward or the next webhook. False if nothing was queued."""
    def add_rule(self, company_id: str, name: str, action: str, target: str, conditions: Sequence, enabled: bool = True) -> Rule: ...
    def list_rules(self, company_id: str, enabled_only: bool = False) -> list[Rule]: ...
    def get_rule(self, company_id: str, rule_id: str) -> Optional[Rule]: ...
    def set_rule_enabled(self, company_id: str, rule_id: str, enabled: bool) -> bool: ...
    def delete_rule(self, company_id: str, rule_id: str) -> bool: ...
    def add_target(self, company_id: str, name: str, address: str) -> Target: ...
    def get_target(self, company_id: str, name: str) -> Optional[Target]: ...
    def list_targets(self, company_id: str) -> list[Target]: ...
    def delete_target(self, company_id: str, name: str) -> bool: ...
    def add_hook(self, company_id: str, name: str, url: str, fields: Sequence[str] = (), keep: Sequence[str] = (),
                 wait: str = "10s", on_fail: str = "hold") -> Hook:
        """Raises ValueError with a reason for a bad or repeated name or setting (domain/hooks.py)."""
    def get_hook(self, company_id: str, name: str) -> Optional[Hook]: ...
    def list_hooks(self, company_id: str) -> list[Hook]: ...
    def delete_hook(self, company_id: str, name: str) -> bool: ...
    def add_plugin(self, company_id: str, name: str, kind: str, settings: Mapping) -> "Plugin":
        """Raises PluginError (settings) or ValueError (a name in use, too many). docs/PLUGINS.md"""
    def get_plugin(self, company_id: str, name: str) -> Optional["Plugin"]: ...
    def list_plugins(self, company_id: Optional[str] = None) -> list["Plugin"]: ...
    def delete_plugin(self, company_id: str, name: str) -> bool: ...
    def put_entry(self, company_id: str, kind: str, name: str, settings: Mapping) -> Entry:
        """A tag, a folder or a notice (domain/entries.py): added, or replaced. Raises ValueError with the reason."""
    def delete_entry(self, company_id: str, kind: str, name: str) -> bool: ...
    def list_entries(self, company_id: str, kind: str) -> list[Entry]: ...
    def list_named_values(self, company_id: str, names: Sequence[str]) -> dict: ...
    def list_field_values(self, company_id: str, job_id: str) -> list[FieldValue]: ...
    def add_event(self, company_id: str, job_id: str, step: str, outcome: str,
                  attempt: int = 1, detail: str = "") -> None: ...
    def list_events(self, company_id: str, job_id: str) -> list[Event]: ...
    def list_event_times(self, company_id: str, since: str) -> list[tuple]:
        """(job id, step, outcome, time) for the jobs created at or after `since`, in order. No detail."""
        ...
