class SmpldocError(Exception):
    """Base class. Messages may hold document text, so they are never stored or logged."""


class StorageDown(SmpldocError):
    """The storage (the journal, originals and bundles) cannot be used right now. It says nothing about the
    work that met it, so that work waits and is tried again."""


class StillRunning(SmpldocError):
    """A call goes on beside the engine and has not answered yet. Asked again later, it gives its answer."""


class ExtractError(SmpldocError):
    """An extractor could not read a document."""


class RuleError(SmpldocError):
    """A routing rule is not acceptable. The message says why and is safe to show."""


class RuleTimeout(SmpldocError):
    """Evaluating the rules took too long and was cut off."""


class ForwardError(SmpldocError):
    """A job cannot be forwarded as asked (too large, bad address). Retrying will not help."""

    permanent = True


class SendError(SmpldocError):
    """A mail-out adapter could not send. `permanent` means retrying will not help."""

    def __init__(self, message="", permanent=False):
        super().__init__(message)
        self.permanent = permanent


class HookError(SmpldocError):
    """A webhook setting is not acceptable. The message says why and is safe to show."""


class IntegrationError(SmpldocError):
    """A 3rd-party call did not work. `permanent` means retrying will not help. The message never holds
    what the service answered."""

    permanent = False

    def __init__(self, message="", permanent=None):
        super().__init__(message)
        if permanent is not None:
            self.permanent = permanent


class HookRefused(IntegrationError):
    """The service said no (a 4xx answer, or a redirect, which is never followed)."""

    permanent = True


class HookUnreachable(IntegrationError):
    """The service could not be reached, took too long, was busy or broke (timeouts, 408, 429, 5xx)."""

    permanent = False


class HookBadAnswer(IntegrationError):
    """The answer was too large, or not the JSON object the webhook was set to read."""

    permanent = True


class MessageTooLarge(SmpldocError):
    """A mail source holds a message over SMPLDOC_MAX_MESSAGE_BYTES. Fetching it again will not help."""
    permanent = True
